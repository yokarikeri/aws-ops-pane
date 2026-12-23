#!/usr/bin/env bash
# Shared helpers for the verification-environment scripts.
# See docs/manual-verification.md. Source this file; do not run it.

export AWS_PAGER=""

# Every resource the scripts create carries this tag, and only tagged VPCs are torn down.
TAG_KEY="aws-ops-pane:verify"
TAG_VALUE="network"
NAME_PREFIX="aop-verify"
LIMITED_ROLE_NAME="aop-verify-limited"
COMPUTE_TAG_VALUE="compute"
WEB_ROLE_NAME="aop-verify-web"

die() {
  echo "error: $*" >&2
  exit 1
}

info() {
  echo "==> $*"
}

require_commands() {
  local command
  for command in aws "$@"; do
    command -v "$command" > /dev/null || die "required command not found: $command"
  done
}

# Refuse to touch any account other than the one named in EXPECTED_ACCOUNT_ID.
require_account() {
  [[ -n "${EXPECTED_ACCOUNT_ID:-}" ]] \
    || die "set EXPECTED_ACCOUNT_ID to the 12-digit ID of the verification account"
  local actual
  actual="$(aws sts get-caller-identity --query Account --output text)" \
    || die "cannot identify the caller; log in first (for example: aws sso login --profile <name>)"
  [[ "$actual" == "$EXPECTED_ACCOUNT_ID" ]] \
    || die "the credentials belong to account $actual, not EXPECTED_ACCOUNT_ID=$EXPECTED_ACCOUNT_ID"
  ACCOUNT_ID="$actual"
  REGION="$(aws configure get region || true)"
  REGION="${AWS_REGION:-${AWS_DEFAULT_REGION:-$REGION}}"
  [[ -n "$REGION" ]] || die "no region; set AWS_REGION"
  export AWS_REGION="$REGION"
  info "account $ACCOUNT_ID, region $REGION, profile ${AWS_PROFILE:-(default)}"
}

# Ask before changing anything, unless ASSUME_YES=1.
confirm() {
  [[ "${ASSUME_YES:-}" == "1" ]] && return 0
  local answer
  read -r -p "$1 [y/N] " answer
  [[ "$answer" == "y" || "$answer" == "Y" ]] || die "cancelled"
}

# tag_spec <resource-type> [name]  ->  JSON for --tag-specifications
tag_spec() {
  local tags
  tags="{\"Key\":\"$TAG_KEY\",\"Value\":\"$TAG_VALUE\"}"
  if [[ -n "${2:-}" ]]; then
    tags="{\"Key\":\"Name\",\"Value\":\"$2\"},$tags"
  fi
  printf '[{"ResourceType":"%s","Tags":[%s]}]' "$1" "$tags"
}

# Merge several tag_spec results: the CLI takes a single JSON array.
tag_specs() {
  local joined="" spec
  for spec in "$@"; do
    joined+="${joined:+,}${spec:1:-1}"
  done
  printf '[%s]' "$joined"
}

tag_filter() {
  printf 'Name=tag:%s,Values=%s' "$TAG_KEY" "$TAG_VALUE"
}
