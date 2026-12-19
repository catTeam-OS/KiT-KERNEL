#!/usr/bin/env bash
set -euo pipefail

for tool in make cp mktemp python3; do
    if ! command -v "$tool" >/dev/null 2>&1; then
        echo "ERROR: required tool not found: $tool" >&2
        exit 1
    fi
done

PROJECT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
KERNEL_DIR="${1:-$PROJECT_DIR/kernel/source/linux}"
DEFCONFIG="$PROJECT_DIR/kernel/config/aero_defconfig"

if [[ ! -f "$DEFCONFIG" || ! -f "$KERNEL_DIR/Makefile" ]]; then
    echo "ERROR: missing Aero defconfig or Linux source Makefile" >&2
    exit 1
fi

TMP_BUILD_DIR="$(mktemp -d "${TMPDIR:-/tmp}/aero-kconfig.XXXXXX")"
cleanup() {
    status=$?
    trap - EXIT
    rm -rf -- "$TMP_BUILD_DIR"
    exit "$status"
}
trap cleanup EXIT
trap 'exit 129' HUP
trap 'exit 130' INT
trap 'exit 143' TERM

make -C "$KERNEL_DIR" O="$TMP_BUILD_DIR" defconfig >/dev/null
cp "$DEFCONFIG" "$TMP_BUILD_DIR/.config"
make -C "$KERNEL_DIR" O="$TMP_BUILD_DIR" olddefconfig
make -C "$KERNEL_DIR" O="$TMP_BUILD_DIR" savedefconfig

python3 - "$DEFCONFIG" "$TMP_BUILD_DIR/defconfig" <<'PY'
import sys

source_path, generated_path = sys.argv[1:]


def read_defconfig(path):
    values = {}
    for raw in open(path, encoding="utf-8"):
        line = raw.strip()
        if line.startswith("CONFIG_") and "=" in line:
            name, value = line.split("=", 1)
            values[name] = value
        elif line.startswith("# CONFIG_") and line.endswith(" is not set"):
            name = line[len("# "):-len(" is not set")]
            values[name] = "n"
    return values


source = read_defconfig(source_path)
generated = read_defconfig(generated_path)
errors = []

for name, expected in (
    ("CONFIG_LOCALVERSION", '"-Aero"'),
    ("CONFIG_DEFAULT_HOSTNAME", '"aero"'),
):
    if source.get(name) != expected:
        errors.append(f"{name}: source does not define AeroOS identity {expected}")
    if generated.get(name) != expected:
        errors.append(f"{name}: resolved identity mismatch: {generated.get(name) or 'unset'}")

for name, expected in source.items():
    actual = generated.get(name)
    if expected in ("y", "m") and actual != expected:
        errors.append(f"{name}: expected {expected}, generated {actual or 'unset'}")
    elif expected == "n" and actual in ("y", "m"):
        errors.append(f"{name}: explicitly disabled in source but generated {actual}")

if errors:
    print("Aero Kernel defconfig round-trip validation failed:", file=sys.stderr)
    for error in errors:
        print(f"  {error}", file=sys.stderr)
    raise SystemExit(1)

print(f"Aero Kernel defconfig round-trip validation passed ({len(source)} explicit options checked).")
PY
