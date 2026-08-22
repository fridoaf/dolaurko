# URKO Control Workbench

Frontend Vue 3 + Vite untuk control server URKO multi-account.

## Menjalankan

```bash
npm install
npm run dev
```

Vite berjalan di `http://127.0.0.1:5175` dan mem-proxy `/api` ke `http://127.0.0.1:8787`. Override target backend saat development:

```bash
URKO_API_URL=http://127.0.0.1:PORT npm run dev
```

## Verifikasi

```bash
npm test
npm run build
npm run preview
```

Frontend hanya membaca state operasional dari API dan tidak meminta, mengambil, atau menampilkan isi credential akun.
