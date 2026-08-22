'use strict';

const http = require('node:http');
const fs = require('node:fs');

const listenHost = '127.0.0.1';
const listenPort = Number(process.env.AUTH_PROXY_PORT || 8788);
const upstreamHost = '127.0.0.1';
const upstreamPort = 8787;
const secretFile = process.env.AUTH_SECRET_FILE;

if (!secretFile) throw new Error('AUTH_SECRET_FILE is required');
const secret = JSON.parse(fs.readFileSync(secretFile, 'utf8'));
if (!secret.username || !secret.password) throw new Error('invalid auth secret file');
const expected = `Basic ${Buffer.from(`${secret.username}:${secret.password}`).toString('base64')}`;

function deny(res) {
  res.writeHead(401, {
    'WWW-Authenticate': 'Basic realm="URKO Control", charset="UTF-8"',
    'Cache-Control': 'no-store',
    'Referrer-Policy': 'no-referrer',
    'X-Content-Type-Options': 'nosniff',
    'Content-Type': 'text/plain; charset=utf-8',
  });
  res.end('Authentication required\n');
}

const server = http.createServer((req, res) => {
  if (req.headers.authorization !== expected) return deny(res);

  const headers = { ...req.headers, host: `${upstreamHost}:${upstreamPort}` };
  delete headers.authorization;
  delete headers['proxy-authorization'];

  const upstream = http.request({
    host: upstreamHost,
    port: upstreamPort,
    method: req.method,
    path: req.url,
    headers,
    timeout: 0,
  }, (upstreamRes) => {
    const responseHeaders = { ...upstreamRes.headers, 'cache-control': 'no-store' };
    res.writeHead(upstreamRes.statusCode || 502, responseHeaders);
    upstreamRes.pipe(res);
  });

  upstream.on('error', (error) => {
    if (!res.headersSent) res.writeHead(502, { 'Content-Type': 'text/plain; charset=utf-8' });
    res.end(`Upstream unavailable: ${error.code || 'error'}\n`);
  });
  req.on('aborted', () => upstream.destroy());
  req.pipe(upstream);
});

server.keepAliveTimeout = 65_000;
server.headersTimeout = 70_000;
server.requestTimeout = 0;
server.listen(listenPort, listenHost, () => {
  console.log(`URKO auth proxy listening on http://${listenHost}:${listenPort}`);
});
