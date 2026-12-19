import io
import tarfile
import tempfile
import unittest
from pathlib import Path

from scripts.artifact_packaging import (
    normalize_archive_path,
    parse_checksum_manifest,
    validate_tar_members,
    verify_checksum_manifest,
    write_checksum_manifest,
    write_deterministic_archive,
)


class ArtifactPackagingTests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.root = Path(self.temp_dir.name) / "artifact"
        (self.root / "boot").mkdir(parents=True)
        (self.root / "boot/kernel").write_bytes(b"kernel fixture")

    def tearDown(self):
        self.temp_dir.cleanup()

    def test_deterministic_archive_and_complete_manifest(self):
        write_checksum_manifest(self.root)
        manifest = verify_checksum_manifest(self.root)
        self.assertEqual(set(manifest), {"boot/kernel"})

        first = Path(self.temp_dir.name) / "first.tar.gz"
        second = Path(self.temp_dir.name) / "second.tar.gz"
        write_deterministic_archive(self.root, first)
        write_deterministic_archive(self.root, second)
        self.assertEqual(first.read_bytes(), second.read_bytes())

    def test_aero_artifact_layout_is_archived_and_manifested(self):
        release = "6.18.65-Aero+"
        files = {
            f"boot/aero-vmlinuz-{release}": b"kernel",
            "boot/initramfs-aero.img": b"initramfs",
            "modules/6.18.65-Aero+/modules.dep": b"",
            "aero-build-info.txt": (
                "artifact_prefix=aero\n"
                f"kernel_image_member=boot/aero-vmlinuz-{release}\n"
                "initramfs_member=boot/initramfs-aero.img\n"
                f"module_directory=modules/{release}\n"
            ).encode(),
        }
        for relative, content in files.items():
            path = self.root / relative
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(content)

        write_checksum_manifest(self.root)
        manifest = verify_checksum_manifest(self.root)
        self.assertEqual(set(manifest), set(files) | {"boot/kernel"})

        archive_path = Path(self.temp_dir.name) / "aero-kernel-x86_64.tar.gz"
        write_deterministic_archive(self.root, archive_path)
        with tarfile.open(archive_path, "r:gz") as archive:
            members = {member.name.removeprefix("./") for member in archive.getmembers()}
        self.assertTrue(set(files).issubset(members))

    def test_manifest_detects_missing_or_changed_file(self):
        write_checksum_manifest(self.root)
        (self.root / "boot/kernel").write_bytes(b"changed")
        with self.assertRaisesRegex(ValueError, "SHA-256 mismatch"):
            verify_checksum_manifest(self.root)

    def test_packaging_rejects_symlink(self):
        (self.root / "modules").mkdir()
        (self.root / "modules/build").symlink_to("/runner/kernel")
        with self.assertRaisesRegex(ValueError, "symlink"):
            write_checksum_manifest(self.root)

    def test_archive_refuses_to_overwrite_existing_destination(self):
        write_checksum_manifest(self.root)
        destination = Path(self.temp_dir.name) / "existing.tar.gz"
        destination.write_bytes(b"existing archive")

        with self.assertRaisesRegex(FileExistsError, "refusing to overwrite"):
            write_deterministic_archive(self.root, destination)

        self.assertEqual(destination.read_bytes(), b"existing archive")

    def test_archive_destination_cannot_be_inside_artifact_root(self):
        write_checksum_manifest(self.root)
        destination = self.root / "aero-kernel.tar.gz"

        with self.assertRaisesRegex(ValueError, "outside the artifact root"):
            write_deterministic_archive(self.root, destination)

        self.assertFalse(destination.exists())

    def test_checksum_manifest_cannot_be_overwritten(self):
        write_checksum_manifest(self.root)
        sentinel = (self.root / "SHA256SUMS").read_bytes()

        with self.assertRaisesRegex(FileExistsError, "refusing to overwrite existing checksum manifest"):
            write_checksum_manifest(self.root)

        self.assertEqual((self.root / "SHA256SUMS").read_bytes(), sentinel)

    def test_archive_symlink_destination_is_rejected(self):
        write_checksum_manifest(self.root)
        destination = Path(self.temp_dir.name) / "aero-kernel.tar.gz"
        destination.symlink_to("/tmp/external-artifact.tar.gz")

        with self.assertRaisesRegex(FileExistsError, "archive symlink"):
            write_deterministic_archive(self.root, destination)

        self.assertTrue(destination.is_symlink())

    def test_checksum_manifest_rejects_malformed_duplicate_and_self_entries(self):
        for manifest in (
            b"not-a-checksum  boot/kernel\n",
            b"0" * 64 + b"  boot/kernel\n" + b"0" * 64 + b"  boot/kernel\n",
            b"0" * 64 + b"  SHA256SUMS\n",
            b"0" * 64 + b"  ../outside\n",
            b"0" * 64 + b"  boot//kernel\n",
            b"0" * 64 + b"  boot/./kernel\n",
            b"0" * 64 + b"  boot/kernel\nline\n",
        ):
            with self.subTest(manifest=manifest):
                with self.assertRaises(ValueError):
                    parse_checksum_manifest(manifest)

    def test_path_normalization_rejects_absolute_and_traversal(self):
        for value in ("/etc/passwd", "../outside", "modules/../../outside", "a\\b"):
            with self.subTest(value=value), self.assertRaises(ValueError):
                normalize_archive_path(value)

    def test_tar_validator_rejects_unsafe_member_and_symlink(self):
        for name, kind in (
            ("../outside", "file"),
            ("/tmp/outside", "file"),
            ("modules/link", "symlink"),
        ):
            archive_path = Path(self.temp_dir.name) / f"{kind}-{abs(hash(name))}.tar"
            with tarfile.open(archive_path, "w") as archive:
                info = tarfile.TarInfo(name)
                if kind == "symlink":
                    info.type = tarfile.SYMTYPE
                    info.linkname = "/tmp/outside"
                    archive.addfile(info)
                else:
                    info.size = 1
                    archive.addfile(info, io.BytesIO(b"x"))
            with tarfile.open(archive_path) as archive:
                with self.subTest(name=name), self.assertRaises(ValueError):
                    validate_tar_members(archive)

    def test_tar_validator_rejects_module_build_symlink(self):
        archive_path = Path(self.temp_dir.name) / "module-build-link.tar"
        with tarfile.open(archive_path, "w") as archive:
            info = tarfile.TarInfo("modules/6.18.65-Aero+/build")
            info.type = tarfile.SYMTYPE
            info.linkname = "/tmp/kernel/source/linux"
            archive.addfile(info)
        with tarfile.open(archive_path) as archive:
            with self.assertRaises(ValueError):
                validate_tar_members(archive)


if __name__ == "__main__":
    unittest.main()
