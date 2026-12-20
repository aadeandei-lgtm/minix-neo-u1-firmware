#!/usr/bin/env python3
"""Tes offline (tanpa box, tanpa device) untuk installer eMMC GXBB.

Jalankan:  python3 tests/test_offline.py
"""
import importlib.util
import os
import sys
import unittest
import zlib

HERE = os.path.dirname(os.path.abspath(__file__))
MOD_PATH = os.path.join(HERE, "..", "scripts", "install-emmc-gxbb.py")

spec = importlib.util.spec_from_file_location("install_emmc_gxbb", MOD_PATH)
mod = importlib.util.module_from_spec(spec)
spec.loader.exec_module(mod)


def make_env(pairs):
    body = b"\x00".join(("%s=%s" % kv).encode() for kv in pairs) + b"\x00\x00"
    area = bytearray(mod.ENV_SIZE)
    area[4:4 + len(body)] = body
    area[0:4] = (zlib.crc32(bytes(area[4:])) & 0xFFFFFFFF).to_bytes(4, "little")
    return bytes(area)


class EnvTest(unittest.TestCase):
    def test_roundtrip_identical(self):
        area = make_env([("bootcmd", "run start_autoscript"),
                         ("start_emmc_autoscript", "if fatload mmc 1 ...; fi;"),
                         ("mac", "A0:1E:0B:03:AC:E7")])
        crc, entries = mod.parse_env(area)
        self.assertEqual(crc, zlib.crc32(area[4:]) & 0xFFFFFFFF)
        self.assertEqual(dict(entries)["bootcmd"], "run start_autoscript")
        back, _ = mod.serialize_env(entries)
        self.assertEqual(back, area)

    def test_oversize_env_refused(self):
        big = [("k%03d" % i, "v" * 800) for i in range(100)]
        with self.assertRaises(mod.Fail):
            mod.serialize_env(big)


class BootCfgTest(unittest.TestCase):
    def test_command_for_uses_layout(self):
        layout = [
            {"name": "zImage", "blk": 221184, "cnt": 83537, "size": 42770944},
            {"name": "uInitrd", "blk": 304721, "cnt": 35205, "size": 18024896},
            {"name": "dtb", "blk": 339928, "cnt": 78, "size": 39906},
        ]
        cmd, bootargs = mod.command_for(layout, "caddbedc-a780-41bf-b196-69ed3e609558")
        self.assertIn("mmc read 0x11000000 0x36000 0x14651", cmd)
        self.assertIn("mmc read 0x15000000 0x4a651 0x8985", cmd)
        self.assertIn("mmc read 0x1000000 0x52fd8 0x4e", cmd)
        self.assertIn("booti 0x11000000 0x15000000 0x1000000", cmd)
        self.assertIn("root=UUID=caddbedc-a780-41bf-b196-69ed3e609558", bootargs)
        self.assertIn("blkdevparts=mmcblk2:4M(bootloader)", bootargs)

    def test_block_offsets_are_contiguous_and_aligned(self):
        """Block numbers must match the env proven on hardware (0x36000/0x4a651/0x52fd8)."""
        import tempfile
        with tempfile.TemporaryDirectory() as td:
            sizes = [("zImage", 42770944), ("uInitrd", 18024896), ("dtb", 39906)]
            blobs = []
            for name, size in sizes:
                f = os.path.join(td, name)
                with open(f, "wb") as fh:
                    fh.truncate(size)
                blobs.append((name, f))
            _, layout = mod.plan_stage(blobs)
        self.assertEqual(layout[0]["blk"], 0x36000)
        self.assertEqual(layout[0]["cnt"], 0x14651)
        self.assertEqual(layout[1]["blk"], 0x4a651)
        self.assertEqual(layout[1]["cnt"], 0x8985)
        self.assertEqual(layout[2]["blk"], 0x52fd8)      # 4 KiB aligned
        self.assertEqual(layout[2]["cnt"], 0x4e)
        self.assertEqual(layout[2]["blk"] * 512, 174043136)
        self.assertEqual(layout[2]["blk"] % 8, 0)

    def test_stage_fits_inside_partition(self):
        end = 221184 + 83537 + 35205 + 78
        self.assertLess(end * 512, 628 * 1024 * 1024)


class FstabTest(unittest.TestCase):
    ORIG = (
        "UUID=0c8452d9-9656-4dac-8a89-298c960a495d\t/\text4\tdefaults\t0\t1\n"
        "LABEL=BOOT      /boot    vfat     defaults    0 2\n"
        "tmpfs           /tmp     tmpfs    defaults,nosuid 0 0\n"
    )

    def test_root_uuid_replaced_and_boot_dropped(self):
        out = mod.rewrite_fstab(self.ORIG, "11111111-2222-3333-4444-555555555555")
        self.assertIn("UUID=11111111-2222-3333-4444-555555555555\t/\text4", out)
        self.assertNotIn("0c8452d9", out)
        self.assertNotIn("LABEL=BOOT", out)
        self.assertIn("tmpfs           /tmp", out)

    def test_boot_cfg_root_uuid(self):
        txt = "APPEND=root=UUID=caddbedc-a780-41bf-b196-69ed3e609558 rw blkdevparts=mmcblk2:4M(bootloader)"
        out = mod.rewrite_boot_cfg(txt, "aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee")
        self.assertIn("root=UUID=aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee", out)
        self.assertIn("blkdevparts=mmcblk2:4M(bootloader)", out)
        self.assertNotIn("caddbedc", out)


if __name__ == "__main__":
    unittest.main(verbosity=2)
