#!/usr/bin/env bash
set -euo pipefail

PROJECT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
KERNEL_DIR="${1:-$PROJECT_DIR/kernel/source/linux}"
ARTIFACT_DIR="${2:-$PROJECT_DIR/build/artifacts}"
KERNEL_BUILD_DIR="${AERO_KERNEL_BUILD_DIR:-$KERNEL_DIR}"
DEFCONFIG="$PROJECT_DIR/kernel/config/aero_defconfig"

if [[ ! -f "$KERNEL_BUILD_DIR/.config" ]]; then
    echo "ERROR: resolved kernel .config not found" >&2
    exit 1
fi

mkdir -p "$ARTIFACT_DIR"

for metadata_file in \
    "$ARTIFACT_DIR/aero-build-info.txt" \
    "$ARTIFACT_DIR/aero-build-toolchain.txt" \
    "$ARTIFACT_DIR/aero-build-config-hashes.txt" \
    "$ARTIFACT_DIR/SHA256SUMS"; do
    if [[ -e "$metadata_file" || -L "$metadata_file" ]]; then
        echo "ERROR: refusing to overwrite existing build metadata: $metadata_file" >&2
        exit 1
    fi
done

AERO_COMMIT="$(git -C "$PROJECT_DIR" rev-parse HEAD)"
AERO_WORKTREE_STATUS="$(git -C "$PROJECT_DIR" status --porcelain --untracked-files=all)"
if [[ -n "$AERO_WORKTREE_STATUS" ]]; then
    AERO_WORKTREE_DIRTY=true
else
    AERO_WORKTREE_DIRTY=false
fi
LINUX_COMMIT="$(git -C "$KERNEL_DIR" rev-parse HEAD)"
if [[ "$KERNEL_BUILD_DIR" == "$KERNEL_DIR" ]]; then
    KERNEL_RELEASE="$(make -s -C "$KERNEL_DIR" kernelrelease)"
else
    KERNEL_RELEASE="$(make -s -C "$KERNEL_DIR" O="$KERNEL_BUILD_DIR" kernelrelease)"
fi
SOURCE_DATE_EPOCH="${SOURCE_DATE_EPOCH:-$(git -C "$KERNEL_DIR" show -s --format=%ct HEAD)}"

case "$KERNEL_RELEASE" in
    *-Aero|*-Aero+) ;;
    *)
        echo "ERROR: kernel release does not contain the Aero suffix: $KERNEL_RELEASE" >&2
        exit 1
        ;;
esac

{
    printf 'aero_commit=%s\n' "$AERO_COMMIT"
    printf 'aero_worktree_dirty=%s\n' "$AERO_WORKTREE_DIRTY"
    printf 'linux_submodule_commit=%s\n' "$LINUX_COMMIT"
    printf 'kernel_release=%s\n' "$KERNEL_RELEASE"
    printf 'artifact_prefix=aero\n'
    printf 'artifact_archive=aero-kernel-x86_64.tar.gz\n'
    printf 'kernel_image_member=boot/aero-vmlinuz-%s\n' "$KERNEL_RELEASE"
    printf 'initramfs_member=boot/initramfs-aero.img\n'
    printf 'module_directory=modules/%s\n' "$KERNEL_RELEASE"
    printf 'build_host=%s\n' "$(uname -srm)"
    printf 'build_date_utc=%s\n' "$(date -u +%Y-%m-%dT%H:%M:%SZ)"
    printf 'source_date_epoch=%s\n' "$SOURCE_DATE_EPOCH"
    printf 'kbuild_build_timestamp=%s\n' "${KBUILD_BUILD_TIMESTAMP:-not-set}"
    printf 'kbuild_build_user=%s\n' "${KBUILD_BUILD_USER:-not-set}"
    printf 'kbuild_build_host=%s\n' "${KBUILD_BUILD_HOST:-not-set}"
} > "$ARTIFACT_DIR/aero-build-info.txt"

{
    printf 'gcc=%s\n' "$(gcc --version | head -n 1)"
    printf 'g++=%s\n' "$(g++ --version | head -n 1)"
    if command -v clang >/dev/null 2>&1; then
        printf 'clang=%s\n' "$(clang --version | head -n 1)"
    else
        printf 'clang=not-installed\n'
    fi
    printf 'ld=%s\n' "$(ld --version | head -n 1)"
    printf 'make=%s\n' "$(make --version | head -n 1)"
    printf 'python3=%s\n' "$(python3 --version 2>&1)"
    printf 'cpio=%s\n' "$(cpio --version | head -n 1)"
    printf 'gzip=%s\n' "$(gzip --version | head -n 1)"
    printf 'tar=%s\n' "$(tar --version | head -n 1)"
} > "$ARTIFACT_DIR/aero-build-toolchain.txt"

sha256sum "$DEFCONFIG" "$KERNEL_BUILD_DIR/.config" \
    | sed "s#  $PROJECT_DIR/#  #; s#  $KERNEL_BUILD_DIR/#  #" \
    > "$ARTIFACT_DIR/aero-build-config-hashes.txt"

{
    printf 'defconfig_sha256=%s\n' "$(sha256sum "$DEFCONFIG" | awk '{print $1}')"
    printf 'resolved_config_sha256=%s\n' "$(sha256sum "$KERNEL_BUILD_DIR/.config" | awk '{print $1}')"
} >> "$ARTIFACT_DIR/aero-build-info.txt"

python3 "$PROJECT_DIR/scripts/artifact_packaging.py" manifest "$ARTIFACT_DIR"
