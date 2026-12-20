# Install Armbian ke eMMC di Amlogic GXBB (S905) tanpa MBR/GPT

Berlaku untuk: Minix NEO U1, S905 (GXBB) generasi BL2 2016.
Diuji di: Armbian 27.02.0 trixie, kernel 6.12.122-ophub, 14,6 GiB eMMC `AGND3R`.

## 1. Masalahnya

GXBB menaruh bootloader (BL2 / FIP / BL33) di **area user eMMC mulai sektor 0**:

- sektor 0 berisi header `@AML` di `0x10`, digest SHA-256 di `0x50–0x70`,
  area tabel MBR (`0x1BE–0x1FE`) semuanya nol, signature `0x510 = 0x0000`
- `mmcblk2boot0` dan `mmcblk2boot1` salinan identik dari isi yang sama

Menulis MBR atau GPT berarti menimpa sektor 0 → bootloader hilang → kotak berhenti
di BL1 (brick). Ini bukan bug distro: GXL (S905X) ke atas sudah memindahkan
bootloader sehingga MBR aman; GXBB tidak.

Konsekuensinya `armbian-install` tidak bisa dipakai:

1. `armbian-install:157` memfilter model dengan `grep -E "^[0-9]{1,3}:.*${FAMILY}"`,
   sedangkan baris GXBB di `/etc/model_database.conf` ber-ID `a01/a02/a03` → 0 match →
   keluar dengan pesan menyesatkan `The [ s905 ] series do not support writing to eMMC.`
2. Jika filter itu diperbaiki, `'boxid' -eq "0"` (baris 239 dan 6 `elif`) bernilai benar
   untuk ID non-numerik `a01`, sehingga alurnya masuk ke mode custom.
3. Terakhir, cabang partisi defaultnya menempatkan partisi 2 di 1350 MiB dan menaruh
   `env` U-Boot (628–636 MiB) di dalam area yang ditimpa.

## 2. Solusi: partisi dari cmdline

Kernel di image ini punya `CONFIG_CMDLINE_PARTITION=y` dan parser `blkdevparts=`.
Jadi partisi bisa didefinisikan tanpa menulis tabel partisi apa pun:

```
blkdevparts=mmcblk2:4M(bootloader),64M@36M(reserved),520M@108M(stage),8M@628M(env),8M@636M(env2),-@644M(rootfs)
```

| Region | Offset | Isi | Disentuh? |
|---|---|---|---|
| bootloader | 0–4 M | BL2/FIP/BL33 + header `@AML` | **tidak** |
| reserved | 36–100 M | EPT Amlogic (`MPT` @36 M) + DTB cadangan | **tidak** |
| stage | 108–628 M | zImage + uInitrd + dtb, ditulis mentah per blok 512 B | ya |
| env | 628–636 M | env U-Boot (CRC32 LE atas byte 4..65536) | ya, terverifikasi |
| env2 | 636–644 M | salinan env kedua | tidak |
| rootfs | 644 M–end | ext4 root baru (13,9 GiB) | ya |

Hasil di dmesg:

```
mmcblk2: p1(bootloader) p2(reserved) p3(stage) p4(env) p5(env2) p6(rootfs)
```

## 3. Boot: U-Boot legacy membaca blob mentah

U-Boot 2015.01 di GXBB bisa `mmc read` + `booti`, tetapi tidak bisa me-mount FAT di
dalam offset (tidak ada partisi). Karena itu kernel/initrd/dtb ditaruh mentah di
partisi `stage` dan `.ini`/env diarahkan ke blok 512 B-nya:

```
mmc dev 1
mmc read 0x11000000 <blk zImage> <cnt>
mmc read 0x15000000 <blk uInitrd> <cnt>
mmc read 0x1000000  <blk dtb>    <cnt>
setenv bootargs "root=UUID=<uuid> ... blkdevparts=..."
booti 0x11000000 0x15000000 0x1000000
```

Perintah itu disimpan di variabel env `start_emmc_autoscript` (menggantikan
`if fatload mmc 1 ... emmc_autoscript`). `bootcmd` tetap
`run start_autoscript; run storeboot`, dan `start_autoscript` mencoba mmc → usb → emmc,
jadi USB tetap berfungsi sebagai jalur cadangan selama `uEnv.txt` di stick ada.

**Offset blok dihitung dari ukuran file, bukan ditulis tangan.** Installer memanggil
`plan_stage()` sehingga ukuran zImage/uInitrd yang berubah antar build tetap cocok.
Offset dtb dibulatkan ke atas ke kelipatan 512 B (72 blok = 36 864 B untuk 39 906 B
dtb tidak cukup; pakai `ceil(size/512)` = 78 blok).

Catatan: `mmc read` U-Boot di sini memakai alamat absolut partisi user — blok stage
dimulai di `108 MiB / 512 = 221184` (`0x36000`).

## 4. Env U-Boot: format dan CRC

Tidak perlu `fw_printenv`. Env adalah blob 64 KiB di 628 M:

- byte 0–3: CRC32 little-endian dari byte 4..65535
- byte 4..: record `nama=nilai` dipisah NUL, diakhiri `NUL NUL`
- sisanya nol

Installer mem-parse, mengubah hanya `start_emmc_autoscript`, serialize ulang, lalu
**memastikan roundtrip identik** sebelum menulis. Kalau format tidak roundtrip,
installer menolak menulis. Setelah menulis: baca balik, cocokkan byte dan CRC.

`start_usb_autoscript` dan `bootcmd` tidak diubah.

## 5. Kenapa eMMC-nya tidak rusak walau tanpa tabel partisi

Yang menulis ke eMMC hanya:

- `mkfs.ext4 /dev/mmcblk2p6` (mulai 644 MiB)
- `rsync` ke p6
- `dd` 3 blob ke p3 (108–628 MiB)
- `write` 64 KiB ke p4 (628 MiB)

Installer mem-hash `0–4 MiB` dan `36–100 MiB` **sebelum** dan **sesudah** pekerjaan
dan gagal keras kalau berubah.

## 6. Verifikasi setelah install

Di box (root sudah di eMMC):

```sh
findmnt -o SOURCE,FSTYPE /            # /dev/mmcblk2p6 ext4
grep -o 'blkdevparts=[^ ]*' /proc/cmdline
systemctl is-active armbian-zram-config armbian-ramlog
swapon --show
```

Di serial (115200 8N1) harus terlihat:

```
MMC read: dev # 1, block # 221184, count 83537 ... OK
Starting kernel ...
EXT4-fs (mmcblk2p6): mounted filesystem <uuid> r/w
armbian login:
```

## 7. Rollback dan risiko

- Area kritis yang di-backup: `/root/emmc-backup/{head4M.bin,reserved64M.bin,env_before_emmc_boot.bin}`
- Kembalikan env asli: `dd if=/root/emmc-backup/env_before_emmc_boot.bin of=/dev/mmcblk2p4 bs=64K conv=fsync`
  lalu `bootcmd` akan kembali mencari `emmc_autoscript` (FAT) — box tidak boot dari eMMC
  sampai `start_emmc_autoscript` dipulihkan.
- **Android/userdata lama di 644 MiB ke atas hilang** saat `mkfs.ext4` + rsync. Tidak ada
  dump penuh 14,6 GiB; kalau perlu, lakukan sebelum menjalankan installer.
- Regresi yang sudah pernah muncul dan cara memperbaikinya: rsync rootfs membawa
  `armbian-zram-config`/`armbian-ramlog` dalam keadaan `disabled`. Installer membuat
  symlink `sysinit.target.wants/` untuk keduanya karena enablement aslinya hanya ada di
  root USB.

## 8. Kenapa `u-boot.ext` harus hilang

Di U-Boot 2015.01 box ini, `s905_autoscript` memuat `u-boot.ext` lalu `go 0x1000000`;
log berhenti tepat setelah `## Starting application at 0x01000000 ...` tanpa byte
berikutnya. Menghapus file itu membuat skrip jatuh ke jalur `fatload ... uEnv.txt` →
`booti`, yang jalan. Workflow build menghapus `u-boot.ext`/`u-boot.emmc` dari partisi
boot, dan installer tidak memerlukannya.
