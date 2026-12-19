import re
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
WORKFLOWS = ROOT / ".github" / "workflows"
BRAND_TERMS = ("Aero Kernel", "AeroOS")


class AeroBrandingConsistencyTests(unittest.TestCase):
    def test_project_owned_paths_use_aero_names(self):
        renames = {
            "kernel/config/kit_defconfig": "kernel/config/aero_defconfig",
            "kit-usb-grub.cfg": "aero-usb-grub.cfg",
            "docs/distribution-compliance.md": "docs/aeroos-distribution-compliance.md",
            "docs/kernel-security-policy.md": "docs/aero-kernel-security-policy.md",
            "scripts/record-build-info.sh": "scripts/record-aero-build-info.sh",
            "tests/test_branding_consistency.py": "tests/test_aero_branding_consistency.py",
            "tests/test_build_info.py": "tests/test_aero_build_info.py",
            "tests/test_os_identity.py": "tests/test_aero_os_identity.py",
        }
        for old_path, aero_path in renames.items():
            with self.subTest(path=old_path):
                self.assertFalse((ROOT / old_path).exists())
                self.assertTrue((ROOT / aero_path).is_file())

    def test_document_titles_use_current_branding(self):
        documents = {
            "README.md": "# Aero Kernel",
            "docs/aero-kernel-security-policy.md": "# Aero Kernel Security Policy",
            "docs/aeroos-distribution-compliance.md": "# AeroOS Distribution Compliance",
        }
        for path, expected_title in documents.items():
            with self.subTest(path=path):
                first_line = (ROOT / path).read_text(encoding="utf-8").splitlines()[0]
                self.assertEqual(first_line, expected_title)

    def test_workflow_and_job_display_names_use_current_branding(self):
        for path in sorted(WORKFLOWS.glob("*.yml")):
            content = path.read_text(encoding="utf-8")
            lines = content.splitlines()
            display_names = [
                line.split(":", 1)[1].strip()
                for line in lines
                if line.startswith("name:")
            ]
            display_names.extend(
                match.group(1).strip()
                for line in lines
                if (match := re.match(r"^    name:\s*(.+)$", line))
            )
            with self.subTest(workflow=path.name):
                self.assertGreaterEqual(len(display_names), 2)
                self.assertIsNone(re.search(r"(?i)(KiT|kitOS|KIT|kit-)", content))
                self.assertTrue(
                    all(any(term in name for term in BRAND_TERMS) for name in display_names),
                    display_names,
                )
                jobs_section = content.split("\njobs:\n", 1)[1]
                job_ids = re.findall(r"^  ([a-z0-9][a-z0-9-]*):\s*$", jobs_section, re.MULTILINE)
                self.assertTrue(job_ids)
                self.assertTrue(all(job_id.startswith("aero-") for job_id in job_ids))

    def test_active_rootfs_and_docs_use_consistent_branding(self):
        scan_paths = (
            ROOT / "rootfs",
            ROOT / "docs",
            ROOT / "scripts",
            ROOT / "build-rootfs.sh",
            ROOT / "aero-usb-grub.cfg",
        )
        for path in scan_paths:
            paths = [path] if path.is_file() else list(path.rglob("*"))
            for candidate in paths:
                if (
                    not candidate.is_file()
                    or candidate.suffix == ".pyc"
                    or "__pycache__" in candidate.parts
                ):
                    continue
                content = candidate.read_text(encoding="utf-8", errors="replace")
                with self.subTest(path=candidate):
                    for line in content.splitlines():
                        if "KiT-Testing" in line:
                            self.assertIn("legacy", line.lower(), line)
                    content = content.replace("KiT-Testing", "protected-legacy-evidence")
                    self.assertIsNone(
                        re.search(r"(?i)(KiT|kitOS|KIT|kit-)", content),
                        candidate,
                    )

        boot_banner = (ROOT / "rootfs/etc/boot-banner").read_text()
        os_release = (ROOT / "rootfs/etc/os-release").read_text()
        shutdown = (ROOT / "rootfs/sbin/shutdown").read_text()
        build_rootfs = (ROOT / "build-rootfs.sh").read_text()
        configure_console = (
            ROOT / "scripts/configure_root_console.py"
        ).read_text()
        self.assertIn("AeroOS", boot_banner)
        self.assertIn("Aero Kernel ", boot_banner)
        self.assertIn("Breeze", boot_banner)
        self.assertIn('NAME="AeroOS"', os_release)
        self.assertIn("ID=aero", os_release)
        self.assertIn("AeroOS shutdown:", shutdown)
        self.assertIn("AeroOS initramfs ready:", build_rootfs)
        self.assertIn("AeroOS build error:", build_rootfs)
        self.assertIn("AeroOS {args.mode} console configured.", configure_console)

    def test_local_qemu_helper_defaults_to_separate_aero_paths(self):
        helper = (ROOT / "scripts/test-qemu-local.sh").read_text(
            encoding="utf-8"
        )
        self.assertIn(
            'AERO_ARTIFACT="$HOME/Aero-Testing/kernel/aero-kernel-x86_64.tar.gz"',
            helper,
        )
        self.assertIn('TEST_DIR="$HOME/Aero-Testing/kernel/qemu-test"', helper)


if __name__ == "__main__":
    unittest.main()
