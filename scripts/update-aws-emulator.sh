#!/usr/bin/env bash
# Update AWS Emulator to the latest LTS release (Debian package).
#
# The package signature is verified before anything is installed:
#   1. download the package, its signature and the AWS publishing key
#   2. check that the key has the expected fingerprint
#   3. check that the signature is valid and was made by that key
#   4. install with apt-get (needs sudo)
#
# Usage: scripts/update-aws-emulator.sh [--check] [--force]
#   --check   download and verify only; do not install
#   --force   install even if the installed version is already the latest
#
# See docs/specs/09-dev-environment.md §3.6.
set -euo pipefail

BASE_URL="https://downloads.aws.com/aws-emulator/packages/aws-emulator/LTS/latest"
KEY_URL="https://downloads.aws.com/keys/gpg/current.asc"
SIGNER="ssm-publishing@amazon.com"
# 98BC F336 A3BE 53B7 34E9  67C5 2E5B F49B D940 F624
EXPECTED_FINGERPRINT="98BCF336A3BE53B734E967C52E5BF49BD940F624"

die() {
  echo "error: $*" >&2
  exit 1
}

check_only=false
force=false
for arg in "$@"; do
  case "$arg" in
    --check) check_only=true ;;
    --force) force=true ;;
    -h | --help)
      sed -n '2,15p' "$0" | sed 's/^# \{0,1\}//'
      exit 0
      ;;
    *) die "unknown option: $arg (see --help)" ;;
  esac
done

for command in curl gpg dpkg dpkg-deb apt-get; do
  command -v "$command" > /dev/null || die "required command not found: $command"
done

case "$(dpkg --print-architecture)" in
  amd64) package="aws-emulator_amd64.deb" ;;
  arm64) package="aws-emulator_arm64.deb" ;;
  *) die "unsupported architecture: $(dpkg --print-architecture)" ;;
esac

# Compare package versions (for example 1.0.487-1), not the "Version:" line of the binary.
installed_version="$(dpkg-query -W -f='${Version}' aws-emulator 2> /dev/null || true)"
echo "installed: ${installed_version:-none}"

workdir="$(mktemp -d)"
trap 'rm -rf -- "$workdir"' EXIT
cd "$workdir"

echo "downloading $package ..."
curl -fsSLO "$BASE_URL/$package"
curl -fsSLO "$BASE_URL/$package.sig"
curl -fsSLo aws-publishing.asc "$KEY_URL"

# A private keyring: the check does not depend on, or change, the user's own keys.
export GNUPGHOME="$workdir/gnupg"
mkdir -m 700 "$GNUPGHOME"
gpg --batch --quiet --import aws-publishing.asc

fingerprint="$(gpg --batch --with-colons --fingerprint "$SIGNER" | awk -F: '$1 == "fpr" {print $10; exit}')"
[[ "$fingerprint" == "$EXPECTED_FINGERPRINT" ]] \
  || die "unexpected key fingerprint: ${fingerprint:-none} (expected $EXPECTED_FINGERPRINT)"
echo "key fingerprint: ok"

# VALIDSIG's last field is the fingerprint of the primary key that made the signature.
status="$(gpg --batch --status-fd 1 --verify "$package.sig" "$package" 2> /dev/null || true)"
signed_by="$(awk '$2 == "VALIDSIG" {print $NF; exit}' <<< "$status")"
if grep -q ' BADSIG ' <<< "$status" || [[ "$signed_by" != "$EXPECTED_FINGERPRINT" ]]; then
  die "signature verification failed for $package"
fi
echo "signature: ok"

latest_version="$(dpkg-deb -f "$package" Version)"
echo "latest:    $latest_version"

if $check_only; then
  echo "verified only (--check); nothing installed"
  exit 0
fi
if [[ "$installed_version" == "$latest_version" ]] && ! $force; then
  echo "already up to date"
  exit 0
fi
if pgrep -x aws-emulator > /dev/null; then
  die "AWS Emulator is running (pid $(pgrep -x aws-emulator | tr '\n' ' ')). Stop it first; its in-memory state is lost on update."
fi

echo "installing $latest_version (sudo) ..."
if [[ "$(id -u)" -eq 0 ]]; then
  apt-get install -y "./$package"
else
  sudo apt-get install -y "./$package"
fi
echo "installed:"
if command -v aws-emulator > /dev/null; then
  aws-emulator -v
else
  /opt/aws-emulator/bin/aws-emulator -v
fi
