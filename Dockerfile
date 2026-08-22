# syntax=docker/dockerfile:1

###############################################################################
# URKO Bot — Docker image
# Satu container berisi:
#   - control-server (Node 24, Express)  -> dashboard web + orchestrator
#   - workers farming/chess (Python)      -> dipanggil via .venv/bin/python
#   - Stockfish 18 (UCI engine)           -> untuk fitur Chess
###############################################################################

## ---- Stage 1: build frontend Vue (Vite) ------------------------------------
FROM node:24-alpine AS frontend
WORKDIR /build
COPY web/package.json web/package-lock.json ./
RUN npm ci
COPY web/ ./
RUN npm run build


## ---- Stage 2: runtime ------------------------------------------------------
FROM node:24-slim AS runtime

# Python dipakai oleh worker farming/chess (control-server spawn .venv/bin/python).
RUN apt-get update \
    && apt-get install -y --no-install-recommends \
        python3 python3-venv curl ca-certificates tar \
    && rm -rf /var/lib/apt/lists/*

# Stockfish 18 (UCI engine) untuk Chess.
#   x86_64  -> binary prebuilt AVX2 resmi (override varian via --build-arg STOCKFISH_VARIANT).
#   aarch64 -> pakai paket stockfish dari Debian (tidak ada binary linux/arm64 resmi).
# Pakai `uname -m` (bukan TARGETARCH) supaya jalan di builder klasik maupun BuildKit.
ARG STOCKFISH_VARIANT=stockfish-ubuntu-x86-64-avx2
RUN set -eux; \
    case "$(uname -m)" in \
      x86_64|amd64) \
        curl -fsSL "https://github.com/official-stockfish/Stockfish/releases/download/sf_18/${STOCKFISH_VARIANT}.tar" -o /tmp/sf.tar; \
        tar -xf /tmp/sf.tar -C /tmp; \
        cp "/tmp/stockfish/${STOCKFISH_VARIANT}" /usr/bin/stockfish; \
        chmod +x /usr/bin/stockfish; \
        rm -rf /tmp/sf.tar /tmp/stockfish; \
        ;; \
      aarch64|arm64) \
        apt-get update && apt-get install -y --no-install-recommends stockfish; \
        rm -rf /var/lib/apt/lists/*; \
        ;; \
      *) \
        echo "Unsupported architecture: $(uname -m)" >&2; \
        exit 1;; \
    esac

WORKDIR /app

# Dependency Node backend (install dulu supaya bisa di-cache layer).
COPY control-server/package.json control-server/package-lock.json control-server/
RUN npm ci --omit=dev --prefix control-server

# Hasil build frontend dari stage 1.
COPY --from=frontend /build/dist web/dist

# Source backend + script Python.
COPY control-server/ control-server/
COPY urko_farm.py urko_multi.py urko_chess.py urko_auth.py urko_status.py get_initdata.py requirements.txt ./

# Virtualenv Python di path persis yang diharapkan control-server (.venv/bin/python).
RUN python3 -m venv .venv \
    && .venv/bin/pip install --no-cache-dir --upgrade pip \
    && .venv/bin/pip install --no-cache-dir -r requirements.txt

# data/ (kredensial akun) + sessions/ adalah state runtime — TIDAK di-bake ke image.
RUN mkdir -p data sessions && chown -R node:node /app/data /app/sessions

# Jalankan sebagai user non-root yang sudah ada bawaan image node.
USER node

ENV NODE_ENV=production \
    URKO_WEB_HOST=0.0.0.0 \
    URKO_WEB_PORT=8787

EXPOSE 8787
VOLUME ["/app/data"]

CMD ["node", "control-server/src/server.js"]