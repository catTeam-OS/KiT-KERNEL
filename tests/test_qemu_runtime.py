from contextlib import redirect_stderr, redirect_stdout
import gzip
import hashlib
import importlib.util
import io
import os
from pathlib import Path
import shutil
import stat
import subprocess
import sys
import tarfile
import tempfile
from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace
import unittest
from unittest import mock


ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "scripts"
sys.path.insert(0, str(SCRIPTS))
SPEC = importlib.util.spec_from_file_location(
    "aero_qemu_runtime", SCRIPTS / "test-qemu-runtime.py"
)
assert SPEC is not None and SPEC.loader is not None
runtime = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(runtime)


def _newc_entry(name, mode, payload=b"", *, nlink=1, inode=1):
    encoded_name = name.encode("utf-8") + b"\0"
    fields = (
        inode,
        mode,
        0,
        0,
        nlink,
        0,
        len(payload),
        0,
        0,
        0,
        0,
        len(encoded_name),
        0,
    )
    header = b"070701" + b"".join(f"{field:08x}".encode() for field in fields)
    result = header + encoded_name
    result += b"\0" * ((-len(result)) % 4)
    result += payload
    result += b"\0" * ((-len(payload)) % 4)
    return result


def _newc_archive(entries):
    data = b"".join(
        _newc_entry(name, mode, payload, inode=index)
        for index, (name, mode, payload) in enumerate(entries, start=1)
    )
    return data + _newc_entry("TRAILER!!!", 0)


class QemuRuntimeSafetyTests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.base = Path(self.temp_dir.name)

    def tearDown(self):
        self.temp_dir.cleanup()

    def test_qemu_boot_work_dir_uses_aero_name_and_preserves_default(self):
        boot_script = (SCRIPTS / "test-qemu-boot.sh").read_text(encoding="utf-8")
        lines = boot_script.splitlines()
        start = next(
            index
            for index, line in enumerate(lines)
            if line.startswith('if [[ -n "${AERO_QEMU_TEST_WORK_DIR:-}" ]]')
        )
        end = next(index for index in range(start + 1, len(lines)) if lines[index] == "fi")
        setup = "\n".join(lines[start : end + 1])
        aero_work_dir = self.base / "aero-work"
        legacy_work_dir = self.base / "legacy-work"
        environment = dict(os.environ)
        environment["TMPDIR"] = str(self.base)

        def resolve(variables):
            test_environment = environment.copy()
            test_environment.pop("AERO_QEMU_TEST_WORK_DIR", None)
            test_environment.update(variables)
            result = subprocess.run(
                ["bash", "-c", f'{setup}\nprintf "%s" "$WORK_DIR"'],
                capture_output=True,
                text=True,
                env=test_environment,
                check=True,
            )
            return Path(result.stdout)

        self.assertEqual(resolve({"AERO_QEMU_TEST_WORK_DIR": str(aero_work_dir)}), aero_work_dir)
        default_work_dir = resolve({"QEMU_TEST_WORK_DIR": str(legacy_work_dir)})
        self.assertTrue(default_work_dir.is_dir())
        self.assertEqual(default_work_dir.parent, self.base)
        self.assertNotEqual(default_work_dir, legacy_work_dir)

    def test_qemu_boot_refuses_to_overwrite_an_existing_work_directory(self):
        work_dir = self.base / "existing-boot-work"
        work_dir.mkdir()
        sentinel = work_dir / "preserve.log"
        sentinel.write_text("existing log\n", encoding="utf-8")
        dummy_kernel = self.base / "kernel.fixture"
        dummy_kernel.write_bytes(b"fixture")
        dummy_initramfs = self.base / "initramfs.fixture"
        dummy_initramfs.write_bytes(b"fixture")
        environment = dict(os.environ)
        environment["AERO_QEMU_TEST_WORK_DIR"] = str(work_dir)

        result = subprocess.run(
            [
                "bash",
                str(SCRIPTS / "test-qemu-boot.sh"),
                str(dummy_kernel),
                str(dummy_initramfs),
                "6.18.65-Aero+",
            ],
            capture_output=True,
            text=True,
            env=environment,
            check=False,
        )

        self.assertEqual(result.returncode, 1)
        self.assertIn("refusing to reuse existing QEMU work directory", result.stderr)
        self.assertEqual(sentinel.read_text(encoding="utf-8"), "existing log\n")

    def test_qemu_gui_missing_realpath_fails_before_work_directory_creation(self):
        utility_bin = self.base / "gui-no-realpath-bin"
        utility_bin.mkdir()
        dummy_kernel = self.base / "gui-realpath-kernel.fixture"
        dummy_kernel.write_bytes(b"fixture")
        dummy_initramfs = self.base / "gui-realpath-initramfs.fixture"
        dummy_initramfs.write_bytes(b"fixture")
        work_dir = self.base / "gui-realpath-work"
        environment = dict(os.environ)
        environment["PATH"] = str(utility_bin)

        result = subprocess.run(
            [
                "/bin/bash",
                str(SCRIPTS / "test-qemu-gui.sh"),
                str(dummy_kernel),
                str(dummy_initramfs),
                "6.18.65-Aero+",
                str(work_dir),
            ],
            capture_output=True,
            text=True,
            env=environment,
            check=False,
        )

        self.assertEqual(result.returncode, 1)
        self.assertIn("required tool not found: realpath", result.stderr)
        self.assertFalse(work_dir.exists())

    def test_qemu_boot_missing_utility_fails_before_work_directory_creation(self):
        dummy_kernel = self.base / "kernel.fixture"
        dummy_kernel.write_bytes(b"fixture")
        dummy_initramfs = self.base / "initramfs.fixture"
        dummy_initramfs.write_bytes(b"fixture")
        utility_bin = self.base / "missing-boot-utility-bin"
        utility_bin.mkdir()
        work_dir = self.base / "missing-boot-utility-work"
        environment = dict(os.environ)
        environment["PATH"] = str(utility_bin)
        environment["AERO_QEMU_TEST_WORK_DIR"] = str(work_dir)

        result = subprocess.run(
            [
                "/bin/bash",
                str(SCRIPTS / "test-qemu-boot.sh"),
                str(dummy_kernel),
                str(dummy_initramfs),
                "6.18.65-Aero+",
            ],
            capture_output=True,
            text=True,
            env=environment,
            check=False,
        )

        self.assertEqual(result.returncode, 1)
        self.assertIn("required tool not found", result.stderr)
        self.assertFalse(work_dir.exists())

    def test_qemu_bios_missing_arguments_and_existing_output_are_rejected(self):
        bios_script = SCRIPTS / "test-qemu-bios.sh"
        missing = subprocess.run(
            ["bash", str(bios_script)],
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(missing.returncode, 2)
        self.assertIn("Usage:", missing.stderr)

        work_dir = self.base / "existing-bios-work"
        work_dir.mkdir()
        sentinel = work_dir / "preserve.log"
        sentinel.write_text("existing BIOS log\n", encoding="utf-8")
        dummy_kernel = self.base / "kernel.fixture"
        dummy_kernel.write_bytes(b"fixture")
        dummy_initramfs = self.base / "initramfs.fixture"
        dummy_initramfs.write_bytes(b"fixture")
        environment = dict(os.environ)
        environment["AERO_QEMU_TEST_WORK_DIR"] = str(work_dir)
        existing = subprocess.run(
            [
                "bash",
                str(bios_script),
                str(dummy_kernel),
                str(dummy_initramfs),
                "6.18.65-Aero+",
            ],
            capture_output=True,
            text=True,
            env=environment,
            check=False,
        )
        self.assertEqual(existing.returncode, 1)
        self.assertIn("refusing to reuse existing QEMU work directory", existing.stderr)
        self.assertEqual(sentinel.read_text(encoding="utf-8"), "existing BIOS log\n")

        protected = self.base / "must-not-be-created"
        environment = dict(os.environ)
        environment["AERO_QEMU_TEST_WORK_DIR"] = str(protected)
        missing_inputs = subprocess.run(
            [
                "bash",
                str(bios_script),
                str(self.base / "missing-kernel"),
                str(self.base / "missing-initramfs"),
                "6.18.65-Aero+",
            ],
            capture_output=True,
            text=True,
            env=environment,
            check=False,
        )
        self.assertEqual(missing_inputs.returncode, 1)
        self.assertIn("kernel image is not readable", missing_inputs.stderr)
        self.assertFalse(protected.exists())

        missing_utility_dir = self.base / "missing-utility-bin"
        missing_utility_dir.mkdir()
        missing_utility_work = self.base / "missing-utility-work"
        environment = dict(os.environ)
        environment["PATH"] = str(missing_utility_dir)
        environment["AERO_QEMU_TEST_WORK_DIR"] = str(missing_utility_work)
        missing_utility = subprocess.run(
            [
                "/bin/bash",
                str(bios_script),
                str(dummy_kernel),
                str(dummy_initramfs),
                "6.18.65-Aero+",
            ],
            capture_output=True,
            text=True,
            env=environment,
            check=False,
        )
        self.assertEqual(missing_utility.returncode, 1)
        self.assertIn("required tool not found", missing_utility.stderr)
        self.assertFalse(missing_utility_work.exists())

        dirname_work = self.base / "missing-dirname-work"
        dirname_bin = self.base / "dirname-missing-bin"
        dirname_bin.mkdir()
        for tool in (
            "timeout",
            "qemu-system-x86_64",
            "mktemp",
            "mkdir",
            "cp",
            "grep",
            "sed",
            "realpath",
            "grub-mkrescue",
        ):
            resolved = shutil.which(tool)
            if resolved:
                (dirname_bin / tool).symlink_to(resolved)
        environment = dict(os.environ)
        environment["PATH"] = str(dirname_bin)
        environment["AERO_QEMU_TEST_WORK_DIR"] = str(dirname_work)
        missing_dirname = subprocess.run(
            [
                "/bin/bash",
                str(bios_script),
                str(dummy_kernel),
                str(dummy_initramfs),
                "6.18.65-Aero+",
            ],
            capture_output=True,
            text=True,
            env=environment,
            check=False,
        )
        self.assertEqual(missing_dirname.returncode, 1)
        self.assertIn("required tool not found: dirname", missing_dirname.stderr)
        self.assertFalse(dirname_work.exists())

        script_text = bios_script.read_text(encoding="utf-8")
        for tool in (
            "timeout",
            "qemu-system-x86_64",
            "mktemp",
            "mkdir",
            "cp",
            "grep",
            "sed",
            "dirname",
        ):
            self.assertIn(tool, script_text)

    def test_shutdown_and_reboot_results_are_distinguished_from_availability(self):
        guest_script = (SCRIPTS / "qemu-runtime-tests.sh").read_text(encoding="utf-8")
        host_script = (SCRIPTS / "test-qemu-runtime.py").read_text(encoding="utf-8")
        self.assertIn("test_shutdown_availability()", guest_script)
        self.assertIn("for applet in reboot halt poweroff; do", guest_script)
        self.assertIn("run_guest_power_action(", host_script)
        self.assertIn("POWER_ACTION_TIMEOUT_SECONDS = 30", host_script)
        self.assertIn('"shutdown_availability"', host_script)
        self.assertIn('"guest_shutdown"', host_script)
        self.assertIn('"guest_reboot"', host_script)

    def test_guest_power_action_requires_qemu_exit_and_guest_marker(self):
        rootfs = self.base / "power-root"
        work_dir = self.base / "power-work"
        logs_dir = self.base / "power-logs"
        for directory in (rootfs, work_dir, logs_dir):
            directory.mkdir()
        kernel = self.base / "kernel.fixture"
        kernel.write_bytes(b"fixture")

        def fake_pack(_rootfs, output):
            output.write_bytes(b"initramfs fixture")

        def fake_qemu(command, **_kwargs):
            serial_arg = command[command.index("-serial") + 1]
            serial_path = Path(serial_arg.removeprefix("file:"))
            if "guest_shutdown" in serial_path.name:
                serial_path.write_text(
                    "AERO_POWER_ACTION_BEGIN|shutdown\n", encoding="utf-8"
                )
            else:
                serial_path.write_text(
                    "AERO_POWER_ACTION_BEGIN|reboot\n"
                    "AERO_POWER_ACTION_RETURNED|reboot|1\n",
                    encoding="utf-8",
                )
            return SimpleNamespace(returncode=0)

        with (
            mock.patch.object(runtime, "pack_initramfs", side_effect=fake_pack),
            mock.patch.object(runtime.subprocess, "run", side_effect=fake_qemu),
        ):
            shutdown = runtime.run_guest_power_action(
                "guest_shutdown",
                "shutdown",
                "-P",
                kernel,
                rootfs,
                work_dir,
                logs_dir,
                {},
                "qemu-test",
                "tcg,thread=multi",
                "max",
            )
            reboot = runtime.run_guest_power_action(
                "guest_reboot",
                "reboot",
                "-r",
                kernel,
                rootfs,
                work_dir,
                logs_dir,
                {},
                "qemu-test",
                "tcg,thread=multi",
                "max",
            )

        self.assertEqual(shutdown[0], "PASS")
        self.assertEqual(reboot[0], "FAIL")
        self.assertIn("command returned", reboot[1])
        init_script = (rootfs / "qemu-runtime-power-action-init").read_text(
            encoding="utf-8"
        )
        self.assertIn("/sbin/shutdown -r now", init_script)

    def test_qemu_gui_refuses_to_overwrite_an_existing_work_directory(self):
        work_dir = self.base / "existing-gui-work"
        work_dir.mkdir()
        sentinel = work_dir / "preserve.log"
        sentinel.write_text("existing log\n", encoding="utf-8")
        dummy_kernel = self.base / "gui-kernel.fixture"
        dummy_kernel.write_bytes(b"fixture")
        dummy_initramfs = self.base / "gui-initramfs.fixture"
        dummy_initramfs.write_bytes(b"fixture")

        result = subprocess.run(
            [
                "bash",
                str(SCRIPTS / "test-qemu-gui.sh"),
                str(dummy_kernel),
                str(dummy_initramfs),
                "6.18.65-Aero+",
                str(work_dir),
            ],
            capture_output=True,
            text=True,
            check=False,
        )

        self.assertEqual(result.returncode, 1)
        self.assertIn("refusing to reuse existing QEMU work directory", result.stderr)
        self.assertEqual(sentinel.read_text(encoding="utf-8"), "existing log\n")

    def test_local_qemu_helper_refuses_to_overwrite_existing_test_directory(self):
        home = self.base / "home"
        test_dir = home / "Aero-Testing/kernel/qemu-test"
        test_dir.mkdir(parents=True)
        sentinel = test_dir / "preserve.log"
        sentinel.write_text("existing log\n", encoding="utf-8")
        environment = dict(os.environ)
        environment["HOME"] = str(home)

        result = subprocess.run(
            ["bash", str(SCRIPTS / "test-qemu-local.sh")],
            capture_output=True,
            text=True,
            env=environment,
            check=False,
        )

        self.assertEqual(result.returncode, 1)
        self.assertIn("refusing to reuse existing local QEMU test directory", result.stderr)
        self.assertEqual(sentinel.read_text(encoding="utf-8"), "existing log\n")

    def test_local_qemu_helper_refuses_symlink_into_legacy_evidence(self):
        home = self.base / "symlink-home"
        legacy_root = home / "KiT-Testing"
        legacy_root.mkdir(parents=True)
        aero_root = home / "Aero-Testing"
        aero_root.symlink_to(legacy_root, target_is_directory=True)
        environment = dict(os.environ)
        environment["HOME"] = str(home)

        result = subprocess.run(
            ["bash", str(SCRIPTS / "test-qemu-local.sh")],
            capture_output=True,
            text=True,
            env=environment,
            check=False,
        )

        self.assertEqual(result.returncode, 1)
        self.assertIn("refusing to write Aero QEMU evidence", result.stderr)
        self.assertFalse((legacy_root / "kernel/qemu-test").exists())

    def test_local_qemu_helper_missing_tool_fails_before_test_directory_creation(self):
        home = self.base / "missing-tool-home"
        utility_bin = self.base / "missing-local-tool-bin"
        utility_bin.mkdir()
        environment = dict(os.environ)
        environment["HOME"] = str(home)
        environment["PATH"] = str(utility_bin)

        result = subprocess.run(
            ["/bin/bash", str(SCRIPTS / "test-qemu-local.sh")],
            capture_output=True,
            text=True,
            env=environment,
            check=False,
        )

        self.assertEqual(result.returncode, 1)
        self.assertIn("required tool not found", result.stderr)
        self.assertFalse((home / "Aero-Testing/kernel/qemu-test").exists())

    def test_runtime_root_uses_aero_override_and_ignores_legacy_alias(self):
        aero_root = self.base / "aero-runtime"
        with mock.patch.dict(
            os.environ, {"AERO_QEMU_RUNTIME_ROOT": str(aero_root)}, clear=True
        ):
            self.assertEqual(runtime._runtime_test_root(), aero_root.resolve())

        with (
            mock.patch.dict(
                os.environ, {"KIT_QEMU_RUNTIME_ROOT": str(self.base / "legacy")}, clear=True
            ),
            mock.patch.object(Path, "home", return_value=self.base),
        ):
            self.assertEqual(
                runtime._runtime_test_root(),
                (self.base / "Aero-Testing/kernel/qemu-runtime-suite").resolve(),
            )

    def test_runtime_cli_refuses_legacy_evidence_root(self):
        stderr = io.StringIO()
        legacy_root = self.base / "KiT-Testing/kernel/qemu-runtime-suite"
        with (
            mock.patch.object(Path, "home", return_value=self.base),
            mock.patch.object(runtime, "TEST_ROOT", legacy_root),
            mock.patch.object(sys, "argv", ["test-qemu-runtime.py"]),
            redirect_stderr(stderr),
        ):
            self.assertEqual(runtime.main(), 1)
        self.assertIn("refusing to write Aero QEMU evidence", stderr.getvalue())
        self.assertFalse(legacy_root.exists())

    def test_runtime_cli_does_not_discover_legacy_artifact(self):
        aero = self.base / "aero-kernel-x86_64.tar.gz"
        legacy = self.base / "kit-kernel-x86_64.tar.gz"
        legacy.write_bytes(b"legacy artifact")
        stderr = io.StringIO()

        with (
            mock.patch.object(runtime, "AERO_ARTIFACT", aero),
            mock.patch.object(sys, "argv", ["test-qemu-runtime.py"]),
            redirect_stderr(stderr),
        ):
            self.assertEqual(runtime.main(), 1)
        self.assertIn(str(aero), stderr.getvalue())

    def test_aero_boot_members_are_resolved_and_legacy_layout_is_rejected(self):
        release = "6.18.65-Aero+"
        manifest = {
            f"boot/aero-vmlinuz-{release}": "0" * 64,
            "boot/initramfs-aero.img": "1" * 64,
        }
        build_info = (
            f"kernel_image_member=boot/aero-vmlinuz-{release}\n"
            "initramfs_member=boot/initramfs-aero.img\n"
        )
        self.assertEqual(
            runtime.resolve_boot_member(
                manifest,
                build_info,
                "kernel_image_member",
                f"boot/aero-vmlinuz-{release}",
                "kernel image",
            ),
            f"./boot/aero-vmlinuz-{release}",
        )
        self.assertEqual(
            runtime.resolve_boot_member(
                manifest,
                build_info,
                "initramfs_member",
                "boot/initramfs-aero.img",
                "initramfs",
            ),
            "./boot/initramfs-aero.img",
        )
        with self.assertRaisesRegex(runtime.SuiteError, "unsupported kernel_image_member"):
            runtime.resolve_boot_member(
                {"boot/vmlinuz-6.18.65-KiT+": "0" * 64},
                "kernel_image_member=boot/vmlinuz-6.18.65-KiT+\n",
                "kernel_image_member",
                "boot/aero-vmlinuz-6.18.65-KiT+",
                "kernel image",
            )

    def test_aero_metadata_members_are_required(self):
        self.assertEqual(
            runtime.resolve_metadata_member(
                {"aero-build-info.txt": "0" * 64},
                "aero-build-info.txt",
                "build information",
            ),
            "./aero-build-info.txt",
        )
        self.assertEqual(
            runtime.resolve_metadata_member(
                {"boot/aero-kernel-release.txt": "1" * 64},
                "boot/aero-kernel-release.txt",
                "kernel release",
            ),
            "./boot/aero-kernel-release.txt",
        )

        with self.assertRaisesRegex(runtime.SuiteError, "missing build information metadata"):
            runtime.resolve_metadata_member(
                {"build-info.txt": "2" * 64},
                "aero-build-info.txt",
                "build information",
            )

    def test_boot_member_metadata_cannot_override_allowed_layouts(self):
        manifest = {"boot/aero-vmlinuz-release": "0" * 64}
        for value, expected_error in (
            ("../../outside", "unsafe"),
            ("boot/other", "unsupported"),
        ):
            with self.subTest(value=value), self.assertRaisesRegex(
                runtime.SuiteError, expected_error
            ):
                runtime.resolve_boot_member(
                    manifest,
                    f"kernel_image_member={value}\n",
                    "kernel_image_member",
                    "boot/aero-vmlinuz-release",
                    "kernel image",
                )

    def _checksum_archive(self, members, manifest_data=None):
        archive_path = self.base / "artifact.tar"
        if manifest_data is None:
            checksums = {}
            for path, data in members:
                normalized = path.removeprefix("./")
                checksums.setdefault(normalized, hashlib.sha256(data).hexdigest())
            manifest_data = "".join(
                f"{digest}  ./{path}\n" for path, digest in sorted(checksums.items())
            ).encode()
        with tarfile.open(archive_path, "w") as archive:
            for path, data in members:
                info = tarfile.TarInfo(path)
                info.size = len(data)
                archive.addfile(info, io.BytesIO(data))
            info = tarfile.TarInfo("./SHA256SUMS")
            info.size = len(manifest_data)
            archive.addfile(info, io.BytesIO(manifest_data))
        return archive_path

    def _module_archive(self, unsafe_dependency=None, *, extra_members=()):
        archive_path = self.base / "modules.tar"
        manifest = {}
        modules = (
            "virtio_blk",
            "btrfs",
            "xfs",
            "f2fs",
            "vfat",
            "msdos",
            "blake2b_generic",
            "xxhash_generic",
            "crc32c_cryptoapi",
        )
        with tarfile.open(archive_path, "w") as archive:
            files = {
                f"modules/release/kernel/test/{module}.ko": f"{module}\n".encode()
                for module in modules
            }
            files["modules/release/modules.alias"] = b""
            files["modules/release/modules.softdep"] = b""
            files["modules/release/modules.builtin"] = b"kernel/crypto/sha256.ko\n"
            for path, data in (*files.items(), *extra_members):
                info = tarfile.TarInfo(f"./{path}")
                info.size = len(data)
                archive.addfile(info, io.BytesIO(data))
                manifest[path] = hashlib.sha256(data).hexdigest()
        dep_lines = []
        for module in modules:
            path = f"kernel/test/{module}.ko"
            dependency = (
                unsafe_dependency
                if module == "btrfs" and unsafe_dependency is not None
                else ""
            )
            dep_lines.append(f"{path}: {dependency}".rstrip())
        return archive_path, manifest, ("\n".join(dep_lines) + "\n").encode()

    def test_module_dependency_traversal_and_absolute_paths_are_rejected(self):
        outside = self.base / "outside.ko"
        outside.write_bytes(b"preserve me")
        for unsafe in ("../../../../outside.ko", "/tmp/outside.ko"):
            archive_path, manifest, dep_data = self._module_archive(unsafe)
            rootfs = self.base / f"rootfs-{len(unsafe)}"
            rootfs.mkdir()
            with tarfile.open(archive_path) as archive:
                with self.subTest(path=unsafe), self.assertRaises(runtime.SuiteError):
                    runtime.stage_modules(
                        archive,
                        "release",
                        dep_data,
                        manifest,
                        rootfs,
                    )
            self.assertEqual(outside.read_bytes(), b"preserve me")
            self.assertFalse((rootfs / "lib/modules").exists())

    def test_malicious_archive_member_path_is_rejected(self):
        outside = self.base / "outside.ko"
        outside.write_bytes(b"preserve me")
        archive_path, manifest, dep_data = self._module_archive(
            extra_members=(("modules/release/../../../../outside.ko", b"attack"),),
        )
        rootfs = self.base / "rootfs"
        rootfs.mkdir()
        with tarfile.open(archive_path) as archive:
            with self.assertRaises(runtime.SuiteError):
                runtime.stage_modules(
                    archive,
                    "release",
                    dep_data,
                    manifest,
                    rootfs,
                )
        self.assertEqual(outside.read_bytes(), b"preserve me")

    def test_symlinked_module_staging_parent_is_rejected(self):
        archive_path, manifest, dep_data = self._module_archive()
        rootfs = self.base / "rootfs"
        rootfs.mkdir()
        outside = self.base / "outside"
        outside.mkdir()
        (rootfs / "lib").symlink_to(outside, target_is_directory=True)
        with tarfile.open(archive_path) as archive:
            with self.assertRaisesRegex(runtime.SuiteError, "symlink"):
                runtime.stage_modules(
                    archive,
                    "release",
                    dep_data,
                    manifest,
                    rootfs,
                )
        self.assertEqual(list(outside.iterdir()), [])

    def test_symlinked_module_metadata_target_is_rejected(self):
        archive_path, manifest, dep_data = self._module_archive()
        rootfs = self.base / "rootfs"
        module_root = rootfs / "lib/modules/release"
        module_root.mkdir(parents=True)
        outside = rootfs / "etc/passwd"
        outside.parent.mkdir()
        outside.write_bytes(b"preserve me")
        (module_root / "modules.alias").symlink_to("../../../etc/passwd")

        with tarfile.open(archive_path) as archive:
            with self.assertRaisesRegex(runtime.SuiteError, "metadata"):
                runtime.stage_modules(
                    archive,
                    "release",
                    dep_data,
                    manifest,
                    rootfs,
                )

        self.assertEqual(outside.read_bytes(), b"preserve me")

    def test_valid_modules_stage_inside_rootfs(self):
        archive_path, manifest, dep_data = self._module_archive()
        rootfs = self.base / "rootfs-valid"
        rootfs.mkdir()
        with tarfile.open(archive_path) as archive:
            count = runtime.stage_modules(
                archive, "release", dep_data, manifest, rootfs
            )
        self.assertEqual(count, 9)
        self.assertTrue(
            (rootfs / "lib/modules/release/kernel/test/virtio_blk.ko").is_file()
        )
        self.assertEqual(
            (rootfs / "lib/modules/release/modules.builtin").read_text(),
            "kernel/crypto/sha256.ko\n",
        )

    def test_newc_validator_accepts_safe_rootfs_links(self):
        archive = _newc_archive(
            [
                (".", stat.S_IFDIR | 0o755, b""),
                ("bin", stat.S_IFDIR | 0o755, b""),
                ("bin/busybox", stat.S_IFREG | 0o755, b"binary"),
                ("bin/sh", stat.S_IFLNK | 0o777, b"busybox"),
            ]
        )
        runtime.validate_newc_archive(archive)

    def test_newc_validator_rejects_traversal_absolute_and_escaping_symlinks(self):
        cases = (
            _newc_archive([("../outside", stat.S_IFREG | 0o644, b"attack")]),
            _newc_archive([("/tmp/outside", stat.S_IFREG | 0o644, b"attack")]),
            _newc_archive([("link", stat.S_IFLNK | 0o777, b"../../outside")]),
            _newc_archive(
                [
                    ("link", stat.S_IFLNK | 0o777, b"target"),
                    ("link/child", stat.S_IFREG | 0o644, b"attack"),
                ]
            ),
        )
        for data in cases:
            with self.subTest(data=data[:30]), self.assertRaises(runtime.SuiteError):
                runtime.validate_newc_archive(data)

    def test_unpack_rejects_traversal_before_writing_outside_workspace(self):
        outside = self.base / "escape"
        outside.write_bytes(b"preserve me")
        image = self.base / "malicious.img"
        image.write_bytes(
            gzip.compress(
                _newc_archive([("../escape", stat.S_IFREG | 0o644, b"attack")])
            )
        )
        rootfs = self.base / "rootfs"
        with self.assertRaises(runtime.SuiteError):
            runtime.unpack_initramfs(image, rootfs)
        self.assertEqual(outside.read_bytes(), b"preserve me")
        self.assertFalse((rootfs / "escape").exists())

    def test_summary_records_the_resolved_custom_artifact_path(self):
        custom_artifact = (self.base / "custom-kernel.tar.gz").resolve()
        summary = self.base / "summary.md"
        runtime.write_summary(
            summary,
            {},
            False,
            None,
            "test setup",
            custom_artifact,
            "0" * 64,
            "test-release",
            ("./boot/aero-vmlinuz-test-release", "./boot/initramfs-aero.img"),
        )
        summary_text = summary.read_text()
        self.assertIn(f"Artifact: {custom_artifact}", summary_text)
        self.assertIn(
            "Kernel image member: ./boot/aero-vmlinuz-test-release",
            summary_text,
        )
        self.assertIn("Initramfs member: ./boot/initramfs-aero.img", summary_text)

    def test_stability_fatal_pattern_covers_common_kernel_failures(self):
        stability_script = (SCRIPTS / "qemu-runtime-tests.sh").read_text()
        for marker in (
            "KASAN:",
            "KCSAN:",
            "Call Trace:",
            "general protection fault",
            "soft lockup",
            "hard lockup",
        ):
            self.assertIn(marker, stability_script)

    def test_summary_does_not_count_skipped_tests_as_passed(self):
        summary = self.base / "summary-skipped.md"
        results = {
            test_id: ("PASS", "completed")
            for test_id, _ in runtime.TESTS
        }
        results["filesystem_xfs_mount"] = ("SKIPPED", "formatter unavailable")

        passed = runtime.write_summary(
            summary,
            results,
            True,
            0,
            None,
            self.base / "aero-kernel-x86_64.tar.gz",
            "0" * 64,
            "6.18.65-Aero+",
            [],
        )

        self.assertFalse(passed)
        summary_text = summary.read_text(encoding="utf-8")
        self.assertIn("Overall: INCOMPLETE", summary_text)
        self.assertIn("| XFS mount operation | SKIPPED | formatter unavailable |", summary_text)

    def test_cli_summary_records_resolved_custom_artifact_path(self):
        artifact = self.base / "custom-kernel.tar.gz"
        artifact.write_bytes(b"not a gzip tar archive")
        run_root = self.base / "runs"
        stdout = io.StringIO()
        stderr = io.StringIO()
        original_cwd = Path.cwd()
        try:
            os.chdir(self.base)
            with (
                mock.patch.object(runtime, "TEST_ROOT", run_root),
                mock.patch.object(runtime.shutil, "which", return_value="/mock/tool"),
                mock.patch.object(
                    sys, "argv", ["test-qemu-runtime.py", artifact.name]
                ),
                redirect_stdout(stdout),
                redirect_stderr(stderr),
            ):
                result = runtime.main()
        finally:
            os.chdir(original_cwd)

        self.assertEqual(result, 1)
        summaries = list(run_root.glob("*/summary.md"))
        self.assertEqual(len(summaries), 1)
        self.assertIn(f"Artifact: {artifact.resolve()}", summaries[0].read_text())

    def test_serial_parser_rejects_path_like_ids_before_writing_files(self):
        logs = self.base / "logs"
        logs.mkdir()
        outside = self.base / "victim.serial.log"
        serial = self.base / "serial.log"

        for test_id in ("../victim", str(self.base / "victim")):
            serial.write_text(f"TEST_BEGIN|{test_id}\n", encoding="utf-8")
            with self.subTest(test_id=test_id), self.assertRaises(runtime.SuiteError):
                runtime.parse_serial(serial, logs)
            self.assertFalse(outside.exists())

    def test_serial_parser_rejects_unknown_malformed_and_mismatched_markers(self):
        logs = self.base / "logs"
        logs.mkdir()
        serial = self.base / "serial.log"
        bad_transcripts = (
            "TEST_BEGIN|unknown_test\n",
            "TEST_BEGIN|cpu_smp\nTEST_RESULT|../../escape|PASS|done\n",
            "TEST_BEGIN|cpu_smp\nTEST_RESULT|cpu_smp|UNKNOWN|done\n",
            "TEST_BEGIN|cpu_smp\nTEST_RESULT|cpu_smp\n",
        )
        for transcript in bad_transcripts:
            serial.write_text(transcript, encoding="utf-8")
            with self.subTest(transcript=transcript), self.assertRaises(runtime.SuiteError):
                runtime.parse_serial(serial, logs)
        self.assertFalse((self.base / "escape.serial.log").exists())

    def test_serial_parser_accepts_only_known_complete_test_ids(self):
        logs = self.base / "logs"
        logs.mkdir()
        serial = self.base / "serial.log"
        serial.write_text(
            "TEST_BEGIN|cpu_smp\nCPU info\nTEST_RESULT|cpu_smp|PASS|completed\n"
            "QEMU_RUNTIME_SUITE_COMPLETE|0\n",
            encoding="utf-8",
        )
        results, complete = runtime.parse_serial(serial, logs)
        self.assertEqual(results["cpu_smp"], ("PASS", "completed"))
        self.assertTrue(complete)
        self.assertIn("CPU info", (logs / "cpu_smp.serial.log").read_text())

    def test_filesystem_cleanup_failure_marks_test_failed(self):
        mounts = self.base / "mounts"
        mounts.write_text(
            "/dev/vda /mnt/aero-test-ext2 ext2 rw,relatime 0 0\n",
            encoding="utf-8",
        )
        fake_umount = self.base / "fake-umount"
        fake_umount.write_text(
            """#!/bin/sh
case "$UMOUNT_MODE" in
    fail) exit 1 ;;
    no-op) exit 0 ;;
    success) : > "$AERO_TEST_PROC_MOUNTS" ;;
esac
""",
            encoding="utf-8",
        )
        fake_umount.chmod(0o755)
        logs = self.base / "logs"
        command = (
            '. "$1"; fake_test() { return 0; }; '
            "run_test storage_ext2 fake_test"
        )

        for mode, expected_status in (
            ("fail", "FAIL"),
            ("no-op", "FAIL"),
            ("success", "PASS"),
        ):
            with self.subTest(mode=mode):
                mounts.write_text(
                    "/dev/vda /mnt/aero-test-ext2 ext2 rw,relatime 0 0\n",
                    encoding="utf-8",
                )
                environment = {
                    key: value
                    for key, value in os.environ.items()
                    if not key.startswith("AERO_QEMU_")
                }
                environment.update(
                    {
                        "AERO_QEMU_RUNTIME_LIBRARY_ONLY": "1",
                        "AERO_QEMU_PROC_MOUNTS": str(mounts),
                        "AERO_QEMU_UMOUNT_BIN": str(fake_umount),
                        "AERO_QEMU_RUNTIME_LOG_DIR": str(logs),
                        "AERO_TEST_PROC_MOUNTS": str(mounts),
                        "UMOUNT_MODE": mode,
                    }
                )
                result = subprocess.run(
                    ["sh", "-c", command, "sh", str(SCRIPTS / "qemu-runtime-tests.sh")],
                    capture_output=True,
                    text=True,
                    env=environment,
                    check=False,
                )
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertIn(
                    f"TEST_RESULT|storage_ext2|{expected_status}|",
                    result.stdout,
                )
                if mode != "success":
                    expected_error = (
                        "Could not unmount test mountpoint"
                        if mode == "fail"
                        else "remains mounted after umount"
                    )
                    self.assertIn(
                        expected_error,
                        (logs / "storage_ext2.log").read_text(),
                    )

    def test_runtime_suite_records_failure_and_continues_to_next_test(self):
        logs = self.base / "isolated-test-logs"
        environment = dict(os.environ)
        environment.update(
            {
                "AERO_QEMU_RUNTIME_LIBRARY_ONLY": "1",
                "AERO_QEMU_RUNTIME_LOG_DIR": str(logs),
            }
        )
        command = (
            '. "$1"; '
            'failing_test() { echo "failure detail"; return 1; }; '
            'passing_test() { echo "success detail"; return 0; }; '
            "run_test cpu_smp failing_test; run_test memory passing_test"
        )
        result = subprocess.run(
            ["sh", "-c", command, "sh", str(SCRIPTS / "qemu-runtime-tests.sh")],
            capture_output=True,
            text=True,
            env=environment,
            check=False,
        )

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("TEST_RESULT|cpu_smp|FAIL|test command returned 1", result.stdout)
        self.assertIn("TEST_RESULT|memory|PASS|completed", result.stdout)
        self.assertIn("failure detail", (logs / "cpu_smp.log").read_text())
        self.assertIn("success detail", (logs / "memory.log").read_text())

    def test_cpu_smp_requires_identification_and_two_online_cpus(self):
        test_dir = self.base / "cpu-smp"
        test_dir.mkdir()
        cpuinfo_file = test_dir / "cpuinfo"
        online_file = test_dir / "online"

        def run_cpu_test(cpuinfo, online):
            cpuinfo_file.write_text(cpuinfo, encoding="utf-8")
            online_file.write_text(online, encoding="utf-8")
            environment = {
                key: value
                for key, value in os.environ.items()
                if not key.startswith("AERO_QEMU_")
            }
            environment.update(
                {
                    "AERO_QEMU_RUNTIME_LIBRARY_ONLY": "1",
                    "AERO_QEMU_RUNTIME_LOG_DIR": str(test_dir / "logs"),
                    "AERO_QEMU_CPUINFO_FILE": str(cpuinfo_file),
                    "AERO_QEMU_CPU_ONLINE_FILE": str(online_file),
                }
            )
            return subprocess.run(
                [
                    "sh",
                    "-c",
                    '. "$1"; test_cpu_smp',
                    "sh",
                    str(SCRIPTS / "qemu-runtime-tests.sh"),
                ],
                capture_output=True,
                text=True,
                env=environment,
                check=False,
            )

        two_cpu_info = (
            "processor : 0\nmodel name : Aero test CPU\n"
            "processor : 1\nmodel name : Aero test CPU\n"
        )
        valid = run_cpu_test(two_cpu_info, "0-1\n")
        self.assertEqual(valid.returncode, 0, valid.stdout + valid.stderr)

        missing_identity = run_cpu_test(
            "processor : 0\nprocessor : 1\n",
            "0-1\n",
        )
        self.assertNotEqual(missing_identity.returncode, 0)
        self.assertIn("CPU identification is unavailable", missing_identity.stdout)

        one_online = run_cpu_test(two_cpu_info, "0\n")
        self.assertNotEqual(one_online.returncode, 0)
        self.assertIn("Fewer than two CPUs are online", one_online.stdout)

        malformed_online = run_cpu_test(two_cpu_info, "0,invalid\n")
        self.assertNotEqual(malformed_online.returncode, 0)
        self.assertIn("Could not parse online CPU list", malformed_online.stdout)

    def test_btrfs_softdeps_are_loaded_by_modprobe_from_unloaded_state(self):
        test_dir = self.base / "btrfs-softdeps"
        test_dir.mkdir()
        softdep_file = test_dir / "modules.softdep"
        softdep_file.write_text(
            "softdep btrfs pre: blake2b-256\n"
            "softdep btrfs pre: sha256\n"
            "softdep btrfs pre: xxhash64\n"
            "softdep btrfs pre: crc32c\n",
            encoding="utf-8",
        )
        alias_file = test_dir / "modules.alias"
        alias_file.write_text(
            "alias blake2b-256 blake2b_generic\n"
            "alias xxhash64 xxhash_generic\n"
            "alias crc32c crc32c_cryptoapi\n",
            encoding="utf-8",
        )
        builtin_file = test_dir / "modules.builtin"
        builtin_file.write_text("kernel/crypto/sha256.ko\n", encoding="utf-8")
        modules_file = test_dir / "modules"
        btrfs_modules = (
            "btrfs",
            "xor",
            "zstd_compress",
            "raid6_pq",
            "blake2b_generic",
            "xxhash_generic",
            "crc32c_cryptoapi",
        )
        modules_file.write_text(
            "".join(f"{module} 0 0 - Live 0x0\n" for module in btrfs_modules),
            encoding="utf-8",
        )
        modules_at_load = test_dir / "modules-at-btrfs-load"
        calls = test_dir / "modprobe-calls"
        fake_modprobe = test_dir / "modprobe"
        fake_modprobe.write_text(
            """#!/bin/sh
printf '%s\\n' "$1" >> "$AERO_QEMU_MODPROBE_LOG"
case "$1" in
    btrfs)
        cp "$AERO_QEMU_PROC_MODULES_FILE" "$AERO_QEMU_MODULES_AT_BTRFS_LOAD"
        for module in btrfs xor zstd_compress raid6_pq blake2b_generic xxhash_generic crc32c_cryptoapi; do
            printf '%s 0 0 - Live 0x0\\n' "$module" >> "$AERO_QEMU_PROC_MODULES_FILE"
        done
        ;;
    xfs|f2fs)
        printf '%s 0 0 - Live 0x0\\n' "$1" >> "$AERO_QEMU_PROC_MODULES_FILE"
        ;;
    *) exit 1 ;;
esac
""",
            encoding="utf-8",
        )
        fake_modprobe.chmod(0o755)
        fake_rmmod = test_dir / "rmmod"
        fake_rmmod.write_text(
            """#!/bin/sh
awk -v module="$1" '$1 != module' "$AERO_QEMU_PROC_MODULES_FILE" > "$AERO_QEMU_PROC_MODULES_FILE.tmp" &&
    mv "$AERO_QEMU_PROC_MODULES_FILE.tmp" "$AERO_QEMU_PROC_MODULES_FILE"
""",
            encoding="utf-8",
        )
        fake_rmmod.chmod(0o755)
        environment = {
            key: value
            for key, value in os.environ.items()
            if not key.startswith("AERO_MODPROBE_")
        }
        environment.update(
            {
                "AERO_QEMU_RUNTIME_LIBRARY_ONLY": "1",
                "AERO_QEMU_RUNTIME_LOG_DIR": str(test_dir / "logs"),
                "AERO_QEMU_PROC_MODULES_FILE": str(modules_file),
                "AERO_QEMU_MODULES_SOFTDEP_FILE": str(softdep_file),
                "AERO_QEMU_MODULES_ALIAS_FILE": str(alias_file),
                "AERO_QEMU_MODULES_BUILTIN_FILE": str(builtin_file),
                "AERO_QEMU_MODPROBE_BIN": str(fake_modprobe),
                "AERO_QEMU_RMMOD_BIN": str(fake_rmmod),
                "AERO_QEMU_MODPROBE_LOG": str(calls),
                "AERO_QEMU_MODULES_AT_BTRFS_LOAD": str(modules_at_load),
            }
        )
        result = subprocess.run(
            [
                "sh",
                "-c",
                '. "$1"; test_module_dependencies',
                "sh",
                str(SCRIPTS / "qemu-runtime-tests.sh"),
            ],
            capture_output=True,
            text=True,
            env=environment,
            check=False,
        )

        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(modules_at_load.read_text(), "")
        self.assertEqual(calls.read_text().splitlines(), ["btrfs", "xfs", "f2fs"])
        self.assertEqual(modules_file.read_text(), "")
        self.assertIn("loaded from an unloaded state", result.stdout)

    def test_btrfs_softdep_or_alias_metadata_failure_prevents_modprobe(self):
        softdeps = (
            "softdep btrfs pre: blake2b-256\n"
            "softdep btrfs pre: sha256\n"
            "softdep btrfs pre: xxhash64\n"
        )
        aliases = (
            "alias blake2b-256 blake2b_generic\n"
            "alias xxhash64 xxhash_generic\n"
            "alias crc32c crc32c_cryptoapi\n"
        )
        cases = (
            (softdeps, aliases, "crc32c"),
            (
                softdeps + "softdep btrfs pre: crc32c\n",
                "alias blake2b-256 blake2b_generic\nalias crc32c crc32c_cryptoapi\n",
                "xxhash64",
            ),
        )
        for index, (softdep_data, alias_data, expected_error) in enumerate(cases):
            with self.subTest(expected_error=expected_error):
                test_dir = self.base / f"btrfs-metadata-{index}"
                test_dir.mkdir()
                softdep_file = test_dir / "modules.softdep"
                softdep_file.write_text(softdep_data, encoding="utf-8")
                alias_file = test_dir / "modules.alias"
                alias_file.write_text(alias_data, encoding="utf-8")
                builtin_file = test_dir / "modules.builtin"
                builtin_file.write_text("kernel/crypto/sha256.ko\n", encoding="utf-8")
                modules_file = test_dir / "modules"
                modules_file.write_text("", encoding="utf-8")
                calls = test_dir / "modprobe-calls"
                fake_modprobe = test_dir / "modprobe"
                fake_modprobe.write_text(
                    "#!/bin/sh\nprintf '%s\\n' \"$1\" >> \"$AERO_QEMU_MODPROBE_LOG\"\n",
                    encoding="utf-8",
                )
                fake_modprobe.chmod(0o755)
                fake_rmmod = test_dir / "rmmod"
                fake_rmmod.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
                fake_rmmod.chmod(0o755)
                environment = dict(os.environ)
                environment.update(
                    {
                        "AERO_QEMU_RUNTIME_LIBRARY_ONLY": "1",
                        "AERO_QEMU_RUNTIME_LOG_DIR": str(test_dir / "logs"),
                        "AERO_QEMU_PROC_MODULES_FILE": str(modules_file),
                        "AERO_QEMU_MODULES_SOFTDEP_FILE": str(softdep_file),
                        "AERO_QEMU_MODULES_ALIAS_FILE": str(alias_file),
                        "AERO_QEMU_MODULES_BUILTIN_FILE": str(builtin_file),
                        "AERO_QEMU_MODPROBE_BIN": str(fake_modprobe),
                        "AERO_QEMU_RMMOD_BIN": str(fake_rmmod),
                        "AERO_QEMU_MODPROBE_LOG": str(calls),
                    }
                )
                result = subprocess.run(
                    [
                        "sh",
                        "-c",
                        '. "$1"; test_module_dependencies',
                        "sh",
                        str(SCRIPTS / "qemu-runtime-tests.sh"),
                    ],
                    capture_output=True,
                    text=True,
                    env=environment,
                    check=False,
                )

                self.assertNotEqual(result.returncode, 0)
                self.assertIn(expected_error, result.stdout)
                self.assertFalse(calls.exists())
                self.assertEqual(modules_file.read_text(), "")

    def test_initramfs_modprobe_loads_softdeps_before_and_after_requested_module(self):
        test_dir = self.base / "modprobe-wrapper"
        modules_dir = test_dir / "modules"
        modules_dir.mkdir(parents=True)
        (modules_dir / "modules.softdep").write_text(
            "softdep btrfs pre: blake2b-256 sha256\n"
            "softdep btrfs pre: xxhash64 crc32c post: btrfs_post\n",
            encoding="utf-8",
        )
        fake_busybox = test_dir / "busybox"
        fake_busybox.write_text(
            '#!/bin/sh\nprintf "%s\\n" "$*" >> "$AERO_MODPROBE_CALL_LOG"\n',
            encoding="utf-8",
        )
        fake_busybox.chmod(0o755)
        calls = test_dir / "calls"
        environment = dict(os.environ)
        environment.update(
            {
                "AERO_MODPROBE_BUSYBOX": str(fake_busybox),
                "AERO_MODPROBE_MODULES_DIR": str(modules_dir),
                "AERO_MODPROBE_CALL_LOG": str(calls),
                "AERO_MODPROBE_SOFTDEP_CHAIN": "|parent|",
                "AERO_MODPROBE_SOFTDEP_DEPTH": "0",
            }
        )

        result = subprocess.run(
            ["sh", str(ROOT / "rootfs/sbin/modprobe"), "-q", "btrfs"],
            capture_output=True,
            text=True,
            env=environment,
            check=False,
        )

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(
            calls.read_text(encoding="utf-8").splitlines(),
            [
                "modprobe blake2b-256",
                "modprobe sha256",
                "modprobe xxhash64",
                "modprobe crc32c",
                "modprobe -q btrfs",
                "modprobe btrfs_post",
            ],
        )

    def test_initramfs_modprobe_rejects_malformed_softdep_names(self):
        test_dir = self.base / "modprobe-invalid-softdep"
        modules_dir = test_dir / "modules"
        modules_dir.mkdir(parents=True)
        (modules_dir / "modules.softdep").write_text(
            "softdep btrfs pre: ../outside\n",
            encoding="utf-8",
        )
        fake_busybox = test_dir / "busybox"
        fake_busybox.write_text(
            '#!/bin/sh\nprintf "%s\\n" "$*" >> "$AERO_MODPROBE_CALL_LOG"\n',
            encoding="utf-8",
        )
        fake_busybox.chmod(0o755)
        calls = test_dir / "calls"
        environment = dict(os.environ)
        environment.update(
            {
                "AERO_MODPROBE_BUSYBOX": str(fake_busybox),
                "AERO_MODPROBE_MODULES_DIR": str(modules_dir),
                "AERO_MODPROBE_CALL_LOG": str(calls),
            }
        )

        result = subprocess.run(
            ["sh", str(ROOT / "rootfs/sbin/modprobe"), "btrfs"],
            capture_output=True,
            text=True,
            env=environment,
            check=False,
        )

        self.assertNotEqual(result.returncode, 0)
        self.assertIn("invalid softdep module name", result.stderr)
        self.assertFalse(calls.exists())

    def test_initramfs_modprobe_supports_untagged_linux_softdep_entries(self):
        test_dir = self.base / "modprobe-compatible-softdeps"
        modules_dir = test_dir / "modules"
        modules_dir.mkdir(parents=True)
        (modules_dir / "modules.softdep").write_text(
            "softdep cifs gcm\n"
            "softdep intel_lpss pre: platform:idma64\n",
            encoding="utf-8",
        )
        fake_busybox = test_dir / "busybox"
        fake_busybox.write_text(
            '#!/bin/sh\nprintf "%s\\n" "$*" >> "$AERO_MODPROBE_CALL_LOG"\n',
            encoding="utf-8",
        )
        fake_busybox.chmod(0o755)
        calls = test_dir / "calls"
        environment = {
            key: value
            for key, value in os.environ.items()
            if not key.startswith("AERO_MODPROBE_")
        }
        environment.update(
            {
                "AERO_MODPROBE_BUSYBOX": str(fake_busybox),
                "AERO_MODPROBE_MODULES_DIR": str(modules_dir),
                "AERO_MODPROBE_CALL_LOG": str(calls),
            }
        )

        for module in ("cifs", "intel_lpss"):
            result = subprocess.run(
                ["sh", str(ROOT / "rootfs/sbin/modprobe"), module],
                capture_output=True,
                text=True,
                env=environment,
                check=False,
            )
            self.assertEqual(result.returncode, 0, result.stderr)

        self.assertEqual(
            calls.read_text(encoding="utf-8").splitlines(),
            [
                "modprobe gcm",
                "modprobe cifs",
                "modprobe platform:idma64",
                "modprobe intel_lpss",
            ],
        )

    def test_initramfs_modprobe_recurses_and_stops_softdep_cycles(self):
        test_dir = self.base / "modprobe-recursive-softdeps"
        modules_dir = test_dir / "modules"
        modules_dir.mkdir(parents=True)
        (modules_dir / "modules.softdep").write_text(
            "softdep btrfs pre: blake2b-256\n"
            "softdep blake2b-256 pre: sha256\n"
            "softdep sha256 pre: blake2b-256\n",
            encoding="utf-8",
        )
        fake_busybox = test_dir / "busybox"
        fake_busybox.write_text(
            '#!/bin/sh\nprintf "%s\\n" "$*" >> "$AERO_MODPROBE_CALL_LOG"\n',
            encoding="utf-8",
        )
        fake_busybox.chmod(0o755)
        calls = test_dir / "calls"
        environment = dict(os.environ)
        environment.update(
            {
                "AERO_MODPROBE_BUSYBOX": str(fake_busybox),
                "AERO_MODPROBE_MODULES_DIR": str(modules_dir),
                "AERO_MODPROBE_CALL_LOG": str(calls),
            }
        )

        result = subprocess.run(
            ["sh", str(ROOT / "rootfs/sbin/modprobe"), "btrfs"],
            capture_output=True,
            text=True,
            env=environment,
            check=False,
            timeout=3,
        )

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(
            calls.read_text(encoding="utf-8").splitlines(),
            [
                "modprobe blake2b-256",
                "modprobe sha256",
                "modprobe blake2b-256",
                "modprobe btrfs",
            ],
        )

    def test_artifact_validation_checks_checksum_of_unread_members(self):
        archive_path = self._checksum_archive(
            [("./validation/unused-file.txt", b"corrupted contents")],
            (
                f"{hashlib.sha256(b'original contents').hexdigest()}  "
                "./validation/unused-file.txt\n"
            ).encode(),
        )
        with tarfile.open(archive_path) as archive:
            with self.assertRaisesRegex(runtime.SuiteError, "SHA-256 mismatch"):
                runtime.validate_artifact_archive(archive)

    def test_artifact_validation_rejects_checksum_manifest_and_path_errors(self):
        cases = (
            (
                [("./validation/file.txt", b"file")],
                b"",
                "coverage mismatch",
            ),
            (
                [("./validation/file.txt", b"file")],
                (
                    f"{hashlib.sha256(b'file').hexdigest()}  "
                    "./validation/file.txt\n"
                    f"{'0' * 64}  ./unlisted.txt\n"
                ).encode(),
                "coverage mismatch",
            ),
            (
                [("./validation/file.txt", b"file")],
                (
                    f"{hashlib.sha256(b'file').hexdigest()}  "
                    "./validation/file.txt\n"
                    f"{hashlib.sha256(b'file').hexdigest()}  "
                    "./validation/file.txt\n"
                ).encode(),
                "duplicate SHA256SUMS path",
            ),
            (
                [
                    ("./validation/duplicate.txt", b"one"),
                    ("./validation/duplicate.txt", b"two"),
                ],
                b"",
                "duplicate artifact archive path",
            ),
            (
                [("../escape.txt", b"unsafe")],
                b"",
                "unsafe archive path",
            ),
        )
        for index, (members, manifest_data, expected_error) in enumerate(cases):
            archive_path = self.base / f"invalid-artifact-{index}.tar"
            if manifest_data is None:
                manifest_data = b""
            with tarfile.open(archive_path, "w") as archive:
                for path, data in members:
                    info = tarfile.TarInfo(path)
                    info.size = len(data)
                    archive.addfile(info, io.BytesIO(data))
                info = tarfile.TarInfo("./SHA256SUMS")
                info.size = len(manifest_data)
                archive.addfile(info, io.BytesIO(manifest_data))
            with tarfile.open(archive_path) as archive:
                with self.subTest(expected_error=expected_error), self.assertRaisesRegex(
                    runtime.SuiteError, expected_error
                ):
                    runtime.validate_artifact_archive(archive)

    def test_concurrent_runs_get_unique_non_reused_directories(self):
        root = self.base / "runs"
        with ThreadPoolExecutor(max_workers=12) as executor:
            directories = list(executor.map(lambda _: runtime.create_run_directory(root), range(12)))
        self.assertEqual(len(set(directories)), 12)
        for directory in directories:
            self.assertEqual(list(directory.iterdir()), [])


if __name__ == "__main__":
    unittest.main()
