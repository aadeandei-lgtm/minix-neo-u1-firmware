#!/usr/bin/env python3
"""Install the running Armbian system onto the eMMC of an Amlogic GXBB box
(Minix NEO U1 / S905) WITHOUT writing any MBR/GPT.

Why: GXBB keeps BL2/FIP/BL33 in the eMMC user area starting at sector 0, so any
partition table write destroys the bootloader (brick).  Instead we keep the
Amlogic layout intact and expose partitions through the kernel cmdline
(`blkdevparts=`), then point the stock U-Boot env at raw kernel blobs.

Layout (identical to the one proven on hardware):
    0   - 4M    bootloader (BL2/FIP/BL33)      never written
    36M - 100M  Amlogic reserved / EPT (MPT)   never written
    108M- 628M  stage   raw zImage/uInitrd/dtb (read by legacy U-Boot)
    628M- 636M  env     U-Boot env, CRC32 over bytes 4..65536
    636M- 644M  env2    mirror (left untouched)
    644M- end   rootfs  ext4, the new root

Usage (run on the box, booted from USB/SD):
    install-emmc-gxbb.py --check     # read-only: parse env, show the plan
    install-emmc-gxbb.py --yes       # do it (irreversible for the eMMC content)

Refuses to run when the root filesystem already lives on the eMMC.
"""
import hashlib
import os
import re
import shutil
import subprocess
import sys
import zlib

DEV = "/dev/mmcblk2"
P_ENV = "/dev/mmcblk2p4"
P_ROOTFS = "/dev/mmcblk2p6"
ENV_SIZE = 65536
BACKUP_DIR = "/root/emmc-backup"
MNT = "/mnt/emmc-root"
DTB = "/boot/dtb/amlogic/meson-gxbb-minix-neo-u1.dtb"
STAGE_START_MIB = 108
BLKDEVPARTS = (
    "mmcblk2:4M(bootloader),64M@36M(reserved),520M@108M(stage),"
    "8M@628M(env),8M@636M(env2),-@644M(rootfs)"
)
# Blobs whose start is aligned up to a 4 KiB boundary (8 x 512 B blocks).
# The hardware-proven env reads dtb at 0x52fd8 = block 339928, which is
# 8-aligned; zImage/uInitrd sit back-to-back exactly as in that env.
ALIGN_TO_4K = {"dtb"}

# Regions that must stay byte-identical.
PROTECTED = [
    ("head4M", 0, 4 * 1024 * 1024),
    ("reserved36", 36 * 1024 * 1024, 64 * 1024 * 1024),
]


class Fail(Exception):
    pass


def run(cmd, check=True, capture=False):
    res = subprocess.run(cmd, shell=isinstance(cmd, str),
                         capture_output=capture, text=True)
    if check and res.returncode != 0:
        raise Fail("command failed (%d): %s\n%s" %
                   (res.returncode, cmd, (res.stderr or "") if capture else ""))
    return res


def sh_out(cmd):
    return run(cmd, capture=True).stdout.strip()


def sha256_file(path, offset=None, length=None):
    h = hashlib.sha256()
    if offset is None:
        with open(path, "rb") as f:
            for chunk in iter(lambda: f.read(1 << 20), b""):
                h.update(chunk)
        return h.hexdigest()
    with open(path, "rb") as f:
        f.seek(offset)
        left = length
        while left > 0:
            b = f.read(min(1 << 20, left))
            if not b:
                break
            h.update(b)
            left -= len(b)
    return h.hexdigest()


def root_source():
    return sh_out("findmnt -n -o SOURCE /")


def preflight():
    if os.geteuid() != 0:
        raise Fail("harus root")
    if P_ROOTFS in root_source():
        raise Fail("sistem sedang boot dari eMMC (%s) - jalankan dari USB/SD" % root_source())
    for p in (DEV, P_ENV, P_ROOTFS):
        if not os.path.exists(p):
            raise Fail("perangkat %s tidak ada - apakah blkdevparts aktif di cmdline?" % p)
    for f in ("/boot/zImage", "/boot/uInitrd", DTB):
        if not os.path.exists(f):
            raise Fail("file boot hilang: %s" % f)
    with open("/proc/cmdline") as fh:
        if "blkdevparts=" not in fh.read():
            raise Fail("cmdline tidak memuat blkdevparts= (image salah / uEnv.txt salah)")
    if shutil.which("mkfs.ext4") is None or shutil.which("rsync") is None:
        raise Fail("mkfs.ext4 / rsync tidak tersedia")


def backup_critical():
    os.makedirs(BACKUP_DIR, exist_ok=True)
    out = {}
    for name, off, length in PROTECTED:
        h = sha256_file(DEV, off, length)
        dst = os.path.join(BACKUP_DIR, name + ".bin")
        if not os.path.exists(dst):
            run("dd if=%s of=%s bs=1M skip=%d count=%d conv=fsync status=none"
                % (DEV, dst, off // (1 << 20), length // (1 << 20)))
        else:
            if sha256_file(dst) != h:
                raise Fail("backup lama %s tidak cocok dengan isi eMMC" % dst)
        out[name] = h
    env_dst = os.path.join(BACKUP_DIR, "env_before_emmc_boot.bin")
    with open(P_ENV, "rb") as f:
        area = f.read(ENV_SIZE)
    if not os.path.exists(env_dst):
        with open(env_dst, "wb") as f:
            f.write(area)
    return out, area


def parse_env(area):
    crc_stored = int.from_bytes(area[0:4], "little")
    payload = area[4:]
    end = payload.find(b"\x00\x00")
    body = payload[:end] if end >= 0 else payload
    entries = []
    for chunk in body.split(b"\x00"):
        if not chunk:
            continue
        k, _, v = chunk.partition(b"=")
        entries.append([k.decode("utf-8", "replace"), v.decode("utf-8", "replace")])
    return crc_stored, entries


def serialize_env(entries):
    body = b"\x00".join((k + "=" + v).encode("utf-8") for k, v in entries) + b"\x00\x00"
    if len(body) + 4 > ENV_SIZE:
        raise Fail("env terlalu besar (%d byte)" % (len(body) + 4))
    area = bytearray(ENV_SIZE)
    area[4:4 + len(body)] = body
    crc = zlib.crc32(bytes(area[4:])) & 0xFFFFFFFF
    area[0:4] = crc.to_bytes(4, "little")
    return bytes(area), crc


BLOBS = (
    ("zImage", "/boot/zImage"),
    ("uInitrd", "/boot/uInitrd"),
    ("dtb", DTB),
)


def plan_stage(blobs=None):
    """Return (blobs, layout) with 512-byte block numbers derived from file sizes."""
    blobs = list(blobs or BLOBS)
    blk = STAGE_START_MIB * (1 << 20) // 512
    layout = []
    for name, path in blobs:
        if name in ALIGN_TO_4K:
            blk = (blk + 7) // 8 * 8
        size = os.path.getsize(path)
        cnt = (size + 511) // 512
        layout.append({"name": name, "path": path, "size": size,
                       "blk": blk, "cnt": cnt})
        blk += cnt
    return blobs, layout


def command_for(layout, uuid):
    bootargs = (
        "root=UUID=%s rootflags=data=writeback rw rootwait rootfstype=ext4 "
        "console=ttyAML0,115200n8 console=tty0 no_console_suspend consoleblank=0 "
        "fsck.fix=yes fsck.repair=yes net.ifnames=0 max_loop=128 "
        "cgroup_enable=cpuset cgroup_memory=1 cgroup_enable=memory swapaccount=1 "
        "video=HDMI-A-1:1920x1080@60e plymouth.enable=0 "
        "blkdevparts=%s" % (uuid, BLKDEVPARTS)
    )
    parts = ["mmc dev 1"]
    addr = ["0x11000000", "0x15000000", "0x1000000"]
    for item, a in zip(layout, addr):
        parts.append("mmc read %s 0x%x 0x%x" % (a, item["blk"], item["cnt"]))
    parts.append('setenv bootargs "%s"' % bootargs)
    parts.append("booti 0x11000000 0x15000000 0x1000000")
    return "; ".join(parts), bootargs


def check_mode(area):
    crc_stored, entries = parse_env(area)
    crc_calc = zlib.crc32(area[4:]) & 0xFFFFFFFF
    rt, _ = serialize_env(entries)
    _, layout = plan_stage()
    print("env: crc stored=%08x calc=%08x match=%s vars=%d roundtrip=%s"
          % (crc_stored, crc_calc, crc_stored == crc_calc, len(entries), rt == area))
    d = dict(entries)
    print("env: start_emmc_autoscript = %s" % d.get("start_emmc_autoscript", "<absent>")[:160])
    print("env: start_usb_autoscript  = %s" % d.get("start_usb_autoscript", "<absent>")[:120])
    print("stage layout:")
    for it in layout:
        print("  %-8s %10d B  blk=0x%x cnt=0x%x" % (it["name"], it["size"], it["blk"], it["cnt"]))
    print("rootfs: %s (label/UUID akan dibaca dari blkid)" % P_ROOTFS)
    print("blkid p6: %s" % sh_out("blkid %s" % P_ROOTFS))
    for name, off, length in PROTECTED:
        print("protected %-10s @%4dM  sha256=%s" % (name, off // (1 << 20),
                                                    sha256_file(DEV, off, length)[:16]))


def write_stage(layout):
    for it in layout:
        print("  menulis %-8s -> blk 0x%x (%d blok)" % (it["name"], it["blk"], it["cnt"]))
        run(["dd", "if=" + it["path"], "of=" + DEV, "bs=512",
             "seek=%d" % it["blk"], "count=%d" % it["cnt"],
             "conv=fsync", "status=none"])
    for it in layout:
        want = sha256_file(it["path"])
        got = sha256_file(DEV, it["blk"] * 512, it["size"])
        if got != want:
            raise Fail("verifikasi stage %s gagal: %s != %s" % (it["name"], got, want))
        print("  OK %-8s sha256=%s" % (it["name"], got[:16]))


FSTAB_ROOT = ("UUID=%s\t/\text4\t"
              "defaults,noatime,nodiratime,errors=remount-ro,commit=120\t0\t1")


def rewrite_fstab(text, uuid):
    """Root = eMMC UUID, drop the BOOT partition line (/boot is a plain dir)."""
    out = []
    for ln in text.splitlines():
        f = ln.split()
        if not f or f[0].startswith("#"):
            out.append(ln)
            continue
        if f[0] == "LABEL=BOOT":
            continue
        if len(f) > 1 and f[1] == "/":
            ln = FSTAB_ROOT % uuid
        out.append(ln)
    return "\n".join(out) + "\n"


def rewrite_boot_cfg(text, uuid):
    """Point every root=UUID=... at the eMMC filesystem."""
    return re.sub(r"root=UUID=[0-9a-fA-F-]+", "root=UUID=" + uuid, text)


def write_rootfs():
    print("  mkfs.ext4 %s" % P_ROOTFS)
    run(["mkfs.ext4", "-F", "-L", "ROOTFS_EMMC", "-m", "1", P_ROOTFS],
        capture=True)
    uuid = sh_out("blkid -o value -s UUID %s" % P_ROOTFS)
    if not uuid:
        raise Fail("gagal membaca UUID %s setelah mkfs" % P_ROOTFS)
    os.makedirs(MNT, exist_ok=True)
    run(["mount", P_ROOTFS, MNT])
    try:
        run("rsync -aHAXx --numeric-ids --info=progress2 "
            "--exclude=/proc/* --exclude=/sys/* --exclude=/dev/* --exclude=/run/* "
            "--exclude=/tmp/* --exclude=/mnt/* --exclude=/media/* --exclude=/lost+found "
            "--exclude=/boot/* --exclude=/var/log/* --exclude=/var/log.hdd/* "
            "/ %s/" % MNT)
        run("rsync -a --numeric-ids /boot/ %s/boot/" % MNT)
        # fstab: root = eMMC, /boot is a plain directory (no vfat partition)
        fstab = os.path.join(MNT, "etc/fstab")
        with open(fstab) as f:
            ftxt = f.read()
        with open(fstab, "w") as f:
            f.write(rewrite_fstab(ftxt, uuid))
        # ophub metadata
        rel = os.path.join(MNT, "etc/ophub-release")
        if os.path.exists(rel):
            txt = open(rel).read().replace("DISK_TYPE='usb'", "DISK_TYPE='emmc'")
            open(rel, "w").write(txt)
        # boot config inside the rootfs must point at the eMMC UUID
        for rel in ("boot/uEnv.txt", "boot/extlinux/extlinux.conf"):
            p = os.path.join(MNT, rel)
            if not os.path.exists(p):
                continue
            with open(p) as f:
                t = f.read()
            with open(p, "w") as f:
                f.write(rewrite_boot_cfg(t, uuid))
        # the enablement of zram/ramlog lived only in the USB root
        wants = os.path.join(MNT, "etc/systemd/system/sysinit.target.wants")
        os.makedirs(wants, exist_ok=True)
        for unit in ("armbian-zram-config.service", "armbian-ramlog.service"):
            src = "/usr/lib/systemd/system/" + unit
            if os.path.exists(os.path.join(MNT, src.lstrip("/"))):
                link = os.path.join(wants, unit)
                if not os.path.exists(link):
                    os.symlink(src, link)
        run("sync")
    finally:
        run(["umount", MNT], check=False)
    return uuid


def patch_env(area, uuid, layout):
    new_cmd, bootargs = command_for(layout, uuid)
    crc_stored, entries = parse_env(area)
    if crc_stored != (zlib.crc32(area[4:]) & 0xFFFFFFFF):
        raise Fail("CRC env yang ada tidak valid - menolak menulis")
    rt, _ = serialize_env(entries)
    if rt != area:
        raise Fail("format env tidak roundtrip-identik - menolak menulis")
    replaced = False
    for e in entries:
        if e[0] == "start_emmc_autoscript":
            e[1] = new_cmd
            replaced = True
    if not replaced:
        entries.append(["start_emmc_autoscript", new_cmd])
    new_area, new_crc = serialize_env(entries)
    with open(P_ENV, "wb") as f:
        f.write(new_area)
        f.flush()
        os.fsync(f.fileno())
    back = open(P_ENV, "rb").read(ENV_SIZE)
    if back != new_area:
        raise Fail("readback env tidak identik")
    crc2, _ = parse_env(back)
    if crc2 != new_crc:
        raise Fail("CRC env hasil tulis tidak cocok")
    print("  env baru crc=%08x (%d byte) - verified readback" % (new_crc, len(new_cmd)))
    return new_cmd, bootargs


def main():
    args = sys.argv[1:]
    check = "--check" in args
    do_it = "--yes" in args
    if not check and not do_it:
        print(__doc__)
        print("Gunakan --check (read-only) atau --yes (tulis ke eMMC).")
        return 2

    preflight()
    prot, area = backup_critical()
    if check:
        check_mode(area)
        print("protected sha256:")
        for k, v in prot.items():
            print("  %-10s %s" % (k, v))
        print("CHECK OK (tidak ada yang ditulis)")
        return 0

    if not os.path.exists(P_ROOTFS):
        raise Fail("p6 tidak ada")
    print("[1/5] stage: kernel/initrd/dtb ke 108M")
    _, layout = plan_stage()
    write_stage(layout)
    print("[2/5] rootfs: mkfs + rsync ke p6")
    uuid = write_rootfs()
    print("[3/5] rootfs UUID=%s" % uuid)
    print("[4/5] env: start_emmc_autoscript")
    new_cmd, bootargs = patch_env(area, uuid, layout)
    print("[5/5] verifikasi area kritis")
    for name, off, length in PROTECTED:
        got = sha256_file(DEV, off, length)
        if got != prot[name]:
            raise Fail("area kritis %s berubah! %s != %s" % (name, got, prot[name]))
        print("  OK %-10s %s" % (name, got[:16]))
    print()
    print("SELESAI. Reboot box, lalu cabut USB/SD.")
    print("bootargs env: %s" % bootargs)
    print("backup: %s (head4M, reserved64M, env_before_emmc_boot.bin)" % BACKUP_DIR)
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Fail as exc:
        print("GAGAL: %s" % exc, file=sys.stderr)
        sys.exit(1)
