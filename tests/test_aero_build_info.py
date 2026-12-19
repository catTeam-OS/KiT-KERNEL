import hashlib
import os
from pathlib import Path
import subprocess
import tempfile
import unittest


ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts/record-aero-build-info.sh"


class AeroBuildInfoTests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.base = Path(self.temp_dir.name)
        self.kernel = self.base / "linux"
        self.kernel.mkdir()
        (self.kernel / ".config").write_text("CONFIG_LOCALVERSION=-Aero\n")
        subprocess.run(["git", "-C", str(self.kernel), "init", "-q"], check=True)
        subprocess.run(
            ["git", "-C", str(self.kernel), "config", "user.name", "Build Info Test"],
            check=True,
        )
        subprocess.run(
            [
                "git",
                "-C",
                str(self.kernel),
                "config",
                "user.email",
                "build-info@example.invalid",
            ],
            check=True,
        )
        subprocess.run(
            ["git", "-C", str(self.kernel), "add", ".config"], check=True
        )
        subprocess.run(
            ["git", "-C", str(self.kernel), "commit", "-q", "-m", "fixture"],
            check=True,
        )
        self.fake_bin = self.base / "bin"
        self.fake_bin.mkdir()
        for tool in ("make", "gcc", "g++", "clang", "ld", "cpio"):
            path = self.fake_bin / tool
            path.write_text(
                """#!/bin/sh
case " $* " in
    *" kernelrelease "*) echo "${AERO_TEST_KERNEL_RELEASE:-6.18.65-Aero+}" ;;
    *" --version "*) echo "$0 test version" ;;
    *) exit 2 ;;
esac
""",
                encoding="utf-8",
            )
            path.chmod(0o755)
        self.output = self.base / "artifacts"

    def tearDown(self):
        self.temp_dir.cleanup()

    def test_build_metadata_records_aero_artifact_paths(self):
        environment = dict(os.environ)
        environment["PATH"] = f"{self.fake_bin}:{environment['PATH']}"
        for key in (
            "SOURCE_DATE_EPOCH",
            "KBUILD_BUILD_TIMESTAMP",
            "KBUILD_BUILD_USER",
            "KBUILD_BUILD_HOST",
        ):
            environment.pop(key, None)

        result = subprocess.run(
            ["bash", str(SCRIPT), str(self.kernel), str(self.output)],
            capture_output=True,
            text=True,
            env=environment,
            check=False,
        )

        self.assertEqual(result.returncode, 0, result.stderr)
        build_info = (self.output / "aero-build-info.txt").read_text(encoding="utf-8")
        for metadata_name in (
            "aero-build-info.txt",
            "aero-build-toolchain.txt",
            "aero-build-config-hashes.txt",
        ):
            self.assertTrue((self.output / metadata_name).is_file(), metadata_name)
        status = subprocess.run(
            ["git", "-C", str(ROOT), "status", "--porcelain", "--untracked-files=all"],
            capture_output=True,
            text=True,
            check=True,
        )
        self.assertIn(
            f"aero_worktree_dirty={'true' if status.stdout else 'false'}\n",
            build_info,
        )
        self.assertIn("artifact_prefix=aero\n", build_info)
        self.assertIn("artifact_archive=aero-kernel-x86_64.tar.gz\n", build_info)
        self.assertIn(
            "kernel_image_member=boot/aero-vmlinuz-6.18.65-Aero+\n",
            build_info,
        )
        self.assertIn("initramfs_member=boot/initramfs-aero.img\n", build_info)
        self.assertIn(
            "module_directory=modules/6.18.65-Aero+\n",
            build_info,
        )
        self.assertNotIn("kit_commit=", build_info)
        self.assertIn(
            "aero-build-info.txt", (self.output / "SHA256SUMS").read_text()
        )

    def test_build_metadata_uses_out_of_tree_kernel_configuration(self):
        build_dir = self.base / "kernel-build"
        build_dir.mkdir()
        (build_dir / ".config").write_text(
            "CONFIG_LOCALVERSION=\"-Aero\"\nCONFIG_TEST_OUT_OF_TREE=y\n",
            encoding="utf-8",
        )
        environment = dict(os.environ)
        environment["PATH"] = f"{self.fake_bin}:{environment['PATH']}"
        environment["AERO_KERNEL_BUILD_DIR"] = str(build_dir)
        for key in (
            "SOURCE_DATE_EPOCH",
            "KBUILD_BUILD_TIMESTAMP",
            "KBUILD_BUILD_USER",
            "KBUILD_BUILD_HOST",
        ):
            environment.pop(key, None)

        result = subprocess.run(
            ["bash", str(SCRIPT), str(self.kernel), str(self.output)],
            capture_output=True,
            text=True,
            env=environment,
            check=False,
        )

        self.assertEqual(result.returncode, 0, result.stderr)
        config_hashes = (self.output / "aero-build-config-hashes.txt").read_text(
            encoding="utf-8"
        )
        expected_hash = hashlib.sha256((build_dir / ".config").read_bytes()).hexdigest()
        self.assertIn(f"{expected_hash}  .config", config_hashes)

    def test_existing_build_metadata_is_preserved(self):
        self.output.mkdir()
        sentinel = self.output / "aero-build-info.txt"
        sentinel.write_text("existing build metadata\n", encoding="utf-8")
        environment = dict(os.environ)
        environment["PATH"] = f"{self.fake_bin}:{environment['PATH']}"

        result = subprocess.run(
            ["bash", str(SCRIPT), str(self.kernel), str(self.output)],
            capture_output=True,
            text=True,
            env=environment,
            check=False,
        )

        self.assertNotEqual(result.returncode, 0)
        self.assertIn("refusing to overwrite existing build metadata", result.stderr)
        self.assertEqual(sentinel.read_text(encoding="utf-8"), "existing build metadata\n")

    def test_build_metadata_rejects_non_aero_kernel_release(self):
        environment = dict(os.environ)
        environment["PATH"] = f"{self.fake_bin}:{environment['PATH']}"
        environment["AERO_TEST_KERNEL_RELEASE"] = "6.18.65-KiT+"

        result = subprocess.run(
            ["bash", str(SCRIPT), str(self.kernel), str(self.output)],
            capture_output=True,
            text=True,
            env=environment,
            check=False,
        )

        self.assertNotEqual(result.returncode, 0)
        self.assertIn("kernel release does not contain the Aero suffix", result.stderr)
        self.assertFalse((self.output / "aero-build-info.txt").exists())

    def test_build_and_boot_producers_use_the_metadata_layout(self):
        workflow = (ROOT / ".github/workflows/kernel-build.yml").read_text(
            encoding="utf-8"
        )
        rootfs_builder = (ROOT / "build-rootfs.sh").read_text(encoding="utf-8")
        boot_script = (ROOT / "scripts/test-qemu-boot.sh").read_text(
            encoding="utf-8"
        )
        local_qemu_script = (ROOT / "scripts/test-qemu-local.sh").read_text(
            encoding="utf-8"
        )
        grub = (ROOT / "aero-usb-grub.cfg").read_text(encoding="utf-8")

        self.assertIn("build/initramfs-aero.img", workflow)
        self.assertIn("boot/aero-vmlinuz-$KERNEL_RELEASE", workflow)
        self.assertIn("boot/initramfs-aero.img", workflow)
        self.assertIn("aero-kernel-x86_64.tar.gz", workflow)
        self.assertIn("aero-kernel-x86_64", workflow)
        self.assertIn("boot/aero-kernel-release.txt", workflow)
        self.assertIn("aero-build-dependencies.txt", workflow)
        self.assertIn("scripts/record-aero-build-info.sh", workflow)
        self.assertIn("scripts/test-qemu-bios.sh", workflow)
        self.assertIn("qemu-bios/serial.log", workflow)
        bios_upload = workflow[
            workflow.index("- name: Upload AeroOS BIOS boot diagnostics"):
        ]
        bios_upload = bios_upload.split("\n      - name:", 1)[0]
        self.assertIn("if: always()", bios_upload)
        self.assertIn("${{ runner.temp }}/qemu-bios/serial.log", bios_upload)
        self.assertIn("${{ runner.temp }}/qemu-bios/boot.log", bios_upload)
        self.assertIn("aero-bios-test-diagnostics", bios_upload)
        self.assertIn("$RUNNER_TEMP/aero-staging", workflow)
        self.assertIn("validation/aero-uefi-gui.img", workflow)
        self.assertIn("aero-qemu-runtime-test", workflow)
        self.assertIn("aero-uefi-gui-test-diagnostics", workflow)
        self.assertIn("cp kernel/config/aero_defconfig", workflow)
        self.assertIn('"$ARTIFACT_DIR/boot/aero_defconfig"', workflow)
        self.assertNotIn("$KERNEL_DIR/defconfig", workflow)
        self.assertIn("AERO_BUSYBOX=", workflow)
        self.assertIn("AERO_QEMU_TEST_WORK_DIR:", workflow)
        self.assertIn('AERO_QEMU_TEST_WORK_DIR="$QEMU_WORK_DIR"', local_qemu_script)
        self.assertIn('"$BUILD_DIR/initramfs-aero.img"', rootfs_builder)
        self.assertIn(
            'BUSYBOX_BIN="${AERO_BUSYBOX:-$(command -v busybox || true)}"',
            rootfs_builder,
        )
        self.assertIn(
            'if [[ -n "${AERO_QEMU_TEST_WORK_DIR:-}" ]]; then',
            boot_script,
        )
        self.assertIn(
            'WORK_DIR="$(realpath -m "$AERO_QEMU_TEST_WORK_DIR")"',
            boot_script,
        )
        self.assertIn('WORK_DIR="$(mktemp -d)"', boot_script)
        self.assertIn('"$PROJECT_DIR/aero-usb-grub.cfg"', boot_script)
        self.assertIn("/AeroOS/vmlinuz-Aero", grub)
        self.assertIn("/AeroOS/initramfs-aero.img", grub)


if __name__ == "__main__":
    unittest.main()
