# Armbian untuk Minix NEO U1 (Amlogic S905 / GXBB)

Repo ini membangun image Armbian arm64 khusus **Minix NEO U1** lewat GitHub Actions,
dan menyertakan installer eMMC yang **tidak menulis MBR/GPT** — syarat mutlak untuk
keluarga GXBB (lihat [`docs/GXBB-EMMC.md`](docs/GXBB-EMMC.md)).

## Yang ditangani khusus untuk NEO U1

| Hal | Kenapa |
|---|---|
| `u-boot.ext` dihapus dari partisi boot | chainload mainline u-boot / U-Boot 2015 hang di BL2 2016 |
| FDT → `meson-gxbb-minix-neo-u1.dtb` (uEnv.txt + extlinux.conf) | DTB papan spesifik |
| `blkdevparts=` ditambahkan ke cmdline | partisi eMMC tanpa menyentuh sektor 0 |
| Netplan DHCP match-all dibuang, IP statis dipasang | IP tidak berubah setelah reboot |
| `armbian-zram-config` + `armbian-ramlog` di-enable | unit ini sering datang `disabled` di rootfs hasil rebuild |
| `/boot/install-emmc-gxbb.py` | installer eMMC aman untuk GXBB |

## Build

Actions → **Build Armbian for Minix NEO U1** → *Run workflow*.

Input penting:

- `set_release` — `trixie` (default) / `bookworm` / `noble`
- `armbian_kernel` — `6.12.y` (default) / `6.6.y` / `6.1.y`
- `static_ip` — default `192.168.4.177/24`
- `gateway_ip` — default `192.168.4.1`
- `build_minimal` — `yes` (default)
- `extra_packages` — bebas (kosong = tidak ada tambahan)

Durasi ~70–120 menit (runner gratis GitHub). Hasil ada di **Releases**, tag
`Armbian_NEOU1_<release>_arm64_<tahun.bulan>`. Asset yang dipakai:

```
Armbian_*_amlogic_s905_<release>_<kernel>_server_<tanggal>.img.gz
```

Asset `trunk_*` (image dasar sebelum rebuild ke board `s905`) bukan untuk di-flash.

Build gagal di step **Verify NEO U1 image contents** berarti image tidak di-upload —
itu memang gerbangnya, jangan dilewati.

## Panduan lengkap (alat + langkah)

**[`docs/PANDUAN-INSTALASI.txt`](docs/PANDUAN-INSTALASI.txt)** — 11 bagian: daftar alat
(USB TTL 3.3V CH340/CP2102/FT232, kabel dupont, flashdisk), cara pasang serial ke header
box, flashing dari Linux/Windows, boot pertama + pantau lewat serial, install ke eMMC,
verifikasi, troubleshooting, rollback, dan cheat sheet perintah.

## Flash → install ke eMMC

1. `gunzip -c <asset>.img.gz | sudo dd of=/dev/sdX bs=4M conv=fsync status=progress`
2. Colok USB, nyalakan box. Tunggu box muncul di `static_ip`.
3. `ssh root@<static_ip>` (password default `1234`)
4. `python3 /boot/install-emmc-gxbb.py --check` — baca saja, tampilkan rencana
5. `python3 /boot/install-emmc-gxbb.py --yes` — tulis eMMC (~2–4 menit)
6. `reboot`, lalu cabut USB setelah box masuk jaringan.

Detail rencana partisi, area yang dilindungi, dan rollback: [`docs/GXBB-EMMC.md`](docs/GXBB-EMMC.md).

## Peringatan

- **Jangan jalankan `armbian-install` di GXBB.** Ia menulis MBR/GPT di sektor 0 →
  menimpa BL2/FIP/BL33 → brick. `armbian-install` juga menolak `meson-gxbb` karena
  tabel model-nya memakai ID `a01..a03` sementara grep-nya hanya menerima angka.
- Isi eMMC mulai 644 MiB (Android/userdata lama) **tertimpa**. Backup penuh tidak
  dilakukan installer — hanya area kritis (0–4 M, 36–100 M, env 64 K) yang disalin.
- Root password default `1234`; ganti setelah instalasi selesai.
