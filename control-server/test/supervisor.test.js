import test from 'node:test';
import assert from 'node:assert/strict';
import { EventEmitter } from 'node:events';
import { PassThrough } from 'node:stream';
import { mkdtemp, rm, writeFile } from 'node:fs/promises';
import { tmpdir } from 'node:os';
import path from 'node:path';

import { listSavedAccounts } from '../src/accounts.js';
import { ProcessConflictError, ProcessSupervisor } from '../src/supervisor.js';

function fakeChild() {
  const child = new EventEmitter();
  child.pid = 4242;
  child.stdout = new PassThrough();
  child.stderr = new PassThrough();
  return child;
}

test('account discovery returns names only and excludes dotfiles and locks', async () => {
  const directory = await mkdtemp(path.join(tmpdir(), 'urko-accounts-'));
  try {
    await Promise.all([
      writeFile(path.join(directory, 'default'), 'SECRET-CREDENTIAL'),
      writeFile(path.join(directory, 'akun2'), 'ANOTHER-SECRET'),
      writeFile(path.join(directory, '.default.lock'), 'lock'),
      writeFile(path.join(directory, 'visible.lock'), 'lock'),
    ]);
    assert.deepEqual(await listSavedAccounts(directory), ['akun2', 'default']);
  } finally {
    await rm(directory, { recursive: true, force: true });
  }
});

test('supervisor spawns detached with argv array, no shell, and blocks duplicate account', () => {
  const calls = [];
  const child = fakeChild();
  const supervisor = new ProcessSupervisor({
    pythonPath: '/venv/python',
    farmScript: '/bot/urko_farm.py',
    chessScript: '/bot/urko_chess.py',
    spawnImpl(command, args, options) {
      calls.push({ command, args, options });
      return child;
    },
  });

  supervisor.start('default', 'farm', { dryRun: true, maxTaps: 5 });
  assert.equal(calls[0].command, '/venv/python');
  assert.deepEqual(calls[0].args, ['/bot/urko_farm.py', '--account', 'default', '--dry-run', '--max-taps', '5']);
  assert.equal(calls[0].options.detached, true);
  assert.equal(calls[0].options.shell, false);
  assert.throws(() => supervisor.start('default', 'chess', {}), ProcessConflictError);
});

test('supervisor retains only the newest 500 complete log lines per process', () => {
  const child = fakeChild();
  const supervisor = new ProcessSupervisor({
    pythonPath: '/venv/python', farmScript: '/farm.py', chessScript: '/chess.py',
    spawnImpl: () => child,
  });
  supervisor.start('default', 'farm', {});
  child.stdout.write(`${Array.from({ length: 510 }, (_, index) => `line-${index}`).join('\n')}\n`);
  const logs = supervisor.getLogs('default', 'farm', 500);
  assert.equal(logs.length, 500);
  assert.equal(logs[0].line, 'line-10');
  assert.equal(logs.at(-1).line, 'line-509');
});

test('supervisor redacts likely credential material from captured logs', () => {
  const child = fakeChild();
  const supervisor = new ProcessSupervisor({
    pythonPath: '/venv/python', farmScript: '/farm.py', chessScript: '/chess.py',
    spawnImpl: () => child,
  });
  supervisor.start('default', 'farm', {});
  child.stderr.write('request failed: query_id=secret&hash=also-secret\n');
  const logs = supervisor.getLogs('default', 'farm');
  assert.equal(logs[0].line, '[REDACTED: possible credential data]');
  assert.doesNotMatch(JSON.stringify(logs), /secret/);
});

test('supervisor exposes matchmaking queue, search, parallel play, and completion phases', () => {
  const child = fakeChild();
  const supervisor = new ProcessSupervisor({
    pythonPath: '/venv/python', farmScript: '/farm.py', chessScript: '/chess.py',
    spawnImpl: () => child,
  });
  const phases = [];
  supervisor.subscribe(({ type, data }) => {
    if (type === 'process' && data.phase) phases.push(data.phase);
  });
  supervisor.start('akun2', 'farm', { chessGames: 1 });
  child.stdout.write('CHESS QUEUED | account=akun2 | waiting for local slot\n');
  assert.equal(supervisor.list()[0].phase, 'chess-queued');
  child.stdout.write('CHESS LOCK ACQUIRED | account=akun2\n');
  child.stdout.write('CHESS SEARCHING | account=akun2 | local slot locked\n');
  assert.equal(supervisor.list()[0].phase, 'chess-searching');
  child.stdout.write('CHESS MATCHED | game=99 | local matchmaking slot released\n');
  child.stdout.write('CHESS LOCK RELEASED | account=akun2\n');
  assert.equal(supervisor.list()[0].phase, 'chess-playing');
  child.stdout.write('CHESS SESSION COMPLETE | account=akun2\n');
  assert.equal(supervisor.list()[0].phase, 'farm-running');
  assert.deepEqual(phases, [
    'chess-starting', 'chess-queued', 'chess-searching', 'chess-playing', 'farm-running',
  ]);
});

test('supervisor phase detection survives the "[timestamp] " prefix from urko_farm.log()', () => {
  const child = fakeChild();
  const supervisor = new ProcessSupervisor({
    pythonPath: '/venv/python', farmScript: '/farm.py', chessScript: '/chess.py',
    spawnImpl: () => child,
  });
  supervisor.start('akun2', 'chess', {});
  child.stdout.write('[2026-08-19 07:20:55] CHESS LOCK ACQUIRED | account=akun2\n');
  assert.equal(supervisor.list()[0].phase, 'chess-searching');
  child.stdout.write('[2026-08-19 07:20:56] CHESS MATCHED | game=99 | local matchmaking slot released\n');
  assert.equal(supervisor.list()[0].phase, 'chess-playing');
  child.stdout.write('[2026-08-19 07:25:00] CHESS SESSION COMPLETE | account=akun2 | budget 1/1 claimed, 1 completed\n');
  assert.equal(supervisor.list()[0].phase, 'chess-complete');
});

test('log journal keeps prior run analytics after the same account starts again', () => {
  const children = [fakeChild(), fakeChild()];
  const supervisor = new ProcessSupervisor({
    pythonPath: '/venv/python', farmScript: '/farm.py', chessScript: '/chess.py',
    spawnImpl: () => children.shift(),
  });
  const first = supervisor.start('default', 'farm', {});
  const firstChild = supervisor.records.get('default').child;
  firstChild.stdout.write('Tap +10 (session 10)\n');
  firstChild.emit('close', 0, null);
  supervisor.start('default', 'chess', { games: 1 });
  supervisor.records.get('default').child.stdout.write('Chess #2: finished/win, moves=8, Gold 10,000 → 13,000 (Δ +3,000)\n');
  assert.deepEqual(supervisor.getLogs('default').map((entry) => entry.line), [
    'Tap +10 (session 10)',
    'Chess #2: finished/win, moves=8, Gold 10,000 → 13,000 (Δ +3,000)',
  ]);
  assert.ok(first.id);
});

test('stop signals the detached process group with SIGINT then SIGTERM', async () => {
  const child = fakeChild();
  const signals = [];
  const supervisor = new ProcessSupervisor({
    pythonPath: '/venv/python', farmScript: '/farm.py', chessScript: '/chess.py',
    spawnImpl: () => child,
    stopTimeoutMs: 5,
    killImpl(pid, signal) {
      signals.push([pid, signal]);
      if (signal === 'SIGTERM') queueMicrotask(() => child.emit('close', null, 'SIGTERM'));
    },
  });
  supervisor.start('default', 'farm', {});
  assert.equal(await supervisor.stop('default'), true);
  assert.deepEqual(signals, [[-4242, 'SIGINT'], [-4242, 'SIGTERM']]);
});

test('failed exit after healthy uptime resets the recovery attempt quota', () => {
  const child = fakeChild();
  const supervisor = new ProcessSupervisor({
    pythonPath: '/venv/python', farmScript: '/farm.py', chessScript: '/chess.py',
    spawnImpl: () => child,
    healthyUptimeMs: 1000,
    maxRecoveryAttempts: 3,
  });
  supervisor.start('default', 'chess', { recoveryAttempt: 2 });
  const record = supervisor.records.get('default');
  assert.equal(record.recoveryAttempt, 2);
  // Simulate a worker that ran healthy well past the threshold before failing.
  record.startedAt = new Date(Date.now() - 60_000).toISOString();
  child.stdout.write('Error: HTTP 500\n');
  child.emit('close', 2, null);
  assert.equal(record.status, 'failed');
  assert.equal(record.recoveryAttempt, 0, 'healthy uptime must reset spaced-out flake quota');
});

test('failed exit before healthy uptime keeps incrementing the recovery attempt quota', () => {
  const child = fakeChild();
  const supervisor = new ProcessSupervisor({
    pythonPath: '/venv/python', farmScript: '/farm.py', chessScript: '/chess.py',
    spawnImpl: () => child,
    healthyUptimeMs: 60_000,
    maxRecoveryAttempts: 3,
  });
  supervisor.start('default', 'chess', { recoveryAttempt: 1 });
  const record = supervisor.records.get('default');
  child.stdout.write('Error: HTTP 500\n');
  child.emit('close', 2, null);
  assert.equal(record.status, 'failed');
  assert.equal(record.recoveryAttempt, 1, 'quick crash loop must not reset the quota');
});
