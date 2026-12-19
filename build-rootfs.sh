#!/usr/bin/env bash
set -euo pipefail

PROJECT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
for command_name in realpath python3 cpio gzip find mkdir mktemp cp ln chmod mv rm sort; do
    if ! command -v "$command_name" >/dev/null 2>&1; then
        echo "AeroOS build error: required tool not found: $command_name." >&2
        exit 1
    fi
done
BUILD_DIR="$(realpath -m "${AERO_BUILD_DIR:-$PROJECT_DIR/build}")"
case "$BUILD_DIR/" in
    "$PROJECT_DIR/build/"*) ;;
    *)
        echo "AeroOS build error: AERO_BUILD_DIR must be inside $PROJECT_DIR/build." >&2
        exit 1
        ;;
esac
ROOTFS_DIR="$BUILD_DIR/rootfs"
INITRAMFS_IMAGE="$BUILD_DIR/initramfs-aero.img"
BUSYBOX_BIN="${AERO_BUSYBOX:-$(command -v busybox || true)}"
AERO_CONSOLE_MODE="${AERO_CONSOLE_MODE:-development}"

for output in "$ROOTFS_DIR" "$INITRAMFS_IMAGE"; do
    if [[ -e "$output" || -L "$output" ]]; then
        echo "AeroOS build error: refusing to replace existing build output: $output" >&2
        exit 1
    fi
done
if [[ -z "$BUSYBOX_BIN" || ! -x "$BUSYBOX_BIN" ]]; then
    echo "AeroOS build error: BusyBox not found." >&2
    exit 1
fi

for cmd in python3 cpio gzip find realpath mkdir mktemp cp ln chmod mv rm; do
    command -v "$cmd" >/dev/null || {
        echo "AeroOS build error: required tool not found: $cmd." >&2
        exit 1
    }
done

python3 "$PROJECT_DIR/scripts/stage_rootfs.py" \
    --check-source "$PROJECT_DIR/rootfs"

mkdir -p "$BUILD_DIR"
STAGING_DIR="$(mktemp -d "$BUILD_DIR/.rootfs-aero.XXXXXX")"
STAGING_SOURCE="$STAGING_DIR"
INITRAMFS_TMP="$(mktemp "$BUILD_DIR/.initramfs-aero.XXXXXX")"
PUBLISHED_ROOTFS=0
PUBLISHED_INITRAMFS=0

cleanup_partial_outputs() {
    status="${1:-$?}"
    trap - EXIT
    if [[ $status -ne 0 && $PUBLISHED_ROOTFS -eq 1 ]]; then
        if mv -T -- "$ROOTFS_DIR" "$STAGING_SOURCE"; then
            STAGING_DIR="$STAGING_SOURCE"
            PUBLISHED_ROOTFS=0
            if [[ $PUBLISHED_INITRAMFS -eq 1 && -e "$INITRAMFS_IMAGE" ]]; then
                rm -f -- "$INITRAMFS_IMAGE"
                PUBLISHED_INITRAMFS=0
            fi
            echo "ERROR: interrupted publication rolled back; no complete AeroOS build was published." >&2
        else
            echo "ERROR: interrupted publication rollback failed; partial rootfs may remain at $ROOTFS_DIR" >&2
        fi
    fi
    if [[ -n "${STAGING_DIR:-}" && -d "$STAGING_DIR" ]]; then
        rm -rf -- "$STAGING_DIR"
    fi
    if [[ -n "${INITRAMFS_TMP:-}" && -e "$INITRAMFS_TMP" ]]; then
        rm -f -- "$INITRAMFS_TMP"
    fi
    exit "$status"
}
trap cleanup_partial_outputs EXIT
trap 'cleanup_partial_outputs 129' HUP
trap 'cleanup_partial_outputs 130' INT
trap 'cleanup_partial_outputs 143' TERM

python3 "$PROJECT_DIR/scripts/stage_rootfs.py" \
    "$PROJECT_DIR/rootfs" "$STAGING_DIR"
cp "$BUSYBOX_BIN" "$STAGING_DIR/bin/busybox"
chmod 0755 "$STAGING_DIR/bin/busybox"

APPLET_LIST="$("$STAGING_DIR/bin/busybox" --list)" || {
    echo "AeroOS build error: could not enumerate BusyBox applets." >&2
    exit 1
}
while IFS= read -r applet; do
    [[ -z "$applet" || "$applet" == "busybox" ]] && continue
    ln -sfn busybox "$STAGING_DIR/bin/$applet"
done <<< "$APPLET_LIST"

python3 "$PROJECT_DIR/scripts/configure_root_console.py" \
    --rootfs "$STAGING_DIR" \
    --mode "$AERO_CONSOLE_MODE"

(
    cd "$STAGING_DIR"
    find . -print0 \
        | LC_ALL=C sort -z \
        | cpio --null --create --format=newc --reproducible --owner=0:0 \
        | gzip -n -9 > "$INITRAMFS_TMP"
)

if [[ -e "$ROOTFS_DIR" || -L "$ROOTFS_DIR" ]]; then
    echo "AeroOS build error: refusing to publish because destination appeared: $ROOTFS_DIR" >&2
    exit 1
fi
if [[ -e "$INITRAMFS_IMAGE" || -L "$INITRAMFS_IMAGE" ]]; then
    echo "AeroOS build error: refusing to publish because destination appeared: $INITRAMFS_IMAGE" >&2
    exit 1
fi

if command -v mv >/dev/null 2>&1; then
    MV_ARGS=(-T --)
else
    echo "AeroOS build error: mv is required." >&2
    exit 1
fi

if mv "${MV_ARGS[@]}" "$STAGING_DIR" "$ROOTFS_DIR"; then
    PUBLISHED_ROOTFS=1
else
    echo "AeroOS build error: could not publish rootfs directory: $ROOTFS_DIR" >&2
    exit 1
fi
STAGING_DIR=""

if mv "${MV_ARGS[@]}" "$INITRAMFS_TMP" "$INITRAMFS_IMAGE"; then
    INITRAMFS_TMP=""
    PUBLISHED_INITRAMFS=1
else
    echo "ERROR: initramfs publication failed; attempting rootfs rollback." >&2
    if mv -T -- "$ROOTFS_DIR" "$STAGING_SOURCE"; then
        STAGING_DIR="$STAGING_SOURCE"
        echo "ERROR: rootfs rollout rolled back; no complete AeroOS build was published." >&2
        PUBLISHED_ROOTFS=0
        exit 1
    fi
    echo "ERROR: rootfs remains partially published at $ROOTFS_DIR; initramfs is absent at $INITRAMFS_IMAGE" >&2
    PUBLISHED_ROOTFS=1
    exit 1
fi

PUBLISHED_ROOTFS=0
PUBLISHED_INITRAMFS=0
echo "AeroOS initramfs ready: $INITRAMFS_IMAGE"
