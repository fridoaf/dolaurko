import test from 'node:test';
import assert from 'node:assert/strict';
import { once } from 'node:events';
import { mkdtemp, rm, writeFile } from 'node:fs/promises';
import os from 'node:os';
import path from 'node:path';

import { createApp } from '../src/app.js';

class FakeSupervisor {
  constructor() {
    this.started = [];
    this.running = [];
  }
  list() { return this.running; }
  getLogs(account, mode, limit) { return [{ account, mode, stream: 'stdout', line: `last-${limit}` }]; }
  start(account, mode, options) {
    this.started.push({ account, mode, options });
    const process = { account, mode, status: 'running', pid: 123 };
    this.running.push(process);
    return process;
  }
  async stop(account) { this.running = this.running.filter((item) => item.account !== account); return true; }
  async stopAll() { const count = this.running.length; this.running = []; return count; }
  subscribe() { return () => {}; }
}

async function withServer(run) {
  const supervisor = new FakeSupervisor();
  const adapters = {
    readStatus: async (accounts) => ({ accounts: accounts.map((name) => ({ name, status: 'idle' })) }),
    saveAuth: async (account) => ({ ok: true, account }),
    clearAuth: async (account) => ({ ok: true, account, removed: true }),
  };
  const app = createApp({
    supervisor,
    adapters,
    listAccounts: async () => ['akun2', 'default'],
    production: false,
  });
  const server = app.listen(0, '127.0.0.1');
  await once(server, 'listening');
  const base = `http://127.0.0.1:${server.address().port}`;
  try { await run({ base, supervisor }); } finally { server.closeAllConnections(); await new Promise((resolve) => server.close(resolve)); }
}

test('health and account endpoints return safe metadata only', async () => {
  await withServer(async ({ base }) => {
    const health = await fetch(`${base}/api/health`).then((response) => response.json());
    assert.equal(health.ok, true);
    const response = await fetch(`${base}/api/accounts`);
    assert.equal(response.status, 200);
    assert.deepEqual(await response.json(), { accounts: [{ name: 'akun2' }, { name: 'default' }] });
  });
});

test('status and auth endpoints return safe data and enforce active-process guard', async () => {
  await withServer(async ({ base, supervisor }) => {
    const status = await fetch(`${base}/api/accounts/status`, {
      method: 'POST', headers: { 'content-type': 'application/json' },
      body: JSON.stringify({ accounts: ['akun2'] }),
    });
    assert.deepEqual(await status.json(), { accounts: [{ name: 'akun2', status: 'idle' }] });

    const secret = 'https://tap.urko.io/#tgWebAppData=query_id%3DAAExample';
    const saved = await fetch(`${base}/api/accounts/auth`, {
      method: 'POST', headers: { 'content-type': 'application/json' },
      body: JSON.stringify({ account: 'new_account', url: secret }),
    });
    const savedBody = await saved.json();
    assert.equal(saved.status, 201);
    assert.deepEqual(savedBody, { ok: true, account: 'new_account' });
    assert.doesNotMatch(JSON.stringify(savedBody), /tgWebAppData|query_id/);

    supervisor.start('akun2', 'farm', { dryRun: true });
    const blockedEdit = await fetch(`${base}/api/accounts/auth`, {
      method: 'POST', headers: { 'content-type': 'application/json' },
      body: JSON.stringify({ account: 'akun2', url: secret }),
    });
    assert.equal(blockedEdit.status, 409);
    assert.doesNotMatch(JSON.stringify(await blockedEdit.json()), /tgWebAppData|query_id/);

    const blocked = await fetch(`${base}/api/accounts/akun2/auth`, { method: 'DELETE' });
    assert.equal(blocked.status, 409);
  });
});

test('start route validates saved account and passes normalized options', async () => {
  await withServer(async ({ base, supervisor }) => {
    const response = await fetch(`${base}/api/processes/start/farm`, {
      method: 'POST',
      headers: { 'content-type': 'application/json' },
      body: JSON.stringify({ account: 'akun2', options: { dryRun: true, maxTaps: 8 } }),
    });
    assert.equal(response.status, 201);
    assert.deepEqual(supervisor.started, [{
      account: 'akun2', mode: 'farm', options: { dryRun: true, maxTaps: 8 },
    }]);

    const invalid = await fetch(`${base}/api/processes/start/farm`, {
      method: 'POST',
      headers: { 'content-type': 'application/json' },
      body: JSON.stringify({ account: '../data/default', options: {} }),
    });
    assert.equal(invalid.status, 400);
    assert.match((await invalid.json()).error, /account/i);
  });
});

test('batch, process list, logs, and stop endpoints have stable JSON contracts', async () => {
  await withServer(async ({ base }) => {
    const batch = await fetch(`${base}/api/processes/start/batch`, {
      method: 'POST',
      headers: { 'content-type': 'application/json' },
      body: JSON.stringify({ mode: 'chess', accounts: ['default', 'akun2'], options: { games: 2 } }),
    });
    assert.equal(batch.status, 201);
    assert.equal((await batch.json()).started.length, 2);

    const processes = await fetch(`${base}/api/processes`).then((response) => response.json());
    assert.equal(processes.processes.length, 2);

    const logs = await fetch(`${base}/api/logs?account=default&mode=chess&limit=20`).then((response) => response.json());
    assert.equal(logs.logs[0].line, 'last-20');

    const stop = await fetch(`${base}/api/processes/stop/default`, { method: 'POST' });
    assert.equal(stop.status, 200);
    assert.equal((await stop.json()).stopped, true);

    const stopAll = await fetch(`${base}/api/processes/stop-all`, { method: 'POST' });
    assert.equal(stopAll.status, 200);
    assert.equal((await stopAll.json()).stopped, 1);
  });
});

test('malformed JSON and unknown API routes return JSON errors', async () => {
  await withServer(async ({ base }) => {
    const malformed = await fetch(`${base}/api/processes/start/chess`, {
      method: 'POST', headers: { 'content-type': 'application/json' }, body: '{',
    });
    assert.equal(malformed.status, 400);
    assert.equal(typeof (await malformed.json()).error, 'string');

    const missing = await fetch(`${base}/api/nope`);
    assert.equal(missing.status, 404);
    assert.deepEqual(await missing.json(), { error: 'API route not found' });
  });
});

test('production serves the Vue entrypoint at root and SPA routes', async () => {
  const webDist = await mkdtemp(path.join(os.tmpdir(), 'urko-web-dist-'));
  await writeFile(path.join(webDist, 'index.html'), '<!doctype html><title>URKO QA</title><main>workbench</main>');
  const supervisor = new FakeSupervisor();
  const app = createApp({
    supervisor,
    adapters: {},
    listAccounts: async () => [],
    production: true,
    webDist,
  });
  const server = app.listen(0, '127.0.0.1');
  await once(server, 'listening');
  const base = `http://127.0.0.1:${server.address().port}`;
  try {
    for (const route of ['/', '/account/default']) {
      const response = await fetch(`${base}${route}`);
      assert.equal(response.status, 200);
      assert.match(await response.text(), /URKO QA/);
    }
  } finally {
    server.closeAllConnections();
    await new Promise((resolve) => server.close(resolve));
    await rm(webDist, { recursive: true, force: true });
  }
});
