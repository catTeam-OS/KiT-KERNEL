#!/usr/bin/env python3
"""Stage only rootfs content approved for current AeroOS distribution artifacts."""

from __future__ import annotations

import argparse
import os
import shutil
import stat
import sys
from pathlib import Path, PurePosixPath

BLOCKED_FILES = (
    Path("bin/mbedtls-test-musl"),
    Path("etc/pki/ca-trust/extracted/pem/tls-ca-bundle.pem"),
)
MODULE_DIRECTORY = Path("lib/modules")


def validate_source(source: Path) -> None:
    if not source.is_dir():
        raise ValueError(f"rootfs source directory does not exist: {source}")

    for blocked_path in BLOCKED_FILES:
        asset = source / blocked_path
        if asset.exists() or asset.is_symlink():
            raise ValueError(
                "refusing to stage unverified rootfs asset: "
                f"{blocked_path.as_posix()}"
            )

    module_directory = source / MODULE_DIRECTORY
    if module_directory.is_symlink():
        raise ValueError(
            "refusing to stage rootfs kernel modules through a symlink: "
            f"{MODULE_DIRECTORY.as_posix()}"
        )
    if module_directory.exists():
        contents = sorted(
            path.relative_to(source)
            for path in module_directory.rglob("*")
            if path.is_file() or path.is_symlink()
        )
        if contents:
            formatted = ", ".join(path.as_posix() for path in contents)
            raise ValueError(
                "refusing to stage rootfs kernel modules without verified "
                f"build provenance: {formatted}"
            )

    source_real = source.resolve(strict=True)
    for path in source.rglob("*"):
        if not path.is_symlink():
            continue
        target = os.readlink(path)
        if not target or "\0" in target:
            raise ValueError(f"invalid rootfs symlink: {path.relative_to(source)}")
        if PurePosixPath(target).is_absolute() or "\\" in target:
            raise ValueError(
                f"refusing absolute or unsafe rootfs symlink: "
                f"{path.relative_to(source)}"
            )
        resolved_target = (path.parent / target).resolve(strict=False)
        try:
            resolved_target.relative_to(source_real)
        except ValueError:
            raise ValueError(
                f"rootfs symlink escapes source tree: "
                f"{path.relative_to(source)} -> {target}"
            ) from None


def _ignore(source: Path):
    def ignore(directory: str, names: list[str]) -> list[str]:
        relative_directory = Path(directory).resolve().relative_to(source)
        excluded: set[str] = set()

        if relative_directory == Path("lib") and "modules" in names:
            excluded.add("modules")

        for blocked_path in BLOCKED_FILES:
            if blocked_path.parent == relative_directory and blocked_path.name in names:
                raise ValueError(
                    "refusing to stage unverified rootfs asset: "
                    f"{blocked_path.as_posix()}"
                )

        return sorted(excluded)

    return ignore


def stage_rootfs(source: Path, destination: Path) -> None:
    source = source.resolve(strict=True)
    validate_source(source)
    destination = destination.resolve()
    if destination.is_symlink():
        raise ValueError(f"refusing to overwrite existing rootfs destination: {destination}")
    if destination.exists():
        if not destination.is_dir():
            raise ValueError(f"refusing to overwrite existing rootfs destination: {destination}")
        if any(destination.iterdir()):
            raise ValueError(f"refusing to overwrite existing rootfs destination: {destination}")
    if destination == source or source in destination.parents:
        raise ValueError("rootfs destination must be outside the source tree")

    shutil.copytree(
        source,
        destination,
        dirs_exist_ok=True,
        symlinks=True,
        ignore=_ignore(source),
    )
    for path in destination.rglob("*"):
        if path.is_symlink():
            continue
        relative = path.relative_to(destination)
        if path.is_dir():
            mode = {
                Path("root"): 0o700,
                Path("tmp"): 0o1777,
            }.get(relative, 0o755)
        elif relative in {Path("etc/shadow"), Path("etc/gshadow")}:
            mode = 0o600
        else:
            source_mode = stat.S_IMODE((source / relative).stat().st_mode)
            mode = 0o755 if source_mode & 0o111 else 0o644
        path.chmod(mode)
    destination.chmod(0o755)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check-source", type=Path)
    parser.add_argument("source", nargs="?", type=Path)
    parser.add_argument("destination", nargs="?", type=Path)
    args = parser.parse_args()

    try:
        if args.check_source is not None:
            validate_source(args.check_source.resolve(strict=True))
            return 0

        if args.source is None or args.destination is None:
            parser.error("provide <source> <destination> or --check-source <source>")

        stage_rootfs(args.source, args.destination)
    except (OSError, RuntimeError, ValueError) as error:
        print(f"ERROR: {error}", file=sys.stderr)
        return 1

    print(f"Staged rootfs from {args.source}.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
