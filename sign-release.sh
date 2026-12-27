#!/bin/sh
# Sign a release archive with the HIDRelay release key and check the result
# against the public key pinned in app/release_key.pub.
#   HIDRELAY_SIGNING_KEY=~/.ssh/hidrelay-release sh sign-release.sh hidrelay-linux-x86_64.tar.gz
# Writes ARCHIVE.sig next to the archive. Upload it with the archive.
set -eu

if [ "$#" -ne 1 ]; then
    printf '%s\n' 'Usage: HIDRELAY_SIGNING_KEY=PRIVATE_KEY sh sign-release.sh ARCHIVE' >&2
    exit 2
fi
key=${HIDRELAY_SIGNING_KEY:?Set HIDRELAY_SIGNING_KEY to the release private key path}
archive=$1
source_dir=$(dirname -- "$(readlink -f -- "$0")")
public_key="$source_dir/app/release_key.pub"
namespace=hidrelay-release

if [ ! -f "$public_key" ]; then
    printf '%s\n' "Missing $public_key: pin the release public key first." >&2
    exit 1
fi
rm -f -- "$archive.sig"
ssh-keygen -Y sign -f "$key" -n "$namespace" "$archive"

allowed=$(mktemp)
trap 'rm -f -- "$allowed"' EXIT
printf '%s namespaces="%s" %s\n' "$namespace" "$namespace" "$(cut -d' ' -f1,2 "$public_key")" > "$allowed"
ssh-keygen -Y verify -f "$allowed" -I "$namespace" -n "$namespace" -s "$archive.sig" < "$archive"
