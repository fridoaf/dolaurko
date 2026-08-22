import path from 'node:path';
import { fileURLToPath } from 'node:url';
import { createApp } from './app.js';
import { listSavedAccounts } from './accounts.js';
import { ProcessSupervisor } from './supervisor.js';
import { createAdapters } from './adapters.js';
import { gracefulShutdown } from './lifecycle.js';

const here = path.dirname(fileURLToPath(import.meta.url));
const controlDirectory = path.resolve(here, '..');
const urkoDirectory = path.resolve(controlDirectory, '..');
const dataDirectory = path.join(urkoDirectory, 'data');
const webDist = path.join(urkoDirectory, 'web', 'dist');

const supervisor = new ProcessSupervisor({
  pythonPath: path.join(urkoDirectory, '.venv', 'bin', 'python'),
  farmScript: path.join(urkoDirectory, 'urko_farm.py'),
  chessScript: path.join(urkoDirectory, 'urko_chess.py'),
});
const adapters = createAdapters({
  pythonPath: path.join(urkoDirectory, '.venv', 'bin', 'python'),
  statusScript: path.join(urkoDirectory, 'urko_status.py'),
  authScript: path.join(urkoDirectory, 'urko_auth.py'),
});

const app = createApp({
  supervisor,
  adapters,
  listAccounts: () => listSavedAccounts(dataDirectory),
  production: process.env.NODE_ENV === 'production',
  webDist,
  dataDirectory,
});

const host = process.env.URKO_WEB_HOST || process.env.HOST || '127.0.0.1';
const port = Number.parseInt(process.env.URKO_WEB_PORT || process.env.PORT || '8787', 10);
if (!Number.isInteger(port) || port < 1 || port > 65_535) throw new Error('PORT must be between 1 and 65535');

const server = app.listen(port, host, () => {
  console.log(`Urko control server listening on http://${host}:${port}`);
});

let shuttingDown = false;
async function shutdown(signal) {
  if (shuttingDown) return;
  shuttingDown = true;
  console.log(`Received ${signal}; stopping managed processes`);
  server.close();
  await supervisor.stopAll();
  process.exitCode = 0;
}

process.on('SIGINT', () => shutdown('SIGINT'));
process.on('SIGTERM', () => shutdown('SIGTERM'));
