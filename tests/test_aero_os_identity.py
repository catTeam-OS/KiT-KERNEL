import unittest
from pathlib import Path
import os
import subprocess
import tempfile


ROOTFS = Path(__file__).resolve().parents[1] / "rootfs"


class AeroOsIdentityTests(unittest.TestCase):
    def test_rootfs_uses_aeroos_identity(self):
        os_release = (ROOTFS / "etc/os-release").read_text(encoding="utf-8")
        hostname = (ROOTFS / "etc/hostname").read_text(encoding="utf-8")
        boot_banner = (ROOTFS / "etc/boot-banner").read_text(encoding="utf-8")
        shutdown = (ROOTFS / "sbin/shutdown").read_text(encoding="utf-8")

        self.assertIn('NAME="AeroOS"\n', os_release)
        self.assertIn('PRETTY_NAME="AeroOS"\n', os_release)
        self.assertIn("ID=aero\n", os_release)
        self.assertIn('VARIANT="AeroOS"\n', os_release)
        self.assertIn("VARIANT_ID=aero\n", os_release)
        self.assertIn('ANSI_COLOR="36"\n', os_release)
        self.assertEqual(hostname, "aero\n")
        self.assertIn("AeroOS", boot_banner)
        self.assertIn("Aero Kernel ", boot_banner)
        self.assertIn("Breeze", boot_banner)
        self.assertIn("AeroOS shutdown:", shutdown)

    def test_init_starts_busybox_and_prints_aero_branding(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            base = Path(temp_dir)
            fake_bin = base / "bin"
            fake_bin.mkdir()
            fake_busybox = fake_bin / "busybox"
            fake_busybox.write_text(
                "#!/bin/sh\n"
                "if [ \"$1\" = init ]; then\n"
                "  echo AERO_BUSYBOX_INIT_STARTED\n"
                "  exit 0\n"
                "fi\n"
                "exit 1\n",
                encoding="utf-8",
            )
            fake_busybox.chmod(0o755)
            fake_mount = fake_bin / "mount"
            fake_mount.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
            fake_mount.chmod(0o755)
            fake_uname = fake_bin / "uname"
            fake_uname.write_text("#!/bin/sh\necho 6.18.65-Aero+\n", encoding="utf-8")
            fake_uname.chmod(0o755)

            environment = dict(os.environ)
            environment["PATH"] = f"{fake_bin}:{environment['PATH']}"
            environment["AERO_INIT_BUSYBOX"] = str(fake_busybox)
            environment["AERO_INIT_MOUNT"] = str(fake_mount)
            result = subprocess.run(
                ["/bin/sh", str(ROOTFS / "init")],
                capture_output=True,
                text=True,
                env=environment,
                check=False,
            )

            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertIn("AeroOS", result.stdout)
            self.assertRegex(result.stdout, r"Aero Kernel [^\n]+")
            self.assertIn("Starting system...", result.stdout)
            self.assertIn("AERO_BUSYBOX_INIT_STARTED", result.stdout)

    def test_init_reports_critical_mount_failure_and_enters_emergency(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            base = Path(temp_dir)
            fake_bin = base / "bin"
            fake_bin.mkdir()
            fake_busybox = fake_bin / "busybox"
            fake_busybox.write_text(
                "#!/bin/sh\n"
                "echo AERO_BUSYBOX_INIT_STARTED\n",
                encoding="utf-8",
            )
            fake_busybox.chmod(0o755)
            fake_mount = fake_bin / "mount"
            fake_mount.write_text("#!/bin/sh\nexit 1\n", encoding="utf-8")
            fake_mount.chmod(0o755)
            fake_uname = fake_bin / "uname"
            fake_uname.write_text("#!/bin/sh\necho unknown\n", encoding="utf-8")
            fake_uname.chmod(0o755)

            environment = dict(os.environ)
            environment["PATH"] = f"{fake_bin}:{environment['PATH']}"
            environment["AERO_INIT_BUSYBOX"] = str(fake_busybox)
            environment["AERO_INIT_MOUNT"] = str(fake_mount)
            result = subprocess.run(
                ["/bin/sh", str(ROOTFS / "init")],
                capture_output=True,
                text=True,
                env=environment,
                check=False,
            )
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertIn("AeroOS startup error:", result.stderr)
            self.assertNotIn("AERO_BUSYBOX_INIT_STARTED", result.stdout)

    def test_init_reports_missing_busybox_and_preserves_emergency_shell(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            fake_mount = Path(temp_dir) / "mount"
            fake_mount.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
            fake_mount.chmod(0o755)
            environment = dict(os.environ)
            environment["AERO_INIT_MOUNT"] = str(fake_mount)
            environment["AERO_INIT_BUSYBOX"] = "/missing/aero-busybox"
            result = subprocess.run(
                ["/bin/sh", str(ROOTFS / "init")],
                capture_output=True,
                text=True,
                env=environment,
                check=False,
            )
            self.assertIn("AeroOS startup error: BusyBox init is unavailable", result.stderr)

    def test_inittab_starts_identity_banner_without_duplicate_mounts(self):
        inittab = (ROOTFS / "etc/inittab").read_text(encoding="utf-8")
        self.assertIn("::sysinit:/bin/hostname -F /etc/hostname", inittab)
        self.assertIn("::sysinit:/etc/boot-banner", inittab)
        self.assertNotIn("mount -t devtmpfs", inittab)
        self.assertNotIn("mount -t proc", inittab)
        self.assertNotIn("mount -t sysfs", inittab)


if __name__ == "__main__":
    unittest.main()
