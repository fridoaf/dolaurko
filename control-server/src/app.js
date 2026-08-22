import express from 'express';
import { existsSync } from 'node:fs';
import path from 'node:path';
import {
  ValidationError,
  validateAccountList,
  validateAccountName,
  validateAuthRequest,
  validateBatchRequest,
  validateLogLimit,
  validateMode,
  validateStartRequest,
} from './validators.js';
import { readChessStats } from './chessStats.js';

function asyncRoute(handler) {
  return (request, response, next) => Promise.resolve(handler(request, response, next)).catch(next);
}

export function createApp({ supervisor, listAccounts, adapters, production = false, webDist, dataDirectory }) {
  const app = express();
  app.disable('x-powered-by');
  app.use(express.json({ limit: '32kb', strict: true }));

  app.get('/api/health', (_request, response) => {
    response.json({ ok: true, service: 'urko-control-server', uptimeSeconds: Math.floor(process.uptime()) });
  });

  app.get('/api/accounts', asyncRoute(async (_request, response) => {
    response.json({ accounts: (await listAccounts()).map((name) => ({ name })) });
  }));

  app.post('/api/accounts/status', asyncRoute(async (request, response) => {
    if (!adapters) throw new ValidationError('status adapter unavailable');
    const savedAccounts = await listAccounts();
    const accounts = validateAccountList(request.body?.accounts ?? savedAccounts, savedAccounts, { allowEmpty: true });
    response.json(await adapters.readStatus(accounts));
  }));

  app.post('/api/accounts/auth', asyncRoute(async (request, response) => {
    if (!adapters) throw new ValidationError('auth adapter unavailable');
    const { account, url } = validateAuthRequest(request.body);
    const active = supervisor.list().some((item) => item.account === account && ['starting', 'running', 'stopping'].includes(item.status));
    if (active) return response.status(409).json({ error: 'Hentikan proses akun sebelum mengganti auth.' });
    response.status(201).json(await adapters.saveAuth(account, url));
  }));

  app.delete('/api/accounts/:account/auth', asyncRoute(async (request, response) => {
    if (!adapters) throw new ValidationError('auth adapter unavailable');
    const account = validateAccountName(request.params.account);
    const active = supervisor.list().some((item) => item.account === account && ['starting', 'running', 'stopping'].includes(item.status));
    if (active) return response.status(409).json({ error: 'Hentikan proses akun sebelum menghapus auth.' });
    response.json(await adapters.clearAuth(account));
  }));

  const startCompat = (mode) => asyncRoute(async (request, response) => {
    const allowed = new Set(['accounts', 'options']);
    for (const key of Object.keys(request.body ?? {})) {
      if (!allowed.has(key)) throw new ValidationError(`unknown field: ${key}`);
    }
    const savedAccounts = await listAccounts();
    const accounts = validateAccountList(request.body?.accounts, savedAccounts);
    const normalized = validateBatchRequest({ mode, accounts, options: request.body?.options }, savedAccounts);
    const started = [];
    const errors = [];
    for (const account of normalized.accounts) {
      try { started.push(supervisor.start(account, mode, normalized.options)); }
      catch (error) { errors.push({ account, error: error.message }); }
    }
    response.status(started.length ? 201 : 409).json({ started, errors });
  });
  app.post('/api/processes/farm', startCompat('farm'));
  app.post('/api/processes/chess', startCompat('chess'));

  app.post('/api/processes/stop', asyncRoute(async (request, response) => {
    for (const key of Object.keys(request.body ?? {})) {
      if (key !== 'accounts') throw new ValidationError(`unknown field: ${key}`);
    }
    const accounts = validateAccountList(request.body?.accounts, await listAccounts());
    const results = await Promise.all(accounts.map(async (account) => ({ account, stopped: await supervisor.stop(account) })));
    response.json({ results });
  }));

  app.get('/api/processes', (_request, response) => {
    response.json({ processes: supervisor.list() });
  });

  app.get('/api/recovery', (_request, response) => {
    response.json({ maxRecoveryAttempts: supervisor.maxRecoveryAttempts });
  });

  app.patch('/api/recovery', asyncRoute(async (request, response) => {
    const value = Number(request.body?.maxRecoveryAttempts);
    if (!Number.isInteger(value) || value < 0 || value > 50) {
      throw new ValidationError('maxRecoveryAttempts must be an integer between 0 and 50');
    }
    supervisor.maxRecoveryAttempts = value;
    response.json({ maxRecoveryAttempts: value });
  }));

  app.get('/api/logs', (request, response) => {
    const account = request.query.account === undefined ? undefined : validateAccountName(request.query.account);
    const mode = request.query.mode === undefined ? undefined : validateMode(request.query.mode);
    const limit = validateLogLimit(request.query.limit);
    response.json({ logs: supervisor.getLogs(account, mode, limit) });
  });

  const startBatch = asyncRoute(async (request, response) => {
    const normalized = validateBatchRequest(request.body, await listAccounts());
    const started = [];
    const errors = [];
    for (const account of normalized.accounts) {
      try {
        started.push(supervisor.start(account, normalized.mode, normalized.options));
      } catch (error) {
        errors.push({ account, error: error.message });
      }
    }
    const status = started.length > 0 ? 201 : (errors.some((item) => /already/.test(item.error)) ? 409 : 400);
    response.status(status).json({ started, errors });
  });
  app.post('/api/processes/start/batch', startBatch);
  app.post('/api/start/batch', startBatch);

  const startOne = asyncRoute(async (request, response) => {
    const mode = validateMode(request.params.mode);
    const savedAccounts = await listAccounts();
    const { account, options } = validateStartRequest(request.body, mode, savedAccounts);
    response.status(201).json({ process: supervisor.start(account, mode, options) });
  });
  app.post('/api/processes/start/:mode', startOne);
  app.post('/api/start/:mode', startOne);

  const stopOne = asyncRoute(async (request, response) => {
    const account = validateAccountName(request.params.account);
    const stopped = await supervisor.stop(account);
    response.status(stopped ? 200 : 404).json(stopped ? { stopped: true, account } : { error: 'active process not found' });
  });
  app.post('/api/processes/stop/:account', stopOne);
  app.post('/api/stop/:account', stopOne);

  const stopAll = asyncRoute(async (_request, response) => {
    response.json({ stopped: await supervisor.stopAll() });
  });
  app.post('/api/processes/stop-all', stopAll);
  app.post('/api/stop-all', stopAll);

  app.get('/api/chess/stats', asyncRoute(async (request, response) => {
    if (!dataDirectory) throw new ValidationError('chess stats unavailable');
    const accounts = request.query.accounts === undefined
      ? undefined
      : String(request.query.accounts).split(',').map((name) => validateAccountName(name.trim())).filter(Boolean);
    response.json(await readChessStats(dataDirectory, accounts));
  }));

  app.get('/api/events', (request, response) => {
    response.status(200);
    response.set({
      'Content-Type': 'text/event-stream',
      'Cache-Control': 'no-cache, no-transform',
      Connection: 'keep-alive',
      'X-Accel-Buffering': 'no',
    });
    response.flushHeaders();
    response.write(`event: ready\ndata: ${JSON.stringify({ connected: true })}\n\n`);
    const unsubscribe = supervisor.subscribe(({ type, data }) => {
      response.write(`event: ${type}\ndata: ${JSON.stringify(data)}\n\n`);
    });
    const heartbeat = setInterval(() => response.write(': heartbeat\n\n'), 15_000);
    heartbeat.unref?.();
    request.on('close', () => {
      clearInterval(heartbeat);
      unsubscribe();
    });
  });

  app.use('/api', (_request, response) => response.status(404).json({ error: 'API route not found' }));

  if (production && webDist && existsSync(webDist)) {
    app.use(express.static(webDist, { index: false, fallthrough: true }));
    const sendIndex = (_request, response) => response.sendFile(path.join(webDist, 'index.html'));
    app.get('/', sendIndex);
    app.get('/*splat', sendIndex);
  }

  app.use((error, _request, response, _next) => {
    const malformedJson = error instanceof SyntaxError && error.status === 400 && 'body' in error;
    const status = malformedJson ? 400 : (error.statusCode ?? error.status ?? 500);
    const message = status >= 500 ? 'Internal server error' : (malformedJson ? 'Malformed JSON body' : error.message);
    if (status >= 500) console.error(error);
    response.status(status).json({ error: message });
  });

  return app;
}
