# Menjalankan URKO Bot dengan Docker

File yang terlibat:

- `Dockerfile` — build image (Node 24 + Python + Stockfish 18).
- `docker-compose.yml` — orkestrasi mudah: port, volume, restart policy.
- `.dockerignore` — memastikan kredensial (`data/`) dan `node_modules` TIDAK ikut ke image.

## Prasyarat

- Docker Engine 20.10+ dan plugin `docker compose` (atau `docker-compose` v2).
- BuildKit aktif (bawaan aktif di versi Docker modern).

## Langkah cepat

```bash
# 1) Build + jalankan (detached)
docker compose up -d --build

# 2) Cek status
docker compose ps

# 3) Buka dashboard
open http://127.0.0.1:8787   # atau xdg-open / browser apa pun
```

Sekali jalan, tambah akun lewat dashboard web (menu "Tambah Akun") dan kontrol
farming/Chess dari sana — sama persis seperti menjalankan tanpa Docker.

## Volume & data

Kredensial akun + state Chess disimpan permanen di named volume `urko-data`
(mount ke `/app/data` di dalam container), jadi aman ketika container
di-recreate atau image di-rebuild.

```bash
# Lihat isi volume (files credential disimpan per akun)
docker run --rm -v urko-bot_urko-data:/v alpine sh -c 'ls -la /v'

# Backup credential (opsional, hati-hati — ini data sensitif)
docker run --rm -v urko-bot_urko-data:/v -v "$PWD":/backup alpine \
  tar czf /backup/urko-data-backup.tgz -C /v .
```

## Akses dari perangkat lain (LAN)

Default compose hanya bind ke `127.0.0.1` (hanya bisa diakses dari mesin yang
menjalankan container). Kalau kamu mau akses dari perangkat lain di jaringan,
ubah baris `ports` di `docker-compose.yml` menjadi:

```yaml
    ports:
      - "8787:8787"
```

lalu `docker compose up -d`.

> PERINGATAN: panel web ini bisa memicu taruhan Gold (Chess) dan mengelola
> kredensial Telegram. Saat di-bind ke 0.0.0.0, siapa pun di LAN bisa
> mengaksesnya. Gunakan firewall / reverse-proxy dengan auth (mis. basic auth
> atau Tailscale) sebelum mengekspos ke jaringan.

## Umum

### Build image saja (tanpa run)

```bash
docker build -t urko-bot:latest .
```

### Ganti varian engine Stockfish untuk CPU lama

Kalau CPU target tidak mendukung AVX2 (umumnya CPU x86-64 sebelum ~2013),
pakai binary baseline:

```bash
docker build --build-arg STOCKFISH_VARIANT=stockfish-ubuntu-x86-64 -t urko-bot:latest .
```

Varian lain yang tersedia di rilis Stockfish 18:
`stockfish-ubuntu-x86-64-sse41-popcnt`, `stockfish-ubuntu-x86-64-bmi2`,
`stockfish-ubuntu-x86-64-avx512`.

Periksa dukungan AVX2 pada perangkat: `grep -o -m1 avx2 /proc/cpuinfo`.

### Log & stop

```bash
docker compose logs -f urko     # ikuti log
docker compose down             # stop (volume data tetap utuh)
docker compose down -v          # stop + HAPUS volume data (hati-hati!)
```

### Update aplikasi

```bash
git pull                        # (jika pakai git)
docker compose up -d --build
```

## Catatan teknis

- `control-server/src/server.js` meng-hardcode `pythonPath` ke `<root>/.venv/bin/python`,
  jadi image membuat virtualenv di `/app/.venv` supaya path tersebut valid di dalam container.
- Stockfish dipasang di `/usr/bin/stockfish` (salah satu path yang dicari
  `urko_chess.find_stockfish()`), independen dari `$HOME` user container.
- Frontend di-build di dalam stage terpisah (`node:24-alpine`) dan hasilnya
  di-copy ke image runtime, jadi tidak perlu `node_modules` atau `dist` bawaan repo.
- `telethon` (dipakai `get_initdata.py`) sudah masuk `requirements.txt`, jadi
  otomatis terpasang di image.

## Auto-refresh initData di Docker (opsional)

Kalau mau pakai auto-refresh (mint initData baru saat 401/403), session MTProto
Telegram (`sessions/`) harus ikut persisten — tambahkan volume:

```yaml
    volumes:
      - urko-data:/app/data
      - urko-sessions:/app/sessions
volumes:
  urko-sessions:
```

Lalu login + kaitkan akun dari dalam container:

```bash
docker compose run --rm urko .venv/bin/python get_initdata.py --login --session namaTG --phone +62xxxx
docker compose run --rm urko .venv/bin/python get_initdata.py --link --session namaTG \
    --account utama --bot NamaBotMiniApp --app app --start ref_xxx
```

Tanpa volume `sessions/`, session login harus diulang setiap kali container
di-recreate.