import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "lib"))

import build_runtime as runtime  # noqa: E402


class BuildRuntimeHelpersTest(unittest.TestCase):
    def test_normalize_member_strips_prefixes_and_rejects_traversal(self):
        self.assertEqual(runtime.normalize_member("./usr/bin/env"), "usr/bin/env")
        self.assertEqual(runtime.normalize_member("/opt/cc-haha//bin"), "opt/cc-haha/bin")
        self.assertIsNone(runtime.normalize_member("./"))
        with self.assertRaises(ValueError):
            runtime.normalize_member("../etc/passwd")
        with self.assertRaises(ValueError):
            runtime.normalize_member("usr/../../etc/passwd")

    def test_dependency_groups_parses_alternatives_and_constraints(self):
        groups = runtime.dependency_groups(
            "libc6 (>= 2.38), perl:any | libperl5.38t64 (>= 5.38), debconf-2.0"
        )
        self.assertEqual(
            groups,
            [["libc6"], ["perl", "libperl5.38t64"], ["debconf-2.0"]],
        )
        self.assertEqual(runtime.dependency_groups(""), [])

    def test_patch_dynstr_replaces_dependency_in_place(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "libproot.so"
            original = b"\x7fELF\x00libtalloc.so.2\x00libandroid-shmem.so\x00"
            path.write_bytes(original)
            runtime.patch_dynstr(path, "libtalloc.so.2", "libtalloc.so")
            patched = path.read_bytes()
            self.assertEqual(len(patched), len(original))
            self.assertIn(b"libtalloc.so\x00\x00", patched)
            self.assertNotIn(b"libtalloc.so.2", patched)
            with self.assertRaises(RuntimeError):
                runtime.patch_dynstr(path, "libtalloc.so.2", "libtalloc.so")

    def test_launch_template_serves_loopback_cc_haha_with_proot(self):
        launch = runtime.launch_template()
        argv = launch["argv"]
        self.assertEqual(argv[0], "{NATIVE_LIB_DIR}/libproot.so")
        self.assertIn("--kill-on-exit", argv)
        self.assertIn("--link2symlink", argv)
        self.assertIn("--rootfs={ROOTFS}", argv)
        self.assertIn("{GUEST_ENV}", argv)
        self.assertIn("/proc/self/fd:/dev/fd", argv)
        self.assertIn(
            "exec /usr/local/bin/bun /opt/cc-haha/bin/claude-haha "
            "server start --host 127.0.0.1 --port {PORT} --no-adapters",
            argv[-1],
        )
        self.assertIn("echo $$ > /tmp/cc-haha-server.pid", argv[-1])
        self.assertEqual(launch["env"]["PROOT_LOADER"], "{NATIVE_LIB_DIR}/libproot-loader.so")
        self.assertEqual(launch["env"]["PROOT_L2S_DIR"], "{ROOTFS}/root/.l2s")
        self.assertEqual(launch["env"]["LD_LIBRARY_PATH"], "{NATIVE_LIB_DIR}")

    def test_abi_table_covers_phone_and_emulator(self):
        self.assertEqual(runtime.ABIS["arm64-v8a"].termux, "aarch64")
        self.assertEqual(runtime.ABIS["arm64-v8a"].sharp_suffix, "linux-arm64")
        self.assertEqual(runtime.ABIS["x86_64"].termux, "x86_64")
        self.assertEqual(runtime.ABIS["x86_64"].sharp_suffix, "linux-x64")


if __name__ == "__main__":
    unittest.main()
