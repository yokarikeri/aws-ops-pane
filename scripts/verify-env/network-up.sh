#!/usr/bin/env bash
# Create the network resources used for manual verification (all free of charge).
#
#   AWS_PROFILE=aop-verify EXPECTED_ACCOUNT_ID=<member account id> scripts/verify-env/network-up.sh
#
# What it creates is listed in docs/manual-verification.md §4. Remove everything with down.sh.
set -euo pipefail
# shellcheck source=scripts/verify-env/lib.sh
source "$(dirname "${BASH_SOURCE[0]}")/lib.sh"

require_commands
require_account

count="$(aws ec2 describe-vpcs --filters "$(tag_filter)" --query 'length(Vpcs)' --output text)"
[[ "$count" == "0" ]] || die "$count verification VPC(s) already exist; run down.sh first"

mapfile -t zones < <(aws ec2 describe-availability-zones \
  --filters Name=state,Values=available Name=zone-type,Values=availability-zone \
  --query 'AvailabilityZones[].ZoneName' --output text | tr '\t' '\n' | sort | head -2)
[[ "${#zones[@]}" -eq 2 ]] || die "need two availability zones, found ${#zones[@]}"
az1="${zones[0]}"
az2="${zones[1]}"

confirm "Create 2 VPCs, 7 subnets, 2 route tables and an internet gateway in $REGION?"

create_vpc() { # name cidr
  aws ec2 create-vpc --cidr-block "$2" --tag-specifications "$(tag_spec vpc "$1")" \
    --query Vpc.VpcId --output text
}

create_subnet() { # vpc cidr zone [name]
  aws ec2 create-subnet --vpc-id "$1" --cidr-block "$2" --availability-zone "$3" \
    --tag-specifications "$(tag_spec subnet "${4:-}")" --query Subnet.SubnetId --output text
}

create_route_table() { # vpc name
  aws ec2 create-route-table --vpc-id "$1" --tag-specifications "$(tag_spec route-table "$2")" \
    --query RouteTable.RouteTableId --output text
}

associate() { # route-table subnet
  aws ec2 associate-route-table --route-table-id "$1" --subnet-id "$2" \
    --query AssociationId --output text > /dev/null
}

info "VPCs"
main_vpc="$(create_vpc "$NAME_PREFIX-main" 10.80.0.0/16)"
isolated_vpc="$(create_vpc "$NAME_PREFIX-isolated" 10.90.0.0/16)"
aws ec2 wait vpc-available --vpc-ids "$main_vpc" "$isolated_vpc"
# A secondary CIDR, to see the "Additional CIDRs" field on the detail screen.
aws ec2 associate-vpc-cidr-block --vpc-id "$main_vpc" --cidr-block 10.81.0.0/16 > /dev/null

info "subnets"
public_a="$(create_subnet "$main_vpc" 10.80.0.0/24 "$az1" "$NAME_PREFIX-public-a")"
public_c="$(create_subnet "$main_vpc" 10.80.1.0/24 "$az2" "$NAME_PREFIX-public-c")"
private_a="$(create_subnet "$main_vpc" 10.80.10.0/24 "$az1" "$NAME_PREFIX-private-a")"
# A long name and a Japanese name, to see truncation and full-width characters in the table.
private_c="$(create_subnet "$main_vpc" 10.80.11.0/24 "$az2" \
  "$NAME_PREFIX-private-c-with-a-deliberately-long-name-to-check-truncation")"
japanese="$(create_subnet "$main_vpc" 10.80.12.0/24 "$az1" "$NAME_PREFIX-検証用の日本語名サブネット")"
# No Name tag: the table must fall back to the ID.
unnamed="$(create_subnet "$main_vpc" 10.80.20.0/24 "$az2")"
isolated_a="$(create_subnet "$isolated_vpc" 10.90.0.0/24 "$az1" "$NAME_PREFIX-isolated-a")"

info "internet gateway"
igw="$(aws ec2 create-internet-gateway \
  --tag-specifications "$(tag_spec internet-gateway "$NAME_PREFIX-igw")" \
  --query InternetGateway.InternetGatewayId --output text)"
aws ec2 attach-internet-gateway --internet-gateway-id "$igw" --vpc-id "$main_vpc"

info "route tables"
public_rt="$(create_route_table "$main_vpc" "$NAME_PREFIX-public-rt")"
aws ec2 create-route --route-table-id "$public_rt" --destination-cidr-block 0.0.0.0/0 \
  --gateway-id "$igw" > /dev/null
associate "$public_rt" "$public_a"
associate "$public_rt" "$public_c"
private_rt="$(create_route_table "$main_vpc" "$NAME_PREFIX-private-rt")"
associate "$private_rt" "$private_a"
# private-c, the Japanese-named and the unnamed subnet have no explicit association:
# the VPC's main route table (left unnamed on purpose) is in effect for them.

cat <<SUMMARY

Created in $REGION (account $ACCOUNT_ID):
  VPC  $main_vpc  $NAME_PREFIX-main      10.80.0.0/16 (+10.81.0.0/16)
  VPC  $isolated_vpc  $NAME_PREFIX-isolated  10.90.0.0/16
  Subnets  $public_a $public_c -> $public_rt ($NAME_PREFIX-public-rt, 0.0.0.0/0 -> $igw)
           $private_a -> $private_rt ($NAME_PREFIX-private-rt)
           $private_c $japanese $unnamed -> main route table of $main_vpc
           $isolated_a -> main route table of $isolated_vpc

Remove everything:  scripts/verify-env/down.sh
SUMMARY
