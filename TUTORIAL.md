# TUTORIAL URKO BOT — Chess Auto-Play dengan Stockfish

Bot multi-akun untuk main catur cepat di URKO (game.urko.io) secara otomatis
pakai engine Stockfish 18 lokal, dengan fitur anti-draw + contempt +
dashboard web + watchdog Telegram.

⚠️  PENTING: paket ini TIDAK berisi kredensial. Kredensial (launch-params
Telegram Mini App) harus ditambahkan sendiri per akun (lihat bagian 4).

────────────────────────────────────────────────────────────────
1. ISI PAKET
────────────────────────────────────────────────────────────────
- urko_farm.py      : farming dasar (tap/energy) — mode pelengkap
- urko_chess.py     : INTI — main catur otomatis dengan Stockfish
- urko_multi.py     : supervisor multi-akun (start/stop semua)
- urko_status.py    : pembaca status akun (read-only)
- urko_auth.py      : simpan/hapus kredensial per akun
- run.sh            : wrapper CLI
- web-control.sh    : dashboard web (build + start)
- control-server/   : backend dashboard (Node.js + Express)
- web/              : frontend dashboard (Vue 3, tema gelap)
- tests/            : 98 unit test Python + 31 test backend + 17 frontend
- data/             : HANYA .gitkeep — kredensial disimpan di sini

────────────────────────────────────────────────────────────────
2. INSTALASI
────────────────────────────────────────────────────────────────
  cd urko-bot

  # Python venv + dependencies
  python3 -m venv .venv
  .venv/bin/pip install -r requirements.txt

  # Stockfish (bot butuh engine ini; default path: ~/.local/bin/stockfish18)
  # Unduh Stockfish 18+ dari stockfishchess.org, chmod +x, taruh di
  # ~/.local/bin/stockfish18  (atau pakai --engine /path/ke/stockfish)

  # Dashboard (opsional tapi disarankan)
  npm --prefix web install
  npm --prefix control-server install
  npm --prefix web run build

────────────────────────────────────────────────────────────────
3. MENAMBAHKAN KREDENSIAL (WAJIB per akun)
────────────────────────────────────────────────────────────────
Buka game URKO di Telegram (Mini App), lalu dari URL/fragment halaman game
ambil nilai `tgWebAppData=...` (initData). Simpan:

  .venv/bin/python urko_auth.py save --account default
  # paste URL lengkap Mini App atau initData, tekan Enter

Ulangi untuk akun lain (--account akun2, --account akun3, dst).
Kredensial tersimpan di data/<nama-akun> — JANGAN dibagikan/di-commit.

Cek:  .venv/bin/python urko_status.py --accounts default,akun2

────────────────────────────────────────────────────────────────
4. MENJALANKAN BOT
────────────────────────────────────────────────────────────────
A. Chess saja (3 akun paralel, bet 50.000, target 400 game per akun):

  curl -X POST http://127.0.0.1:8787/api/start/batch \
    -H 'Content-Type: application/json' \
    -d '{"mode":"chess","accounts":["default","akun2","akun3"],
         "options":{"games":400,"bet":50000,"engine":"/home/USER/.local/bin/stockfish18",
                    "threads":3,"hashMb":512,"thinkSeconds":5}}'

   atau via dashboard web: http://127.0.0.1:8787 (pilih akun → tab Chess → Start)

B. Manual via CLI (1 akun):

  ./run.sh --chess --account default --games 400 --bet 50000 \
    --engine ~/.local/bin/stockfish18 --threads 3 --hash-mb 512 \
    --think-seconds 5 --game-timeout-minutes 30

C. Stop:
  curl -X POST http://127.0.0.1:8787/api/stop-all
  # Game aktif TIDAK di-resign — akan di-resume otomatis saat start lagi.

────────────────────────────────────────────────────────────────
5. FITUR OPTIMASI (aktif default)
────────────────────────────────────────────────────────────────
- ANTI-DRAW   : menduplikasi aturan draw server (threefold via rep dict,
                50-move, material mati, stalemate) SEBELUM submit. Posisi
                menang → hindari draw; posisi kalah → paksa draw.
- CONTEMPT    : Stockfish 18 tidak punya opsi Contempt, jadi diemulasi —
                di posisi seimbang bot menolak trade prematur, mendorong
                bidak, menjaga inisiatif, dan menjitter opening agar tidak
                terjebak koridor draw engine-vs-engine.
- CLOCK SAFETY: sisa waktu per langkah (msQueda) dipantau; di bawah 1,2 dtk
                bot langsung kirim langkah darurat (anti kalah waktu), dan
                think time selalu disisakan 2,5 dtk untuk jaringan.
- DYNAMIC THINK: opening 1,5 dtk, middlegame 5 dtk, endgame 2 dtk.

Matikan satu-satu: --no-anti-draw / --no-contempt / --no-dynamic-think.

────────────────────────────────────────────────────────────────
6. WATCHDOG TELEGRAM (auto-restart tiap 15 menit)
────────────────────────────────────────────────────────────────
Paket menyertakan urko-watchdog.sh (di folder extras/). Ini dipakai bersama
Hermes Agent (cron no_agent → kirim hasil ke Telegram):
- cek control-server hidup, start ulang kalau mati
- cek 3 worker chess; kalau mati → restart otomatis dengan --continue-budget
  (budget 400 game TIDAK di-reset, jadi tidak dobel taruhan)
- kalau campaign sudah 400 game → berhenti restart, lapor selesai
- kalau 3× mati beruntun tanpa progres → stop spam, minta cek manual

────────────────────────────────────────────────────────────────
7. DATA & STATISTIK
────────────────────────────────────────────────────────────────
- Riwayat permanen : data/chess-history.<akun>.jsonl (per game: hasil,
  delta Gold, jumlah langkah, lawan bot/manusia, alasan selesai)
- Budget ledger    : data/.chess-state.<akun>.json (games claimed/completed)
- Dashboard        : kartu win rate per akun + sparkline 50 game terakhir
  di http://127.0.0.1:8787 (endpoint GET /api/chess/stats)

────────────────────────────────────────────────────────────────
8. KEAMANAN
────────────────────────────────────────────────────────────────
- Kredensial tidak pernah dikirim ke server mana pun selain API game.
- Dashboard hanya bind 127.0.0.1 (tidak terekspos ke internet).
- Log dashboard menyensor baris yang mengandung initData/query_id.
- Budget fail-closed: crash tidak pernah mengubah 400 game jadi unlimited;
  hanya --continue-budget yang melanjutkan ledger tersimpan.

────────────────────────────────────────────────────────────────
9. TROUBLESHOOTING
────────────────────────────────────────────────────────────────
- "Credential tidak ditemukan"        → tambah kredensial (bagian 3)
- "auth ditolak/kedaluwarsa" (401/403)→ buka ulang Mini App, simpan ulang
- "UCI engine tidak ditemukan"        → pasang Stockfish / set --engine
- Dashboard tidak muncul              → cd urko-bot && ./web-control.sh start
- Test suite                          → ./web-control.sh test
