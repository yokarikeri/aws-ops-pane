#!/usr/bin/env bash
# Remove everything the verification scripts created in this account and region.
#
#   AWS_PROFILE=aop-verify EXPECTED_ACCOUNT_ID=<member account id> scripts/verify-env/down.sh
#
# Only VPCs carrying the verification tag are touched, together with what is inside them.
# The limited role is removed too, if it exists. The member account itself is kept.
set -euo pipefail
# shellcheck source=scripts/verify-env/lib.sh
source "$(dirname "${BASH_SOURCE[0]}")/lib.sh"

require_commands
require_account

list() { # words on one line -> one per line, dropping "None"
  tr '\t' '\n' | grep -v -e '^None$' -e '^$' || true
}

mapfile -t vpcs < <(aws ec2 describe-vpcs --filters "$(tag_filter)" \
  --query 'Vpcs[].VpcId' --output text | list)
role_exists=false
if aws iam get-role --role-name "$LIMITED_ROLE_NAME" > /dev/null 2>&1; then
  role_exists=true
fi

if [[ "${#vpcs[@]}" -eq 0 ]] && ! $role_exists; then
  info "nothing to remove"
  exit 0
fi
info "to remove: ${#vpcs[@]} VPC(s) ${vpcs[*]:-} and their contents; limited role: $role_exists"
confirm "Delete these resources?"

for vpc in "${vpcs[@]}"; do
  info "$vpc"
  vpc_filter="Name=vpc-id,Values=$vpc"

  while read -r table; do
    main="$(aws ec2 describe-route-tables --route-table-ids "$table" \
      --query 'length(RouteTables[0].Associations[?Main==`true`])' --output text)"
    [[ "$main" == "0" ]] || continue # the main route table goes away with the VPC
    while read -r association; do
      aws ec2 disassociate-route-table --association-id "$association"
    done < <(aws ec2 describe-route-tables --route-table-ids "$table" \
      --query 'RouteTables[0].Associations[].RouteTableAssociationId' --output text | list)
    aws ec2 delete-route-table --route-table-id "$table"
  done < <(aws ec2 describe-route-tables --filters "$vpc_filter" \
    --query 'RouteTables[].RouteTableId' --output text | list)

  while read -r gateway; do
    aws ec2 detach-internet-gateway --internet-gateway-id "$gateway" --vpc-id "$vpc"
    aws ec2 delete-internet-gateway --internet-gateway-id "$gateway"
  done < <(aws ec2 describe-internet-gateways --filters "Name=attachment.vpc-id,Values=$vpc" \
    --query 'InternetGateways[].InternetGatewayId' --output text | list)

  while read -r subnet; do
    aws ec2 delete-subnet --subnet-id "$subnet"
  done < <(aws ec2 describe-subnets --filters "$vpc_filter" \
    --query 'Subnets[].SubnetId' --output text | list)

  aws ec2 delete-vpc --vpc-id "$vpc"
done

if $role_exists; then
  info "role $LIMITED_ROLE_NAME"
  while read -r policy; do
    aws iam delete-role-policy --role-name "$LIMITED_ROLE_NAME" --policy-name "$policy"
  done < <(aws iam list-role-policies --role-name "$LIMITED_ROLE_NAME" \
    --query 'PolicyNames' --output text | list)
  aws iam delete-role --role-name "$LIMITED_ROLE_NAME"
fi
info "done"
