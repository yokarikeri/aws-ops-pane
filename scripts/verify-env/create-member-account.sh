#!/usr/bin/env bash
# Create a member account for verification in the caller's AWS Organization.
#
# Run with credentials of the organization's MANAGEMENT account:
#   AWS_PROFILE=<management profile> ACCOUNT_EMAIL=<unused address> scripts/verify-env/create-member-account.sh
#
# Optional: ACCOUNT_NAME (default: aop-verify), ASSUME_YES=1 to skip the confirmation.
# Prints the new account ID and a profile snippet for ~/.aws/config.
# See docs/manual-verification.md §2.
set -euo pipefail
# shellcheck source=scripts/verify-env/lib.sh
source "$(dirname "${BASH_SOURCE[0]}")/lib.sh"

ACCOUNT_NAME="${ACCOUNT_NAME:-$NAME_PREFIX}"
ROLE_NAME="OrganizationAccountAccessRole"

require_commands

caller="$(aws sts get-caller-identity --query Account --output text)" \
  || die "cannot identify the caller; log in first"
management="$(aws organizations describe-organization --query Organization.MasterAccountId --output text)" \
  || die "this account is not in an organization, or organizations:DescribeOrganization is not allowed"
[[ "$caller" == "$management" ]] \
  || die "run this with the management account ($management); the credentials belong to $caller"

existing="$(aws organizations list-accounts \
  --query "Accounts[?Name=='$ACCOUNT_NAME' && Status=='ACTIVE'].Id | [0]" --output text)"
if [[ "$existing" != "None" && -n "$existing" ]]; then
  info "an active account named $ACCOUNT_NAME already exists: $existing"
  account_id="$existing"
else
  [[ -n "${ACCOUNT_EMAIL:-}" ]] \
    || die "set ACCOUNT_EMAIL to an address no AWS account uses yet (plus-addressing works: you+aop-verify@example.com)"

  # Accounts created here are not enrolled in AWS Control Tower.
  if aws controltower list-landing-zones --query 'landingZones[0].arn' --output text 2> /dev/null | grep -q '^arn:'; then
    echo "note: this organization has an AWS Control Tower landing zone."
    echo "      An account created with this script is NOT enrolled; use Account Factory if it should be governed."
  fi

  info "management account $management will create member account \"$ACCOUNT_NAME\" <$ACCOUNT_EMAIL>"
  confirm "Create the account? (closing it later takes 90 days to complete)"

  request="$(aws organizations create-account \
    --email "$ACCOUNT_EMAIL" \
    --account-name "$ACCOUNT_NAME" \
    --role-name "$ROLE_NAME" \
    --iam-user-access-to-billing DENY \
    --tags "Key=$TAG_KEY,Value=account" \
    --query CreateAccountStatus.Id --output text)"
  info "request $request submitted; waiting (usually a few minutes)"
  while true; do
    state="$(aws organizations describe-create-account-status \
      --create-account-request-id "$request" --query CreateAccountStatus.State --output text)"
    case "$state" in
      SUCCEEDED) break ;;
      FAILED)
        reason="$(aws organizations describe-create-account-status \
          --create-account-request-id "$request" --query CreateAccountStatus.FailureReason --output text)"
        die "account creation failed: $reason"
        ;;
      *) sleep 10 ;;
    esac
  done
  account_id="$(aws organizations describe-create-account-status \
    --create-account-request-id "$request" --query CreateAccountStatus.AccountId --output text)"
  info "created account $account_id"
fi

cat <<SNIPPET

Add this to ~/.aws/config (replace <management profile> with the profile used above):

[profile $NAME_PREFIX]
role_arn = arn:aws:iam::$account_id:role/$ROLE_NAME
source_profile = <management profile>
region = ${AWS_REGION:-ap-northeast-1}

Then check it:  aws sts get-caller-identity --profile $NAME_PREFIX
Use this for the other scripts:  export AWS_PROFILE=$NAME_PREFIX EXPECTED_ACCOUNT_ID=$account_id
SNIPPET
