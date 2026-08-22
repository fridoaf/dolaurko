import test from 'node:test';
import assert from 'node:assert/strict';
import { mkdtemp, writeFile, mkdir } from 'node:fs/promises';
import { tmpdir } from 'node:os';
import path from 'node:path';
import { readChessStats, summarizeHistoryFile } from '../src/chessStats.js';

async function tempDataDir() {
  return mkdtemp(path.join(tmpdir(), 'urko-stats-'));
}

test('summarizeHistoryFile aggregates results, gold, opponent type, and recent window', async () => {
  const dir = await tempDataDir();
  const file = path.join(dir, 'chess-history.default.jsonl');
  const records = [
    { ts: '1', game_id: '1', status: 'finished', result: 'win', gold_delta: 50000, opponent_bot: false },
    { ts: '2', game_id: '2', status: 'finished', result: 'draw', gold_delta: 0, opponent_bot: false },
    { ts: '3', game_id: '3', status: 'finished', result: 'loss', gold_delta: -50000, opponent_bot: true },
    { ts: '4', game_id: '4', status: 'pending', result: 'timeout-left-active', gold_delta: 0 },
  ];
  await writeFile(file, records.map((record) => JSON.stringify(record)).join('\n') + '\n');
  const stats = await summarizeHistoryFile(file);
  assert.equal(stats.games, 4);
  assert.equal(stats.finished, 3);
  assert.equal(stats.wins, 1);
  assert.equal(stats.losses, 1);
  assert.equal(stats.draws, 1);
  assert.equal(stats.other, 1);
  assert.equal(stats.netGold, 0);
  assert.deepEqual(stats.vsBot, { games: 1, wins: 0, losses: 1, draws: 0 });
  assert.deepEqual(stats.vsHuman, { games: 2, wins: 1, losses: 0, draws: 1 });
  assert.deepEqual(stats.lastResults, ['win', 'draw', 'loss', 'timeout-left-active']);
});

test('summarizeHistoryFile skips malformed lines and missing files', async () => {
  const dir = await tempDataDir();
  const file = path.join(dir, 'chess-history.x.jsonl');
  await writeFile(file, 'not-json\n{"result":"win","gold_delta":100}\n');
  const stats = await summarizeHistoryFile(file);
  assert.equal(stats.games, 1);
  assert.equal(stats.wins, 1);
  assert.equal(stats.netGold, 100);
  const empty = await summarizeHistoryFile(path.join(dir, 'nope.jsonl'));
  assert.equal(empty.games, 0);
});

test('readChessStats discovers history files and filters requested accounts', async () => {
  const dir = await tempDataDir();
  await mkdir(dir, { recursive: true });
  await writeFile(path.join(dir, 'chess-history.default.jsonl'), '{"result":"win","gold_delta":1}\n');
  await writeFile(path.join(dir, 'chess-history.akun2.jsonl'), '{"result":"loss","gold_delta":-1}\n');
  await writeFile(path.join(dir, 'default'), 'credential-file');
  const all = await readChessStats(dir);
  assert.deepEqual(all.accounts.map((item) => item.account), ['akun2', 'default']);
  const filtered = await readChessStats(dir, ['default']);
  assert.equal(filtered.accounts.length, 1);
  assert.equal(filtered.accounts[0].wins, 1);
  const badName = await readChessStats(dir, ['../evil']);
  assert.equal(badName.accounts.length, 0);
});
