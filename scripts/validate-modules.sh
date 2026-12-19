#!/usr/bin/env bash
set -euo pipefail

for tool in make python3 tee sha256sum wc find sort git modinfo; do
    if ! command -v "$tool" >/dev/null 2>&1; then
        echo "ERROR: required tool not found: $tool" >&2
        exit 1
    fi
done

KERNEL_DIR="${1:?kernel source directory is required}"
STAGING_DIR="${2:?module staging directory is required}"
ARTIFACT_DIR="${3:?artifact directory is required}"
KERNEL_BUILD_DIR="${AERO_KERNEL_BUILD_DIR:-$KERNEL_DIR}"

SCRIPT_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
if [[ "$KERNEL_BUILD_DIR" == "$KERNEL_DIR" ]]; then
    KERNEL_RELEASE="$(make -s -C "$KERNEL_DIR" kernelrelease)"
else
    KERNEL_RELEASE="$(make -s -C "$KERNEL_DIR" O="$KERNEL_BUILD_DIR" kernelrelease)"
fi
MODULE_DIR="$STAGING_DIR/lib/modules/$KERNEL_RELEASE"
MODULE_ROOT="$STAGING_DIR/lib/modules"

if [[ ! -d "$MODULE_DIR" ]]; then
    echo "ERROR: module directory missing: $MODULE_DIR" >&2
    exit 1
fi

if [[ ! -f "$KERNEL_BUILD_DIR/.config" ]]; then
    echo "ERROR: kernel configuration missing: $KERNEL_BUILD_DIR/.config" >&2
    exit 1
fi

for staged_release_dir in "$MODULE_ROOT"/*; do
    [[ -d "$staged_release_dir" ]] || continue
    if [[ "$(basename "$staged_release_dir")" != "$KERNEL_RELEASE" ]]; then
        echo "ERROR: unexpected staged module release: $staged_release_dir (expected $KERNEL_RELEASE)" >&2
        exit 1
    fi
done

mkdir -p "$ARTIFACT_DIR"

for required in modules.dep modules.alias modules.symbols modules.dep.bin modules.order modules.builtin modules.builtin.modinfo; do
    if [[ ! -f "$MODULE_DIR/$required" ]]; then
        echo "ERROR: missing module dependency metadata: $required" >&2
        exit 1
    fi
done

python3 "$SCRIPT_DIR/validate_module_dependencies.py" \
    "$MODULE_DIR" "$KERNEL_RELEASE" 2>&1 \
    | tee "$ARTIFACT_DIR/aero-build-module-dependency-validation.txt"

MODULE_INVENTORY="$ARTIFACT_DIR/aero-build-module-inventory.txt"
find "$MODULE_DIR" -type f \( -name '*.ko' -o -name '*.ko.gz' -o -name '*.ko.xz' -o -name '*.ko.zst' \) \
    -print0 \
    | sort -z \
    | while IFS= read -r -d '' module; do
        sha="$(sha256sum "$module" | awk '{print $1}')"
        printf '%s %s\n' "$sha" "${module#"$STAGING_DIR"/}"
    done > "$MODULE_INVENTORY"

FIRMWARE_INVENTORY="$ARTIFACT_DIR/aero-build-firmware-required.json"
python3 "$SCRIPT_DIR/generate_firmware_inventory.py" \
    "$MODULE_DIR" "$FIRMWARE_INVENTORY" \
    --firmware-root "$STAGING_DIR/lib/firmware"

MODULE_VALIDATION="$ARTIFACT_DIR/aero-build-module-validation.txt"
printf 'kernel_release=%s\n' "$KERNEL_RELEASE" > "$MODULE_VALIDATION"
printf 'kernel_source_commit=%s\n' \
    "$(git -C "$KERNEL_DIR" rev-parse HEAD)" \
    >> "$MODULE_VALIDATION"
printf 'kernel_config_sha256=%s\n' \
    "$(sha256sum "$KERNEL_BUILD_DIR/.config" | awk '{print $1}')" \
    >> "$MODULE_VALIDATION"
printf 'module_count=%s\n' "$(wc -l < "$MODULE_INVENTORY")" >> "$MODULE_VALIDATION"
FIRMWARE_COUNT="$(python3 -c 'import json,sys; print(len(json.load(open(sys.argv[1], encoding="utf-8"))["firmware"]))' "$FIRMWARE_INVENTORY")"
printf 'firmware_reference_count=%s\n' "$FIRMWARE_COUNT" >> "$MODULE_VALIDATION"
printf 'module_directory=%s\n' "${MODULE_DIR#"$STAGING_DIR"/}" >> "$MODULE_VALIDATION"

printf 'Validated %s modules; inventoried %s unique firmware paths.\n' \
    "$(wc -l < "$MODULE_INVENTORY")" "$FIRMWARE_COUNT"
