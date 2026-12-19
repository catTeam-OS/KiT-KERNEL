import os
import subprocess
import tempfile
import unittest
from pathlib import Path

from scripts.stage_rootfs import stage_rootfs


class RootfsStagingTests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.base = Path(self.temp_dir.name)
        self.source = self.base / "rootfs"
        self.source.mkdir()
        (self.source / "etc").mkdir()
        (self.source / "etc" / "hostname").write_text("aero\n", encoding="utf-8")

    def tearDown(self):
        self.temp_dir.cleanup()

    def test_build_rootfs_uses_aero_busybox_and_preserves_default(self):
        builder_path = Path(__file__).resolve().parents[1] / "build-rootfs.sh"
        builder = builder_path.read_text(
            encoding="utf-8"
        )
        assignment = next(
            line for line in builder.splitlines() if line.startswith("BUSYBOX_BIN=")
        )
        fake_bin = self.base / "bin"
        fake_bin.mkdir()
        default_busybox = fake_bin / "busybox"
        default_busybox.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
        default_busybox.chmod(0o755)
        aero_busybox = self.base / "aero-busybox"
        environment = dict(os.environ)
        environment["PATH"] = f"{fake_bin}:{environment['PATH']}"

        def resolve(variables):
            test_environment = environment.copy()
            test_environment.pop("AERO_BUSYBOX", None)
            test_environment.update(variables)
            result = subprocess.run(
                ["bash", "-c", f'{assignment}\nprintf "%s" "$BUSYBOX_BIN"'],
                capture_output=True,
                text=True,
                env=test_environment,
                check=True,
            )
            return result.stdout

        self.assertEqual(resolve({"AERO_BUSYBOX": str(aero_busybox)}), str(aero_busybox))
        self.assertEqual(resolve({}), str(default_busybox))

    def test_build_rootfs_rejects_busybox_applet_list_failure(self):
        project_root = Path(__file__).resolve().parents[1]
        build_parent = project_root / "build"
        created_build_parent = not build_parent.exists()
        build_parent.mkdir(exist_ok=True)
        try:
            with tempfile.TemporaryDirectory(
                prefix="aero-busybox-list-", dir=build_parent
            ) as build_dir:
                fake_bin = Path(build_dir) / "bin"
                fake_bin.mkdir()
                fake_busybox = fake_bin / "busybox"
                fake_busybox.write_text(
                    "#!/bin/sh\nexit 9\n",
                    encoding="utf-8",
                )
                fake_busybox.chmod(0o755)
                environment = dict(os.environ)
                environment["AERO_BUILD_DIR"] = build_dir
                environment["AERO_BUSYBOX"] = str(fake_busybox)
                environment["PATH"] = f"{fake_bin}:{environment['PATH']}"

                result = subprocess.run(
                    ["bash", str(project_root / "build-rootfs.sh")],
                    capture_output=True,
                    text=True,
                    env=environment,
                    check=False,
                )

                self.assertNotEqual(result.returncode, 0)
                self.assertIn("could not enumerate BusyBox applets", result.stderr)
                self.assertFalse((Path(build_dir) / "rootfs").exists())
                self.assertFalse((Path(build_dir) / "initramfs-aero.img").exists())
        finally:
            if created_build_parent and not any(build_parent.iterdir()):
                build_parent.rmdir()

    def test_build_rootfs_preserves_existing_staging_directory(self):
        project_root = Path(__file__).resolve().parents[1]
        build_parent = project_root / "build"
        created_build_parent = not build_parent.exists()
        build_parent.mkdir(exist_ok=True)
        try:
            for existing_output in ("rootfs", "initramfs-aero.img"):
                with self.subTest(existing_output=existing_output), tempfile.TemporaryDirectory(
                    prefix="aero-rootfs-preserve-", dir=build_parent
                ) as build_dir:
                    output = Path(build_dir) / existing_output
                    if existing_output == "rootfs":
                        output.mkdir()
                        sentinel = output / "preserve.txt"
                    else:
                        sentinel = output
                    sentinel.write_text("existing output\n", encoding="utf-8")
                    environment = dict(os.environ)
                    environment["AERO_BUILD_DIR"] = build_dir

                    result = subprocess.run(
                        ["bash", str(project_root / "build-rootfs.sh")],
                        capture_output=True,
                        text=True,
                        env=environment,
                        check=False,
                    )

                    self.assertEqual(result.returncode, 1)
                    self.assertIn("refusing to replace existing build output", result.stderr)
                    self.assertEqual(
                        sentinel.read_text(encoding="utf-8"), "existing output\n"
                    )
        finally:
            if created_build_parent:
                build_parent.rmdir()

    def test_refuses_unverified_mbedtls_binary(self):
        binary = self.source / "bin" / "mbedtls-test-musl"
        binary.parent.mkdir()
        binary.write_bytes(b"unverified binary fixture")

        destination = self.base / "staged"
        with self.assertRaisesRegex(ValueError, "bin/mbedtls-test-musl"):
            stage_rootfs(self.source, destination)

        self.assertFalse(destination.exists())

    def test_refuses_unverified_ca_bundle(self):
        certificate = (
            self.source
            / "etc"
            / "pki"
            / "ca-trust"
            / "extracted"
            / "pem"
            / "tls-ca-bundle.pem"
        )
        certificate.parent.mkdir(parents=True)
        certificate.write_text("unverified certificate fixture", encoding="utf-8")
        destination = self.base / "staged"

        with self.assertRaisesRegex(
            ValueError, "etc/pki/ca-trust/extracted/pem/tls-ca-bundle.pem"
        ):
            stage_rootfs(self.source, destination)

        self.assertFalse(destination.exists())

    def test_refuses_any_rootfs_module_content_without_provenance(self):
        module = self.source / "lib" / "modules" / "stale-release" / "stale.ko"
        module.parent.mkdir(parents=True)
        module.write_bytes(b"local module fixture")
        destination = self.base / "staged"

        with self.assertRaisesRegex(ValueError, "without verified build provenance"):
            stage_rootfs(self.source, destination)

        self.assertFalse(destination.exists())

    def test_refuses_rootfs_module_directory_symlink(self):
        module_directory = self.source / "lib" / "modules"
        module_directory.parent.mkdir(parents=True)
        module_directory.symlink_to(
            self.base / "external-modules", target_is_directory=True
        )

        with self.assertRaisesRegex(ValueError, "through a symlink"):
            stage_rootfs(self.source, self.base / "staged")

    def test_preserves_nonblocked_symlinks(self):
        (self.source / "bin").mkdir()
        (self.source / "bin" / "sh").symlink_to("busybox")
        destination = self.base / "staged"

        stage_rootfs(self.source, destination)

        self.assertTrue((destination / "bin" / "sh").is_symlink())
        self.assertEqual((destination / "bin" / "sh").readlink(), Path("busybox"))

    def test_refuses_existing_destination_directory(self):
        destination = self.base / "staged"
        destination.mkdir()
        sentinel = destination / "preserve.txt"
        sentinel.write_text("existing staging data\n", encoding="utf-8")

        with self.assertRaisesRegex(ValueError, "refusing to overwrite existing rootfs destination"):
            stage_rootfs(self.source, destination)

        self.assertEqual(sentinel.read_text(encoding="utf-8"), "existing staging data\n")

    def test_refuses_absolute_or_escaping_source_symlinks(self):
        bin_dir = self.source / "bin"
        bin_dir.mkdir()
        absolute_link = bin_dir / "absolute"
        absolute_link.symlink_to("/bin/sh")
        destination = self.base / "staged"

        with self.assertRaisesRegex(ValueError, "absolute or unsafe"):
            stage_rootfs(self.source, destination)
        self.assertFalse(destination.exists())

        absolute_link.unlink()
        escaping_link = bin_dir / "escaping"
        escaping_link.symlink_to("../../outside")

        with self.assertRaisesRegex(ValueError, "escapes source tree"):
            stage_rootfs(self.source, destination)
        self.assertFalse(destination.exists())

    def test_stages_executable_modprobe_wrapper(self):
        wrapper = self.source / "sbin" / "modprobe"
        wrapper.parent.mkdir()
        wrapper.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
        wrapper.chmod(0o755)
        destination = self.base / "staged"

        stage_rootfs(self.source, destination)

        staged_wrapper = destination / "sbin" / "modprobe"
        self.assertEqual(staged_wrapper.read_text(), "#!/bin/sh\nexit 0\n")
        self.assertEqual(staged_wrapper.stat().st_mode & 0o777, 0o755)

    def test_failed_initramfs_build_removes_only_partial_outputs(self):
        project_root = Path(__file__).resolve().parents[1]
        build_parent = project_root / "build"
        created_build_parent = not build_parent.exists()
        build_parent.mkdir(exist_ok=True)
        try:
            with tempfile.TemporaryDirectory(
                prefix="aero-rootfs-failure-", dir=build_parent
            ) as build_dir:
                build_path = Path(build_dir)
                fake_bin = build_path / "fake-bin"
                fake_bin.mkdir()
                fake_busybox = fake_bin / "busybox"
                fake_busybox.write_text(
                    "#!/bin/sh\n"
                    "if [ \"$1\" = \"--list\" ]; then\n"
                    "  printf 'busybox\\ninit\\n'\n"
                    "  exit 0\n"
                    "fi\n"
                    "exit 0\n",
                    encoding="utf-8",
                )
                fake_busybox.chmod(0o755)
                fake_cpio = fake_bin / "cpio"
                fake_cpio.write_text("#!/bin/sh\nexit 9\n", encoding="utf-8")
                fake_cpio.chmod(0o755)

                environment = dict(os.environ)
                environment["AERO_BUILD_DIR"] = build_dir
                environment["AERO_BUSYBOX"] = str(fake_busybox)
                environment["PATH"] = f"{fake_bin}:{environment['PATH']}"
                result = subprocess.run(
                    ["bash", str(project_root / "build-rootfs.sh")],
                    capture_output=True,
                    text=True,
                    env=environment,
                    check=False,
                )

                self.assertNotEqual(result.returncode, 0)
                self.assertFalse((build_path / "rootfs").exists())
                self.assertFalse((build_path / "initramfs-aero.img").exists())
        finally:
            if created_build_parent and not any(build_parent.iterdir()):
                build_parent.rmdir()

    def test_rootfs_builder_rejects_destination_collision_during_publish(self):
        project_root = Path(__file__).resolve().parents[1]
        build_parent = project_root / "build"
        created_build_parent = not build_parent.exists()
        build_parent.mkdir(exist_ok=True)
        try:
            with tempfile.TemporaryDirectory(
                prefix="aero-rootfs-collision-", dir=build_parent
            ) as build_dir:
                build_path = Path(build_dir)
                fake_bin = build_path / "fake-bin"
                fake_bin.mkdir()
                fake_busybox = fake_bin / "busybox"
                fake_busybox.write_text(
                    "#!/bin/sh\n"
                    "if [ \"$1\" = \"--list\" ]; then printf 'busybox\\ninit\\n'; fi\n",
                    encoding="utf-8",
                )
                fake_busybox.chmod(0o755)
                fake_cpio = fake_bin / "cpio"
                fake_cpio.write_text("#!/bin/sh\ncat >/dev/null\n", encoding="utf-8")
                fake_cpio.chmod(0o755)
                fake_mv = fake_bin / "mv"
                fake_mv.write_text(
                    "#!/bin/sh\n"
                    "destination=\"$4\"\n"
                    "mkdir -p \"$destination\"\n"
                    "printf 'unexpected collision\\n' > \"$destination/collision.txt\"\n"
                    "exit 1\n",
                    encoding="utf-8",
                )
                fake_mv.chmod(0o755)

                environment = dict(os.environ)
                environment["AERO_BUILD_DIR"] = build_dir
                environment["AERO_BUSYBOX"] = str(fake_busybox)
                environment["PATH"] = f"{fake_bin}:{environment['PATH']}"
                result = subprocess.run(
                    ["bash", str(project_root / "build-rootfs.sh")],
                    capture_output=True,
                    text=True,
                    env=environment,
                    check=False,
                )

                self.assertNotEqual(result.returncode, 0)
                collision = build_path / "rootfs"
                self.assertTrue(collision.is_dir())
                self.assertEqual(
                    (collision / "collision.txt").read_text(encoding="utf-8"),
                    "unexpected collision\n",
                )
        finally:
            if created_build_parent and not any(build_parent.iterdir()):
                build_parent.rmdir()

    def test_rootfs_builder_rolls_back_when_initramfs_publication_fails(self):
        project_root = Path(__file__).resolve().parents[1]
        build_parent = project_root / "build"
        created_build_parent = not build_parent.exists()
        build_parent.mkdir(exist_ok=True)
        try:
            with tempfile.TemporaryDirectory(
                prefix="aero-rootfs-publication-", dir=build_parent
            ) as build_dir:
                build_path = Path(build_dir)
                fake_bin = build_path / "fake-bin"
                fake_bin.mkdir()
                fake_busybox = fake_bin / "busybox"
                fake_busybox.write_text(
                    "#!/bin/sh\n"
                    "if [ \"$1\" = \"--list\" ]; then printf 'busybox\\ninit\\n'; fi\n",
                    encoding="utf-8",
                )
                fake_busybox.chmod(0o755)
                fake_cpio = fake_bin / "cpio"
                fake_cpio.write_text("#!/bin/sh\ncat >/dev/null\n", encoding="utf-8")
                fake_cpio.chmod(0o755)
                fake_mv = fake_bin / "mv"
                fake_mv.write_text(
                    """#!/bin/sh
destination="$4"
source="$3"
case "$destination" in
    */initramfs-aero.img)
        exit 9
        ;;
esac
cp -a "$source" "$destination"
rm -rf -- "$source"
exit 0
""",
                    encoding="utf-8",
                )
                fake_mv.chmod(0o755)

                environment = dict(os.environ)
                environment["AERO_BUILD_DIR"] = build_dir
                environment["AERO_BUSYBOX"] = str(fake_busybox)
                environment["PATH"] = f"{fake_bin}:{environment['PATH']}"
                result = subprocess.run(
                    ["bash", str(project_root / "build-rootfs.sh")],
                    capture_output=True,
                    text=True,
                    env=environment,
                    check=False,
                )

                self.assertNotEqual(result.returncode, 0)
                self.assertIn("rolled back", result.stderr)
                self.assertFalse((build_path / "rootfs").exists())
                self.assertFalse((build_path / "initramfs-aero.img").exists())
        finally:
            if created_build_parent and not any(build_parent.iterdir()):
                build_parent.rmdir()

    def test_rootfs_builder_normal_success_publishes_both_outputs(self):
        project_root = Path(__file__).resolve().parents[1]
        build_parent = project_root / "build"
        created_build_parent = not build_parent.exists()
        build_parent.mkdir(exist_ok=True)
        try:
            with tempfile.TemporaryDirectory(
                prefix="aero-rootfs-success-", dir=build_parent
            ) as build_dir:
                build_path = Path(build_dir)
                fake_bin = build_path / "fake-bin"
                fake_bin.mkdir()
                fake_busybox = fake_bin / "busybox"
                fake_busybox.write_text(
                    "#!/bin/sh\n"
                    "if [ \"$1\" = \"--list\" ]; then\n"
                    "  printf 'called\\n' >> \"$AERO_TEST_APPLET_LIST_COUNT\"\n"
                    "  printf 'busybox\\ninit\\n'\n"
                    "fi\n",
                    encoding="utf-8",
                )
                fake_busybox.chmod(0o755)
                fake_cpio = fake_bin / "cpio"
                fake_cpio.write_text("#!/bin/sh\ncat >/dev/null\n", encoding="utf-8")
                fake_cpio.chmod(0o755)
                fake_mv = fake_bin / "mv"
                fake_mv.write_text(
                    """#!/bin/sh
source="$3"
destination="$4"
cp -a "$source" "$destination"
rm -rf -- "$source"
exit 0
""",
                    encoding="utf-8",
                )
                fake_mv.chmod(0o755)

                environment = dict(os.environ)
                environment["AERO_BUILD_DIR"] = build_dir
                environment["AERO_BUSYBOX"] = str(fake_busybox)
                applet_list_count = build_path / "applet-list-count"
                environment["AERO_TEST_APPLET_LIST_COUNT"] = str(applet_list_count)
                environment["PATH"] = f"{fake_bin}:{environment['PATH']}"
                result = subprocess.run(
                    ["bash", str(project_root / "build-rootfs.sh")],
                    capture_output=True,
                    text=True,
                    env=environment,
                    check=False,
                )

                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertTrue((build_path / "rootfs").is_dir())
                self.assertTrue((build_path / "initramfs-aero.img").is_file())
                self.assertNotIn("rolled back", result.stderr)
                self.assertEqual(applet_list_count.read_text(encoding="utf-8"), "called\n")
        finally:
            if created_build_parent and not any(build_parent.iterdir()):
                build_parent.rmdir()

    def test_rootfs_builder_signal_after_rootfs_publication_rolls_back(self):
        project_root = Path(__file__).resolve().parents[1]
        build_parent = project_root / "build"
        created_build_parent = not build_parent.exists()
        build_parent.mkdir(exist_ok=True)
        try:
            with tempfile.TemporaryDirectory(
                prefix="aero-rootfs-signal-", dir=build_parent
            ) as build_dir:
                build_path = Path(build_dir)
                fake_bin = build_path / "fake-bin"
                fake_bin.mkdir()
                fake_busybox = fake_bin / "busybox"
                fake_busybox.write_text(
                    "#!/bin/sh\n"
                    "if [ \"$1\" = \"--list\" ]; then printf 'busybox\\ninit\\n'; fi\n",
                    encoding="utf-8",
                )
                fake_busybox.chmod(0o755)
                fake_cpio = fake_bin / "cpio"
                fake_cpio.write_text("#!/bin/sh\ncat >/dev/null\n", encoding="utf-8")
                fake_cpio.chmod(0o755)
                fake_mv = fake_bin / "mv"
                fake_mv.write_text(
                    """#!/bin/sh
source="$3"
destination="$4"
case "$destination" in
    */initramfs-aero.img)
        parent="$PPID"
        (sleep 0.1; kill -TERM "$parent") &
        sleep 5
        exit 0
        ;;
esac
cp -a "$source" "$destination"
rm -rf -- "$source"
case "$destination" in
    */rootfs) : > "$AERO_TEST_MARKER" ;;
esac
exit 0
""",
                    encoding="utf-8",
                )
                fake_mv.chmod(0o755)

                environment = dict(os.environ)
                environment["AERO_BUILD_DIR"] = build_dir
                environment["AERO_BUSYBOX"] = str(fake_busybox)
                environment["PATH"] = f"{fake_bin}:{environment['PATH']}"
                marker = build_path / "rootfs-published.marker"
                environment["AERO_TEST_MARKER"] = str(marker)
                result = subprocess.run(
                    ["bash", str(project_root / "build-rootfs.sh")],
                    capture_output=True,
                    text=True,
                    env=environment,
                    timeout=10,
                    check=False,
                )
                self.assertTrue(marker.exists(), "fake mv did not publish rootfs")
                self.assertNotEqual(result.returncode, 0)
                self.assertFalse((build_path / "rootfs").exists())
                self.assertFalse((build_path / "initramfs-aero.img").exists())
        finally:
            if created_build_parent and not any(build_parent.iterdir()):
                build_parent.rmdir()

    def test_rootfs_builder_rollback_failure_is_explicit(self):
        project_root = Path(__file__).resolve().parents[1]
        build_parent = project_root / "build"
        created_build_parent = not build_parent.exists()
        build_parent.mkdir(exist_ok=True)
        try:
            with tempfile.TemporaryDirectory(
                prefix="aero-rootfs-rollback-failure-", dir=build_parent
            ) as build_dir:
                build_path = Path(build_dir)
                fake_bin = build_path / "fake-bin"
                fake_bin.mkdir()
                fake_busybox = fake_bin / "busybox"
                fake_busybox.write_text(
                    "#!/bin/sh\n"
                    "if [ \"$1\" = \"--list\" ]; then printf 'busybox\\ninit\\n'; fi\n",
                    encoding="utf-8",
                )
                fake_busybox.chmod(0o755)
                fake_cpio = fake_bin / "cpio"
                fake_cpio.write_text("#!/bin/sh\ncat >/dev/null\n", encoding="utf-8")
                fake_cpio.chmod(0o755)
                fake_mv = fake_bin / "mv"
                fake_mv.write_text(
                    """#!/bin/sh
source="$3"
destination="$4"
case "$destination" in
    */initramfs-aero.img) exit 9 ;;
    */.rootfs-aero.*) exit 9 ;;
esac
cp -a "$source" "$destination"
rm -rf -- "$source"
exit 0
""",
                    encoding="utf-8",
                )
                fake_mv.chmod(0o755)

                environment = dict(os.environ)
                environment["AERO_BUILD_DIR"] = build_dir
                environment["AERO_BUSYBOX"] = str(fake_busybox)
                environment["PATH"] = f"{fake_bin}:{environment['PATH']}"
                result = subprocess.run(
                    ["bash", str(project_root / "build-rootfs.sh")],
                    capture_output=True,
                    text=True,
                    env=environment,
                    check=False,
                )

                self.assertNotEqual(result.returncode, 0)
                self.assertIn("rootfs remains partially published", result.stderr)
                self.assertTrue((build_path / "rootfs").is_dir())
                self.assertFalse((build_path / "initramfs-aero.img").exists())
        finally:
            if created_build_parent and not any(build_parent.iterdir()):
                build_parent.rmdir()

    def test_rootfs_builder_uses_ownership_aware_staging_and_atomic_moves(self):
        builder = (
            Path(__file__).resolve().parents[1] / "build-rootfs.sh"
        ).read_text(encoding="utf-8")
        self.assertIn('mktemp -d "$BUILD_DIR/.rootfs-aero.XXXXXX"', builder)
        self.assertIn('mktemp "$BUILD_DIR/.initramfs-aero.XXXXXX"', builder)
        self.assertIn('mv "${MV_ARGS[@]}" "$STAGING_DIR" "$ROOTFS_DIR"', builder)
        self.assertIn('mv "${MV_ARGS[@]}" "$INITRAMFS_TMP" "$INITRAMFS_IMAGE"', builder)
        self.assertIn('mv -T -- "$ROOTFS_DIR" "$STAGING_SOURCE"', builder)
        self.assertIn('rm -rf -- "$STAGING_DIR"', builder)
        self.assertNotIn('rm -rf -- "$ROOTFS_DIR"', builder)

    def test_normalizes_rootfs_permissions_and_protects_shadow_files(self):
        executable = self.source / "init"
        executable.write_text("#!/bin/sh\n", encoding="utf-8")
        executable.chmod(0o770)
        private_file = self.source / "etc" / "shadow"
        private_file.write_text("root:locked\n", encoding="utf-8")
        private_file.chmod(0o660)
        public_file = self.source / "etc" / "hostname"
        public_file.chmod(0o660)
        temp_directory = self.source / "tmp"
        temp_directory.mkdir()
        temp_directory.chmod(0o770)
        root_directory = self.source / "root"
        root_directory.mkdir()
        root_directory.chmod(0o770)
        destination = self.base / "staged"

        stage_rootfs(self.source, destination)

        self.assertEqual((destination / "init").stat().st_mode & 0o777, 0o755)
        self.assertEqual(
            (destination / "etc" / "hostname").stat().st_mode & 0o777,
            0o644,
        )
        self.assertEqual(
            (destination / "etc" / "shadow").stat().st_mode & 0o777,
            0o600,
        )
        self.assertEqual((destination / "tmp").stat().st_mode & 0o7777, 0o1777)
        self.assertEqual((destination / "root").stat().st_mode & 0o777, 0o700)


if __name__ == "__main__":
    unittest.main()
