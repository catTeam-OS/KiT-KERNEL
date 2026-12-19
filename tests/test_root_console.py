from contextlib import redirect_stderr, redirect_stdout
import io
import os
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest import mock

from scripts.configure_root_console import configure_console, main


ROOT = Path(__file__).resolve().parents[1]


class RootConsolePolicyTests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.rootfs = Path(self.temp_dir.name)
        (self.rootfs / "etc").mkdir()
        (self.rootfs / "etc/inittab").write_text(
            "::sysinit:/bin/mount -t proc proc /proc\n", encoding="utf-8"
        )
        (self.rootfs / "etc/shadow").write_text(
            "root:!:0:0:99999:7:::\n", encoding="utf-8"
        )

    def tearDown(self):
        self.temp_dir.cleanup()

    def test_development_mode_keeps_direct_console_and_locked_password(self):
        configure_console(self.rootfs, "development")
        self.assertIn(
            "tty0::respawn:/bin/cttyhack /bin/sh",
            (self.rootfs / "etc/inittab").read_text(),
        )
        self.assertIn("# AeroOS console mode: development", (self.rootfs / "etc/inittab").read_text())
        self.assertEqual((self.rootfs / "etc/shadow").read_text(), "root:!:0:0:99999:7:::\n")

    def test_release_mode_requires_hash_without_mutating_rootfs(self):
        original_inittab = (self.rootfs / "etc/inittab").read_bytes()
        original_shadow = (self.rootfs / "etc/shadow").read_bytes()
        with self.assertRaisesRegex(
            ValueError, "requires a valid SHA-256 or SHA-512 crypt hash"
        ):
            configure_console(self.rootfs, "release")
        self.assertEqual((self.rootfs / "etc/inittab").read_bytes(), original_inittab)
        self.assertEqual((self.rootfs / "etc/shadow").read_bytes(), original_shadow)

    def test_release_mode_uses_login_and_sets_supplied_hash(self):
        password_hashes = (
            "$5$AeroTest$fzY5PCQFDoEhJbj0QLzwwA/UoPaKSNkkzOTxXxZh6E4",
            "$6$AeroTest$LBlAXPT2JBDHP4Ch5nnKdHKjwOJzRka04BnZgXKf6NIt0X4FeiecBADQ9482/XjDXS6KS2IaMv4ydPSysg2u91",
        )
        for password_hash in password_hashes:
            with self.subTest(algorithm=password_hash[1]):
                configure_console(self.rootfs, "release", password_hash)
                inittab = (self.rootfs / "etc/inittab").read_text()
                self.assertIn("tty0::respawn:/bin/cttyhack /bin/login", inittab)
                self.assertNotIn("/bin/sh", inittab)
                self.assertIn(
                    f"root:{password_hash}:0:0:99999:7:::",
                    (self.rootfs / "etc/shadow").read_text(),
                )
                (self.rootfs / "etc/inittab").write_text(
                    "::sysinit:/bin/mount -t proc proc /proc\n", encoding="utf-8"
                )
                (self.rootfs / "etc/shadow").write_text(
                    "root:!:0:0:99999:7:::\n", encoding="utf-8"
                )

    def test_release_mode_rejects_malformed_hash(self):
        invalid_hashes = (
            "",
            "!",
            "$1$salt$abcdefghijklmnopqrstuv",
            "$2y$05$salt$" + "a" * 53,
            "$5$AeroTest$short",
            "$6$AeroTest$" + "a" * 85,
            "$5$AeroTest$" + "a" * 44,
            "$5$rounds=999$AeroTest$" + "a" * 43,
            "$6$rounds=1000000000$AeroTest$" + "a" * 86,
            "$5$" + "s" * 17 + "$" + "a" * 43,
            "$6$AeroTest$" + "a" * 85 + ":extra",
        )
        for password_hash in invalid_hashes:
            with self.subTest(password_hash=password_hash):
                with self.assertRaisesRegex(ValueError, "requires a valid SHA-256 or SHA-512"):
                    configure_console(self.rootfs, "release", password_hash)
                self.assertNotIn(
                    "tty0::respawn:", (self.rootfs / "etc/inittab").read_text()
                )

    def test_password_hash_environment_uses_aero_name_only(self):
        aero_hash = "$5$AeroTest$fzY5PCQFDoEhJbj0QLzwwA/UoPaKSNkkzOTxXxZh6E4"
        legacy_hash = (
            "$6$AeroTest$"
            "LBlAXPT2JBDHP4Ch5nnKdHKjwOJzRka04BnZgXKf6NIt0X4FeiecBADQ9482/"
            "XjDXS6KS2IaMv4ydPSysg2u91"
        )

        def run_with_environment(environment):
            (self.rootfs / "etc/inittab").write_text(
                "::sysinit:/bin/mount -t proc proc /proc\n", encoding="utf-8"
            )
            (self.rootfs / "etc/shadow").write_text(
                "root:!:0:0:99999:7:::\n", encoding="utf-8"
            )
            with (
                mock.patch.dict(os.environ, environment, clear=True),
                redirect_stdout(io.StringIO()),
                redirect_stderr(io.StringIO()),
            ):
                return main(
                    ["--rootfs", str(self.rootfs), "--mode", "release"]
                )

        self.assertEqual(
            run_with_environment({"AERO_ROOT_PASSWORD_HASH": aero_hash}),
            0,
        )
        self.assertIn(
            f"root:{aero_hash}:", (self.rootfs / "etc/shadow").read_text()
        )

        self.assertEqual(
            run_with_environment({"KIT_ROOT_PASSWORD_HASH": legacy_hash}),
            1,
        )
        self.assertEqual(
            (self.rootfs / "etc/shadow").read_text(),
            "root:!:0:0:99999:7:::\n",
        )

        self.assertEqual(
            run_with_environment(
                {
                    "AERO_ROOT_PASSWORD_HASH": "invalid",
                    "KIT_ROOT_PASSWORD_HASH": legacy_hash,
                }
            ),
            1,
        )
        self.assertEqual(
            (self.rootfs / "etc/shadow").read_text(),
            "root:!:0:0:99999:7:::\n",
        )

    def test_build_rootfs_console_mode_uses_aero_name_and_default(self):
        assignment = next(
            line
            for line in (ROOT / "build-rootfs.sh").read_text(
                encoding="utf-8"
            ).splitlines()
            if line.startswith("AERO_CONSOLE_MODE=")
        )
        cases = (
            ({"AERO_CONSOLE_MODE": "release"}, "release"),
            ({}, "development"),
            ({"KIT_CONSOLE_MODE": "release"}, "development"),
        )
        for variables, expected in cases:
            with self.subTest(variables=variables):
                environment = dict(os.environ)
                environment.pop("AERO_CONSOLE_MODE", None)
                environment.pop("KIT_CONSOLE_MODE", None)
                environment.update(variables)
                result = subprocess.run(
                    [
                        "bash",
                        "-c",
                        f'{assignment}\nprintf "%s" "$AERO_CONSOLE_MODE"',
                    ],
                    capture_output=True,
                    text=True,
                    env=environment,
                    check=False,
                )
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual(result.stdout, expected)


if __name__ == "__main__":
    unittest.main()
