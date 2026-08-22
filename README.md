# URKO Farmer

Direct API + Socket.IO automation untuk Telegram Mini App URKO.

Untuk instalasi dari paket ZIP bersih, mulai dari [`TUTORIAL-TEMAN.md`](TUTORIAL-TEMAN.md)
dan jalankan `./setup.sh`.

Default aman:

- tap hanya sampai energy server habis;
- claim dust gratis saat ready;
- check task dust #42 setelah claim;
- spin hanya jika API menyebut `freeSpins > 0`;
- otomatis membeli maksimal satu permanent booster per siklus dengan prioritas
  `Recharging speed → Energy limit → Multitap`; booster prioritas yang belum
  terjangkau tidak menghalangi pilihan berikutnya yang sudah terjangkau;
- tidak membeli Tap Bot, paid spin, raffle, dan tidak swap/deposit/withdrawal.
- setelah energy habis, cooldown sampai energy server terverifikasi penuh; baru tap lagi.

## Simpan auth pertama kali

```bash
./run.sh --tap-url 'FULL_TELEGRAM_WEBAPP_URL' --save-auth --state-only
```

URL/initData adalah kredensial. File disimpan sebagai `data/default` dengan mode `600` dan jangan dibagikan.

Ambil URL dari **DM bot/tombol Mini App pribadi**, bukan tombol WebApp di group
atau supergroup. URL group memakai `chat_type=supergroup` tanpa `query_id` dan
frontend URKO sendiri dapat berhenti di loading tanpa state game.

Gunakan tepat satu pasang petik tunggal. Salah: `''URL''`. Benar:

```bash
./run.sh --tap-url 'FULL_TELEGRAM_WEBAPP_URL' --save-auth --state-only
```

## Web Control (direkomendasikan)

Dashboard web menyediakan seluruh kontrol farming dan Chess untuk multi-account,
status Gold/URKO/energy live, bar chart Gold dan Energy per akun, ringkasan taps/hasil
Chess/upgrade, recent events, process monitor, raw log collapsible, serta pengelolaan
auth tanpa menaruh URL Mini App di command line. Analytics event disimpan terbatas
selama proses control-server aktif; restart server memulai sesi analytics baru.

```bash
# Instal dependency Node dan build frontend (pertama kali saja)
./web-control.sh install

# Jalankan di localhost
./web-control.sh start
```

Buka `http://127.0.0.1:8787`. Default server hanya bind ke `127.0.0.1`, jadi
tidak terbuka ke jaringan lokal/internet. Override port bila diperlukan:

```bash
URKO_WEB_PORT=8788 ./web-control.sh start
```

URL Mini App adalah kredensial. Saat ditambah dari web, nilainya dikirim ke
backend localhost melalui request body lalu diteruskan ke adapter Python melalui
stdin; nilainya tidak masuk argv, process list, response API, atau log dashboard.

Perintah maintenance:

```bash
./web-control.sh test    # Python + backend + frontend tests
./web-control.sh build   # build frontend production
./web-control.sh dev     # backend + Vite development servers
```

CLI di bawah tetap tersedia sebagai fallback.

## Jalankan via CLI

```bash
# State saja
./run.sh --state-only

# Uji 25 tap + dust gratis
./run.sh --max-taps 25

# Berjalan 6 jam, tap energy yang beregenerasi dan claim dust
./run.sh --duration-minutes 360

# Tanpa batas waktu; hentikan Ctrl+C
./run.sh
```

Matikan upgrade booster otomatis bila ingin menabung Gold:

```bash
./run.sh --no-auto-upgrade
./run.sh --all --accounts default,akun2 --no-auto-upgrade
```

Jika dijalankan di background menggunakan `&`, `nohup`, terminal lain, atau
VS Code task, `Ctrl+C` pada prompt baru tidak mengenai proses bot. Hentikan
dengan account yang sama:

```bash
./run.sh --stop                 # account default
./run.sh --stop --account akun2
```

Multi-account:

```bash
./run.sh --account akun2 --tap-url 'URL_AKUN_2' --save-auth --state-only
./run.sh --account akun2 --duration-minutes 360
./run.sh --list-accounts
```

Semua akun paralel dalam satu terminal:

```bash
# Semua credential yang tersimpan di data/
./run.sh --all

# Hanya akun tertentu
./run.sh --all --accounts default,akun2

# Argumen farming diterapkan per akun
./run.sh --all --accounts default,akun2 --duration-minutes 360

# Stop semua atau akun tertentu yang berjalan di background
./run.sh --stop-all
./run.sh --stop-all --accounts default,akun2
```

Output diberi prefix seperti `[default]` dan `[akun2]`. Saat supervisor berjalan
di foreground, satu `Ctrl+C` menghentikan seluruh child account.

Pada terminal interaktif, mode `--all` otomatis memakai dashboard live berwarna:
status, Gold, pertambahan Gold, URKO, energy bar, tap/menit, estimasi Gold/jam,
estimasi URKO/jam, dan ETA energy habis. Untuk kembali ke output baris biasa:

Saat energy habis, status berubah menjadi `COOLDOWN` dan ETA menunjukkan waktu
menuju energy penuh. Bot tidak tap selama fase ini.

```bash
./run.sh --account default
```

### Chess + Stockfish 18 (opt-in)

Chess memakai Gold sebagai taruhan, jadi tidak aktif secara default. Runner selalu
memakai daftar langkah legal dari server dan Stockfish 18 lokal untuk memilih langkah.
Default server memilih Stockfish 18 AVX2 dari `~/.local/bin/stockfish18`, dengan
2 threads, hash 128 MB, full strength, Ponder default nonaktif, dan think time 1 detik.
Posisi dengan satu legal move dikirim langsung tanpa membuang waktu pencarian.
3000 5000 10000 20000 30000 50000 100000

```bash
# satu game Fast Chess, taruhan minimum 3.000, jaga saldo minimum 50.000 Gold
./run.sh --chess --account akun2 --games 1 --bet 3000 --reserve-gold 50000

# semua akun: satu game per akun, lalu lanjut tap farming
./run.sh --all --chess-games 1 --chess-bet 3000 --chess-reserve-gold 50000
```

Game Chess yang masih aktif akan dilanjutkan lebih dulu. Semua jalur lokal—dashboard,
`run.sh`, dan multi-account CLI—memakai satu OS-level matchmaking queue. Hanya satu akun
lokal boleh berstatus mencari lawan (`buscando`) pada satu waktu. Begitu server melaporkan
`jugando`, slot langsung dilepas agar akun berikutnya mulai matchmaking sementara game
yang sudah matched tetap berjalan paralel. Untuk beberapa game per akun, setiap game baru
mengantre ulang. Lock dilepas otomatis saat match ditemukan, proses selesai, atau crash.
Ctrl+C tidak melakukan surrender otomatis, sehingga taruhan tidak langsung dibuang.
Stockfish 16 sistem tetap tersedia di `/usr/games/stockfish` sebagai fallback;
adapter `lichess-bot` tidak diperlukan karena API URKO berbeda dari Lichess.

Jika terminal tertentu tidak terdeteksi sebagai TTY, paksa dashboard dengan
`--dashboard`.

Kecepatan tap default sekarang `3x` dari cadence awal, untuk single maupun
multi-account. Override bila diperlukan:

```bash
./run.sh --all --accounts default,akun2 --speed-multiplier 3
./run.sh --account default --speed-multiplier 1   # cadence lama
```

### Auto-refresh initData saat expired (opsional)

Secara default, saat auth kedaluwarsa (401/403) bot berhenti dan kamu diminta
membuka ulang Mini App. Kalau akun Telegram sudah pernah login sekali lewat
MTProto, bot bisa **mem-mint initData baru secara otomatis** dan lanjut tanpa
intervensi.

Satu kali per akun Telegram (butuh `telethon` — sudah di `requirements.txt`):

```bash
python get_initdata.py --login --session namaTG --phone +62xxxxxxxxxx   # login sekali
# lalu kaitkan session itu ke akun bot:
python get_initdata.py --link --session namaTG --account utama \
    --bot NamaBotMiniApp --app app --start ref_xxx
```

Konfigurasi disimpan di `data/.mint.<account>.json` (mode 600). Saat worker
farming/chess mendapat 401/403, ia otomatis mem-mint initData baru, menyimpannya,
dan retry — tanpa perlu URL manual. Auto-refresh di-throttle (maksimal 1x per 60
detik) dan gagal-aman: jika mint gagal atau session belum login, bot kembali ke
pesan "buka ulang Mini App" biasa.

### Jika auth expired tapi tidak pakai auto-refresh

Jika mendapat auth expired/401/403, buka ulang Mini App dari Telegram lalu simpan URL baru. Jangan menjalankan akun yang sama di aplikasi dan script bersamaan karena server memiliki proteksi `disconnect-many-connections`.