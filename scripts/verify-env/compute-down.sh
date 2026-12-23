#!/usr/bin/env bash
# Remove everything compute-up.sh created in this account and region.
#
#   AWS_PROFILE=aop-verify EXPECTED_ACCOUNT_ID=<member account id> scripts/verify-env/compute-down.sh
#
# Only resources carrying the tag aws-ops-pane:verify=compute are touched. Safe to run again
# after an interruption, and after a compute-up.sh that failed half way.
set -euo pipefail
# shellcheck source=scripts/verify-env/lib.sh
source "$(dirname "${BASH_SOURCE[0]}")/lib.sh"

require_commands
require_account
# shellcheck disable=SC2034  # read by tag_filter
TAG_VALUE="$COMPUTE_TAG_VALUE"

list() { # words on one line -> one per line, dropping "None"
  tr '\t' '\n' | grep -v -e '^None$' -e '^$' || true
}
tagged() { # describe-<what> <query> [filter...]
  local what="$1" query="$2"
  shift 2
  aws ec2 "describe-$what" --filters "$(tag_filter)" "$@" --query "$query" --output text | list
}
tagged_elb() { # resource type (loadbalancer | targetgroup)
  aws resourcegroupstaggingapi get-resources --resource-type-filters "elasticloadbalancing:$1" \
    --tag-filters "Key=$TAG_KEY,Values=$TAG_VALUE" \
    --query 'ResourceTagMappingList[].ResourceARN' --output text | list
}

mapfile -t balancers < <(tagged_elb loadbalancer)
mapfile -t target_groups < <(tagged_elb targetgroup)
mapfile -t instances < <(tagged instances 'Reservations[].Instances[].InstanceId' \
  Name=instance-state-name,Values=pending,running,stopping,stopped)
mapfile -t groups < <(tagged security-groups 'SecurityGroups[].GroupId')
info "to remove: ${#balancers[@]} load balancer(s), ${#target_groups[@]} target group(s)," \
  "${#instances[@]} instance(s), ${#groups[@]} security group(s) and what belongs to them"
confirm "Delete these resources?"

info "load balancers and instances"
# A load balancer that is registered as a target cannot be deleted.
for arn in "${target_groups[@]}"; do
  while read -r id; do
    aws elbv2 deregister-targets --target-group-arn "$arn" --targets "Id=$id"
  done < <(aws elbv2 describe-target-health --target-group-arn "$arn" \
    --query 'TargetHealthDescriptions[?TargetHealth.State!=`draining`].Target.Id' --output text | list)
done
delete_balancer() { # arn; the deregistration takes a moment to be noticed
  local error
  for _ in $(seq 1 30); do
    error="$(aws elbv2 delete-load-balancer --load-balancer-arn "$1" 2>&1)" && return 0
    [[ "$error" == *ResourceInUse* ]] || break
    sleep 10
  done
  die "$error"
}
for arn in "${balancers[@]}"; do
  delete_balancer "$arn"
done
if [[ "${#instances[@]}" -gt 0 ]]; then
  aws ec2 terminate-instances --instance-ids "${instances[@]}" > /dev/null
  aws ec2 wait instance-terminated --instance-ids "${instances[@]}"
fi
if [[ "${#balancers[@]}" -gt 0 ]]; then
  aws elbv2 wait load-balancers-deleted --load-balancer-arns "${balancers[@]}"
fi
for arn in "${target_groups[@]}"; do
  aws elbv2 delete-target-group --target-group-arn "$arn"
done

info "addresses, interfaces, volumes, AMIs"
while read -r id; do
  aws ec2 release-address --allocation-id "$id"
done < <(tagged addresses 'Addresses[].AllocationId')
while read -r id; do
  aws ec2 delete-network-interface --network-interface-id "$id"
done < <(tagged network-interfaces 'NetworkInterfaces[].NetworkInterfaceId' Name=status,Values=available)
while read -r id; do
  aws ec2 delete-volume --volume-id "$id"
done < <(tagged volumes 'Volumes[].VolumeId' Name=status,Values=available)
while read -r id; do
  aws ec2 deregister-image --image-id "$id" > /dev/null
done < <(aws ec2 describe-images --owners self --filters "$(tag_filter)" \
  --query 'Images[].ImageId' --output text | list)
while read -r id; do
  aws ec2 delete-snapshot --snapshot-id "$id"
done < <(aws ec2 describe-snapshots --owner-ids self --filters "$(tag_filter)" \
  --query 'Snapshots[].SnapshotId' --output text | list)

info "security groups (the load balancers' interfaces take a while to disappear)"
for _ in $(seq 1 30); do
  remaining=()
  while read -r id; do
    aws ec2 delete-security-group --group-id "$id" > /dev/null 2>&1 || remaining+=("$id")
  done < <(tagged security-groups 'SecurityGroups[].GroupId')
  [[ "${#remaining[@]}" -eq 0 ]] && break
  sleep 10
done
[[ "${#remaining[@]}" -eq 0 ]] || die "still in use: ${remaining[*]}; run this script again later"

if aws iam get-instance-profile --instance-profile-name "$WEB_ROLE_NAME" > /dev/null 2>&1; then
  aws iam remove-role-from-instance-profile --instance-profile-name "$WEB_ROLE_NAME" \
    --role-name "$WEB_ROLE_NAME" 2> /dev/null || true
  aws iam delete-instance-profile --instance-profile-name "$WEB_ROLE_NAME"
fi
if aws iam get-role --role-name "$WEB_ROLE_NAME" > /dev/null 2>&1; then
  while read -r arn; do
    aws iam detach-role-policy --role-name "$WEB_ROLE_NAME" --policy-arn "$arn"
  done < <(aws iam list-attached-role-policies --role-name "$WEB_ROLE_NAME" \
    --query 'AttachedPolicies[].PolicyArn' --output text | list)
  while read -r name; do
    aws iam delete-role-policy --role-name "$WEB_ROLE_NAME" --policy-name "$name"
  done < <(aws iam list-role-policies --role-name "$WEB_ROLE_NAME" --query PolicyNames --output text | list)
  aws iam delete-role --role-name "$WEB_ROLE_NAME"
fi
info "done"
