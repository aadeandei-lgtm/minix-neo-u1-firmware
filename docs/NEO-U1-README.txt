Armbian untuk Minix NEO U1 (Amlogic S905 / GXBB)
================================================

Login: root / 1234  (ganti setelah masuk)

1. Box sudah jalan dari USB/SD. Cek dulu tanpa menulis apa pun:

      python3 /boot/install-emmc-gxbb.py --check

   Keluarannya: CRC env, layout stage (blok 512 B), blkid p6,
   sha256 area kritis (0-4 M dan 36-100 M).

2. Pasang ke eMMC internal:

      python3 /boot/install-emmc-gxbb.py --yes

   ~95 detik: tulis 3 blob ke 108 M, mkfs.ext4 p6, rsync rootfs,
   patch env U-Boot, verifikasi area kritis.

3. Reboot, tunggu masuk jaringan, lalu cabut USB.

      reboot

PERINGATAN
- JANGAN jalankan `armbian-install` di box ini. Ia menulis MBR/GPT di sektor 0
  dan menimpa bootloader GXBB (BL2/FIP/BL33) -> brick.
- Isi eMMC mulai 644 MiB (Android/userdata lama) tertimpa. Tidak ada dump penuh.
- Backup area kritis ada di /root/emmc-backup/ (head4M.bin, reserved64M.bin,
  env_before_emmc_boot.bin). Lihat docs/GXBB-EMMC.md untuk cara rollback.
- Jalur boot USB tetap aktif selama uEnv.txt ada di stick; stick bisa dipakai
  sebagai penyelamat kalau eMMC bermasalah.
