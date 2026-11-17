#!/usr/bin/env bash
# Create a role that may list VPCs and subnets but NOT route tables, to see how the tool
# shows a resource type it is not allowed to read.
#
#   AWS_PROFILE=aop-verify EXPECTED_ACCOUNT_ID=<member account id> scripts/verify-env/limited-role-up.sh
#
# The role trusts the organization's management account, so a profile can assume it
# directly from the management profile. See docs/manual-verification.md §5.
set -euo pipefail
# shellcheck source=scripts/verify-env/lib.sh
source "$(dirname "${BASH_SOURCE[0]}")/lib.sh"

require_commands
require_account

trusted="${TRUSTED_ACCOUNT_ID:-}"
if [[ -z "$trusted" ]]; then
  trusted="$(aws organizations describe-organization --query Organization.MasterAccountId --output text)" \
    || die "cannot find the management account; set TRUSTED_ACCOUNT_ID"
fi
partition="$(aws sts get-caller-identity --query Arn --output text | cut -d: -f2)"

confirm "Create IAM role $LIMITED_ROLE_NAME in account $ACCOUNT_ID, trusting account $trusted?"

trust="$(cat <<JSON
{
  "Version": "2012-10-17",
  "Statement": [
    {
      "Effect": "Allow",
      "Principal": {"AWS": "arn:$partition:iam::$trusted:root"},
      "Action": "sts:AssumeRole"
    }
  ]
}
JSON
)"
policy='{
  "Version": "2012-10-17",
  "Statement": [
    {
      "Effect": "Allow",
      "Action": ["ec2:DescribeRegions", "ec2:DescribeVpcs", "ec2:DescribeSubnets"],
      "Resource": "*"
    }
  ]
}'

aws iam create-role --role-name "$LIMITED_ROLE_NAME" \
  --description "aws-ops-pane manual verification: no access to route tables" \
  --assume-role-policy-document "$trust" \
  --tags "Key=$TAG_KEY,Value=limited-role" \
  --query Role.Arn --output text
aws iam put-role-policy --role-name "$LIMITED_ROLE_NAME" --policy-name describe-vpcs-and-subnets-only \
  --policy-document "$policy"

cat <<SNIPPET

Add this to ~/.aws/config (replace <management profile>):

[profile $LIMITED_ROLE_NAME]
role_arn = arn:$partition:iam::$ACCOUNT_ID:role/$LIMITED_ROLE_NAME
source_profile = <management profile>
region = $REGION

A new role can take a few seconds before it can be assumed.
SNIPPET
