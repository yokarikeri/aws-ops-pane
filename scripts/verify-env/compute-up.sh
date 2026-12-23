#!/usr/bin/env bash
# Create instances and load balancers for manual verification. THESE COST MONEY (roughly
# 0.07 USD per hour): remove them with compute-down.sh as soon as you are done.
#
#   AWS_PROFILE=aop-verify EXPECTED_ACCOUNT_ID=<member account id> scripts/verify-env/compute-up.sh
#
# Needs the network from network-up.sh. See docs/manual-verification.md §7.
set -euo pipefail
# shellcheck source=scripts/verify-env/lib.sh
source "$(dirname "${BASH_SOURCE[0]}")/lib.sh"

require_commands
require_account

network() { # describe-<what> <query> <name>
  aws ec2 "describe-$1" --filters "$(tag_filter)" "Name=tag:Name,Values=$3" --query "$2" --output text
}
vpc="$(network vpcs 'Vpcs[0].VpcId' aop-verify-main)"
subnet_a="$(network subnets 'Subnets[0].SubnetId' aop-verify-public-a)"
subnet_c="$(network subnets 'Subnets[0].SubnetId' aop-verify-public-c)"
[[ "$vpc" == vpc-* && "$subnet_a" == subnet-* && "$subnet_c" == subnet-* ]] \
  || die "the verification network is missing; run network-up.sh first"

TAG_VALUE="$COMPUTE_TAG_VALUE"
existing="$(aws ec2 describe-security-groups --filters "$(tag_filter)" \
  --query 'length(SecurityGroups)' --output text)"
[[ "$existing" == "0" ]] || die "compute resources already exist; run compute-down.sh first"

confirm "Create 2 instances, 2 load balancers and related resources in $REGION (about 0.07 USD/hour)?"
elb_tags=("Key=$TAG_KEY,Value=$TAG_VALUE")

info "security groups"
create_group() { # name description
  aws ec2 create-security-group --group-name "$1" --description "$2" --vpc-id "$vpc" \
    --tag-specifications "$(tag_spec security-group "$1")" --query GroupId --output text
}
alb_sg="$(create_group aop-verify-alb-sg 'Load balancer')"
web_sg="$(create_group aop-verify-web-sg 'Web servers')"
aws ec2 authorize-security-group-ingress --group-id "$alb_sg" --ip-permissions \
  'IpProtocol=tcp,FromPort=80,ToPort=80,IpRanges=[{CidrIp=10.80.0.0/16,Description=from the VPC}]' \
  > /dev/null
aws ec2 authorize-security-group-ingress --group-id "$web_sg" --ip-permissions \
  "IpProtocol=tcp,FromPort=80,ToPort=80,UserIdGroupPairs=[{GroupId=$alb_sg,Description=from the ALB}]" \
  'IpProtocol=tcp,FromPort=8000,ToPort=8080,IpRanges=[{CidrIp=10.80.0.0/16},{CidrIp=10.81.0.0/16}]' \
  'IpProtocol=icmp,FromPort=8,ToPort=-1,IpRanges=[{CidrIp=10.80.0.0/16}]' \
  "IpProtocol=-1,UserIdGroupPairs=[{GroupId=$web_sg}]" > /dev/null

info "role and instance profile"
iam_tags=("Key=$TAG_KEY,Value=$TAG_VALUE")
partition="$(aws sts get-caller-identity --query Arn --output text | cut -d: -f2)"
aws iam create-role --role-name "$WEB_ROLE_NAME" --path /aop-verify/ --tags "${iam_tags[@]}" \
  --description "aws-ops-pane manual verification" --assume-role-policy-document \
  '{"Version":"2012-10-17","Statement":[{"Effect":"Allow","Principal":{"Service":"ec2.amazonaws.com"},"Action":"sts:AssumeRole"}]}' \
  > /dev/null
aws iam attach-role-policy --role-name "$WEB_ROLE_NAME" \
  --policy-arn "arn:$partition:iam::aws:policy/AmazonSSMManagedInstanceCore"
aws iam put-role-policy --role-name "$WEB_ROLE_NAME" --policy-name describe-tags --policy-document \
  '{"Version":"2012-10-17","Statement":[{"Effect":"Allow","Action":"ec2:DescribeTags","Resource":"*"}]}'
aws iam create-instance-profile --instance-profile-name "$WEB_ROLE_NAME" --path /aop-verify/ \
  --tags "${iam_tags[@]}" > /dev/null
aws iam add-role-to-instance-profile --instance-profile-name "$WEB_ROLE_NAME" --role-name "$WEB_ROLE_NAME"
aws iam wait instance-profile-exists --instance-profile-name "$WEB_ROLE_NAME"

info "instances"
image="$(aws ssm get-parameter --query Parameter.Value --output text \
  --name /aws/service/ami-amazon-linux-latest/al2023-ami-kernel-default-arm64)"
user_data=$'#!/bin/bash\nmkdir -p /srv/www && cd /srv/www && echo ok > index.html\nnohup python3 -m http.server 80 &'
errors="$(mktemp)"
trap 'rm -f "$errors"' EXIT
run_instance() { # name subnet
  local attempt
  for attempt in 1 2 3 4 5 6; do # a new instance profile takes a while to be usable
    aws ec2 run-instances --image-id "$image" --instance-type t4g.nano --subnet-id "$2" \
      --security-group-ids "$web_sg" --iam-instance-profile "Name=$WEB_ROLE_NAME" \
      --metadata-options HttpTokens=required --user-data "$user_data" \
      --tag-specifications "$(tag_specs "$(tag_spec instance "$1")" \
        "$(tag_spec volume "$1-root")" "$(tag_spec network-interface "$1-eni")")" \
      --query 'Instances[0].InstanceId' --output text 2> "$errors" && return 0
    grep -q 'Invalid IAM Instance Profile' "$errors" || break
    sleep 5
  done
  cat "$errors" >&2
  return 1
}
web1="$(run_instance aop-verify-web-01 "$subnet_a")"
web2="$(run_instance aop-verify-ウェブ-02 "$subnet_c")"
aws ec2 wait instance-running --instance-ids "$web1" "$web2"

info "volumes, Elastic IP, network interface, AMI"
zone="$(aws ec2 describe-subnets --subnet-ids "$subnet_a" --query 'Subnets[0].AvailabilityZone' --output text)"
create_volume() { # name
  aws ec2 create-volume --availability-zone "$zone" --size 1 --volume-type gp3 --encrypted \
    --tag-specifications "$(tag_spec volume "$1")" --query VolumeId --output text
}
data="$(create_volume aop-verify-data)"
create_volume aop-verify-unattached > /dev/null
aws ec2 wait volume-available --volume-ids "$data"
aws ec2 attach-volume --volume-id "$data" --instance-id "$web1" --device /dev/sdf > /dev/null
address="$(aws ec2 allocate-address --domain vpc \
  --tag-specifications "$(tag_spec elastic-ip aop-verify-eip)" --query AllocationId --output text)"
aws ec2 associate-address --allocation-id "$address" --instance-id "$web1" > /dev/null
aws ec2 create-network-interface --subnet-id "$subnet_a" --groups "$web_sg" \
  --description "aop-verify spare interface" \
  --tag-specifications "$(tag_spec network-interface)" > /dev/null
aws ec2 create-image --instance-id "$web1" --name "aop-verify-$(date +%Y%m%d%H%M%S)" --no-reboot \
  --tag-specifications "$(tag_specs "$(tag_spec image)" "$(tag_spec snapshot)")" > /dev/null

info "load balancers"
create_target_group() { # name, then options
  local name="$1"
  shift
  aws elbv2 create-target-group --name "$name" --vpc-id "$vpc" --port 80 "$@" \
    --tags "${elb_tags[@]}" --query 'TargetGroups[0].TargetGroupArn' --output text
}
create_balancer() { # name type, then options
  local name="$1" type="$2"
  shift 2
  aws elbv2 create-load-balancer --name "$name" --type "$type" --scheme internal \
    --subnets "$subnet_a" "$subnet_c" --tags "${elb_tags[@]}" "$@" \
    --query 'LoadBalancers[0].LoadBalancerArn' --output text
}
web_tg="$(create_target_group aop-verify-web --protocol HTTP --target-type instance)"
canary_tg="$(create_target_group aop-verify-canary --protocol HTTP --target-type ip)"
alb_tg="$(create_target_group aop-verify-to-alb --protocol TCP --target-type alb)"
web2_ip="$(aws ec2 describe-instances --instance-ids "$web2" \
  --query 'Reservations[0].Instances[0].PrivateIpAddress' --output text)"
aws elbv2 register-targets --target-group-arn "$web_tg" --targets "Id=$web1" "Id=$web2"
aws elbv2 register-targets --target-group-arn "$canary_tg" --targets "Id=$web2_ip"

alb="$(create_balancer aop-verify-alb application --security-groups "$alb_sg")"
nlb="$(create_balancer aop-verify-nlb network)"
listener="$(aws elbv2 create-listener --load-balancer-arn "$alb" --protocol HTTP --port 80 \
  --default-actions "Type=forward,TargetGroupArn=$web_tg" --query 'Listeners[0].ListenerArn' --output text)"
create_rule() { # priority conditions actions
  aws elbv2 create-rule --listener-arn "$listener" --priority "$1" --conditions "$2" --actions "$3" > /dev/null
}
create_rule 10 '[{"Field":"path-pattern","PathPatternConfig":{"Values":["/api/*","/v2/*"]}}]' \
  "[{\"Type\":\"forward\",\"ForwardConfig\":{\"TargetGroups\":[{\"TargetGroupArn\":\"$web_tg\",\"Weight\":90},{\"TargetGroupArn\":\"$canary_tg\",\"Weight\":10}]}}]"
create_rule 20 '[{"Field":"host-header","HostHeaderConfig":{"Values":["old.example.com"]}},{"Field":"http-header","HttpHeaderConfig":{"HttpHeaderName":"X-Env","Values":["dev"]}}]' \
  '[{"Type":"redirect","RedirectConfig":{"Protocol":"HTTPS","Port":"443","Host":"www.example.com","StatusCode":"HTTP_301"}}]'
create_rule 30 '[{"Field":"query-string","QueryStringConfig":{"Values":[{"Key":"debug","Value":"1"}]}}]' \
  '[{"Type":"fixed-response","FixedResponseConfig":{"StatusCode":"404","ContentType":"text/plain"}}]'
aws elbv2 wait load-balancer-available --load-balancer-arns "$alb" "$nlb"
aws elbv2 register-targets --target-group-arn "$alb_tg" --targets "Id=$alb"
aws elbv2 create-listener --load-balancer-arn "$nlb" --protocol TCP --port 80 \
  --default-actions "Type=forward,TargetGroupArn=$alb_tg" > /dev/null

info "created. Remove it when done:  scripts/verify-env/compute-down.sh"
