#!/usr/bin/env bash
set -euo pipefail

if [[ $# -ne 3 ]]; then
    echo "Usage: $0 <kernel-bzImage> <initramfs.cpio.gz> <expected-kernel-release>" >&2
    exit 2
fi

KERNEL="$1"
INITRAMFS="$2"
EXPECTED_RELEASE="$3"
PROJECT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"

case "$EXPECTED_RELEASE" in
    *-Aero|*-Aero+) ;;
    *)
        echo "ERROR: expected kernel release does not have the Aero suffix: $EXPECTED_RELEASE" >&2
        exit 1
        ;;
esac
if [[ ! -r "$KERNEL" ]]; then
    echo "ERROR: kernel image is not readable: $KERNEL" >&2
    exit 1
fi
if [[ ! -r "$INITRAMFS" ]]; then
    echo "ERROR: initramfs is not readable: $INITRAMFS" >&2
    exit 1
fi
for tool in timeout qemu-system-x86_64 mktemp mkdir cp grep sed dirname chmod xorriso; do
    if ! command -v "$tool" >/dev/null 2>&1; then
        echo "ERROR: required tool not found: $tool" >&2
        exit 1
    fi
done
if [[ -n "${AERO_QEMU_TEST_WORK_DIR:-}" ]]; then
    if ! command -v realpath >/dev/null 2>&1; then
        echo "ERROR: required tool not found: realpath" >&2
        exit 1
    fi
fi
if command -v grub-mkrescue >/dev/null 2>&1; then
    GRUB_RESCUE="$(command -v grub-mkrescue)"
elif command -v grub2-mkrescue >/dev/null 2>&1; then
    GRUB_RESCUE="$(command -v grub2-mkrescue)"
else
    echo "ERROR: grub-mkrescue or grub2-mkrescue is required" >&2
    exit 1
fi

if [[ -n "${AERO_QEMU_TEST_WORK_DIR:-}" ]]; then
    WORK_DIR="$(realpath -m "$AERO_QEMU_TEST_WORK_DIR")"
    if [[ -e "$WORK_DIR" || -L "$WORK_DIR" ]]; then
        echo "ERROR: refusing to reuse existing QEMU work directory: $WORK_DIR" >&2
        exit 1
    fi
    mkdir -p "$(dirname "$WORK_DIR")"
    mkdir "$WORK_DIR"
else
    WORK_DIR="$(mktemp -d)"
fi

LOG="$WORK_DIR/serial.log"
ISO_ROOT="$WORK_DIR/iso-root"
BOOT_ISO="$WORK_DIR/aero-bios-test.iso"

mkdir -p "$ISO_ROOT/boot/grub" "$ISO_ROOT/AeroOS"
cp "$KERNEL" "$ISO_ROOT/AeroOS/vmlinuz-Aero"
cp "$INITRAMFS" "$ISO_ROOT/AeroOS/initramfs-aero.img"
cp "$PROJECT_DIR/aero-usb-grub.cfg" "$ISO_ROOT/boot/grub/grub.cfg"

"$GRUB_RESCUE" -o "$BOOT_ISO" "$ISO_ROOT"

: > "$LOG"
set +e
timeout --signal=TERM --kill-after=5s 90s qemu-system-x86_64 \
    -machine q35 \
    -cpu max \
    -m 512 \
    -smp 2 \
    -display none \
    -monitor none \
    -serial file:"$LOG" \
    -no-reboot \
    -net none \
    -cdrom "$BOOT_ISO"
status=$?
set -e

if [[ $status -ne 0 && $status -ne 124 ]]; then
    echo "ERROR: QEMU exited unexpectedly with status $status" >&2
    sed -n '1,240p' "$LOG" >&2 || true
    exit 1
fi

if ! grep -Fq "Linux version $EXPECTED_RELEASE" "$LOG"; then
    echo "ERROR: expected kernel release not found: $EXPECTED_RELEASE" >&2
    sed -n '1,240p' "$LOG" >&2 || true
    exit 1
fi

if ! grep -Fq "Run /init as init process" "$LOG"; then
    echo "ERROR: kernel did not start the initramfs /init process" >&2
    sed -n '1,240p' "$LOG" >&2 || true
    exit 1
fi

cp "$LOG" "$WORK_DIR/boot.log"
echo "AeroOS BIOS boot test passed."
echo "Boot log: $LOG"
