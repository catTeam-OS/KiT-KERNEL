#!/usr/bin/env bash
set -euo pipefail

PROJECT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
AERO_ARTIFACT="$HOME/Aero-Testing/kernel/aero-kernel-x86_64.tar.gz"
ARTIFACT="${1:-$AERO_ARTIFACT}"
TEST_DIR="$HOME/Aero-Testing/kernel/qemu-test"
INPUT_DIR="$TEST_DIR/input"
QEMU_WORK_DIR="$TEST_DIR/qemu"
TMP_DIR="$TEST_DIR/tmp"

if [[ $# -gt 1 ]]; then
    echo "Usage: $0 [kernel-artifact.tar.gz]" >&2
    exit 2
fi

for tool in tar awk sha256sum realpath mkdir dirname sed grep tr qemu-system-x86_64; do
    if ! command -v "$tool" >/dev/null 2>&1; then
        echo "ERROR: required tool not found: $tool" >&2
        exit 1
    fi
done

for tool in tar awk sha256sum realpath mkdir dirname sed grep tr qemu-system-x86_64; do
    if ! command -v "$tool" >/dev/null 2>&1; then
        echo "ERROR: required tool not found: $tool" >&2
        exit 1
    fi
done

LEGACY_TEST_ROOT="$(realpath -m "$HOME/KiT-Testing")"
RESOLVED_TEST_DIR="$(realpath -m "$TEST_DIR")"
case "$RESOLVED_TEST_DIR/" in
    "$LEGACY_TEST_ROOT/"*)
        echo "ERROR: refusing to write Aero QEMU evidence inside the legacy KiT-Testing tree: $RESOLVED_TEST_DIR" >&2
        exit 1
        ;;
esac

if [[ -e "$TEST_DIR" || -L "$TEST_DIR" ]]; then
    echo "ERROR: refusing to reuse existing local QEMU test directory: $TEST_DIR" >&2
    exit 1
fi

if [[ ! -r "$ARTIFACT" ]]; then
    echo "ERROR: kernel artifact is not readable: $ARTIFACT" >&2
    exit 1
fi

mkdir -p "$INPUT_DIR" "$TMP_DIR"
MANIFEST="$(tar -xOzf "$ARTIFACT" ./SHA256SUMS)"

verify_member() {
    local member="$1"
    local destination="$2"
    local expected actual

    expected="$(awk -v target="$member" '$2 == target { print $1 }' <<< "$MANIFEST")"
    if [[ ! "$expected" =~ ^[[:xdigit:]]{64}$ ]]; then
        echo "ERROR: missing or invalid SHA-256 entry for $member" >&2
        return 1
    fi

    if ! tar -xOzf "$ARTIFACT" "$member" > "$destination"; then
        echo "ERROR: could not read $member from $ARTIFACT" >&2
        return 1
    fi

    actual="$(sha256sum "$destination")"
    actual="${actual%% *}"
    if [[ "$actual" != "$expected" ]]; then
        echo "ERROR: SHA-256 mismatch for $member" >&2
        return 1
    fi
}

manifest_contains() {
    local member="$1"
    awk -v target="$member" '$2 == target { found = 1 } END { exit !found }' \
        <<< "$MANIFEST"
}

select_boot_member() {
    local metadata_key="$1"
    local aero_member="$2"
    local recorded selected

    recorded="$(sed -n "s/^${metadata_key}=//p" "$BUILD_INFO_PATH")"
    if [[ -n "$recorded" ]]; then
        case "$recorded" in
            "$aero_member") selected="./$aero_member" ;;
            *)
                echo "ERROR: unsupported $metadata_key in $BUILD_INFO_MEMBER: $recorded" >&2
                return 1
                ;;
        esac
    elif manifest_contains "./$aero_member"; then
        selected="./$aero_member"
    else
        echo "ERROR: artifact is missing Aero boot member: $aero_member" >&2
        return 1
    fi

    if ! manifest_contains "$selected"; then
        echo "ERROR: artifact manifest does not contain declared boot member: $selected" >&2
        return 1
    fi
    printf '%s\n' "$selected"
}

if manifest_contains "./aero-build-info.txt"; then
    BUILD_INFO_MEMBER="./aero-build-info.txt"
else
    echo "ERROR: artifact is missing Aero build information metadata" >&2
    exit 1
fi
BUILD_INFO_PATH="$INPUT_DIR/aero-build-info.txt"
verify_member "$BUILD_INFO_MEMBER" "$BUILD_INFO_PATH"

if manifest_contains "./boot/aero-kernel-release.txt"; then
    RELEASE_MEMBER="./boot/aero-kernel-release.txt"
else
    echo "ERROR: artifact is missing Aero kernel release metadata" >&2
    exit 1
fi
RELEASE_PATH="$INPUT_DIR/aero-kernel-release.txt"
verify_member "$RELEASE_MEMBER" "$RELEASE_PATH"

EXPECTED_RELEASE="$(tr -d '\r\n' < "$RELEASE_PATH")"
BUILD_RELEASE="$(sed -n 's/^kernel_release=//p' "$BUILD_INFO_PATH")"
if [[ ! "$EXPECTED_RELEASE" =~ ^[[:alnum:]_.+-]+$ || "$BUILD_RELEASE" != "$EXPECTED_RELEASE" ]]; then
    echo "ERROR: kernel release metadata is missing or inconsistent" >&2
    exit 1
fi
case "$EXPECTED_RELEASE" in
    *-Aero|*-Aero+) ;;
    *)
        echo "ERROR: kernel release does not have the Aero suffix: $EXPECTED_RELEASE" >&2
        exit 1
        ;;
esac

KERNEL_MEMBER="$(select_boot_member kernel_image_member "boot/aero-vmlinuz-$EXPECTED_RELEASE")"
INITRAMFS_MEMBER="$(select_boot_member initramfs_member "boot/initramfs-aero.img")"
KERNEL_IMAGE="$INPUT_DIR/aero-vmlinuz-$EXPECTED_RELEASE"
INITRAMFS_IMAGE="$INPUT_DIR/initramfs-aero.img"
verify_member "$KERNEL_MEMBER" "$KERNEL_IMAGE"
verify_member "$INITRAMFS_MEMBER" "$INITRAMFS_IMAGE"

if TMPDIR="$TMP_DIR" AERO_QEMU_TEST_WORK_DIR="$QEMU_WORK_DIR" \
    "$PROJECT_DIR/scripts/test-qemu-boot.sh" \
    "$KERNEL_IMAGE" "$INITRAMFS_IMAGE" "$EXPECTED_RELEASE"; then
    echo "PASS: AeroOS local QEMU boot test for $EXPECTED_RELEASE"
    echo "Serial log: $QEMU_WORK_DIR/serial.log"
else
    status=$?
    echo "FAIL: local QEMU boot test for $EXPECTED_RELEASE (status $status)" >&2
    echo "Serial log: $QEMU_WORK_DIR/serial.log" >&2
    exit "$status"
fi
