import test from 'node:test';
import assert from 'node:assert/strict';
import { mkdtemp, writeFile, mkdir } from 'node:fs/promises';
import { tmpdir } from 'node:os';
import path from 'node:path';
import { readBudgetLedger, readChessStats, summarizeHistoryFile } from '../src/chessStats.js';

async function tempDataDir() {
  return mkdtemp(path.join(tmpdir(), 'urko-stats-'));
}

test('summarizeHistoryFile aggregates results, gold, opponent type, and recent window', async () => {
  const dir = await tempDataDir();
  const file = path.join(dir, 'chess-history.default.jsonl');
  const records = [
    { ts: '1', game_id: '1', status: 'finished', result: 'win', gold_delta: 50000, moves: 18, opponent_bot: false, motivo: 'mate', bet: 50000 },
    { ts: '2', game_id: '2', status: 'finished', result: 'draw', gold_delta: 0, moves: 72, opponent_bot: false, motivo: 'tablas_repeticion', bet: 50000 },
    { ts: '3', game_id: '3', status: 'finished', result: 'loss', gold_delta: -50000, moves: 30, opponent_bot: true, motivo: 'tiempo', bet: 50000 },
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
  // Extended aggregates: moves only from finished games (18+72+30)/3 = 40.
  assert.equal(stats.totalMoves, 120);
  assert.equal(stats.finishedMovesGames, 3);
  assert.equal(stats.avgMoves, 40);
  // Ending-reason histogram.
  assert.deepEqual(stats.byMotivo, { mate: 1, tablas_repeticion: 1, tiempo: 1 });
  // Gold extremes.
  assert.equal(stats.bestGold.gold_delta, 50000);
  assert.equal(stats.bestGold.result, 'win');
  assert.equal(stats.worstGold.gold_delta, -50000);
  assert.equal(stats.worstGold.motivo, 'tiempo');
  // Per-game detail window, newest first.
  assert.equal(stats.lastGames.length, 4);
  assert.equal(stats.lastGames[0].game_id, '4');
  assert.equal(stats.lastGames[3].game_id, '1');
  assert.equal(stats.lastGames[3].motivo, 'mate');
  assert.equal(stats.lastGames[3].moves, 18);
});

test('summarizeHistoryFile surfaces a win that still lost Gold (lost on time)', async () => {
  const dir = await tempDataDir();
  const file = path.join(dir, 'chess-history.anomaly.jsonl');
  // Mirrors the real production anomaly: result=win, big negative gold, motivo=tiempo.
  await writeFile(file, JSON.stringify({
    game_id: '998447', status: 'finished', result: 'win', gold_delta: -339840, moves: 54, opponent_bot: false, motivo: 'tiempo', bet: 50000,
  }) + '\n');
  const stats = await summarizeHistoryFile(file);
  assert.equal(stats.wins, 1);
  assert.equal(stats.netGold, -339840);
  assert.equal(stats.worstGold.gold_delta, -339840);
  assert.equal(stats.worstGold.result, 'win');
  assert.equal(stats.lastGames[0].motivo, 'tiempo');
});

test('summarizeHistoryFile caps per-game detail at 20 newest games', async () => {
  const dir = await tempDataDir();
  const file = path.join(dir, 'chess-history.big.jsonl');
  const records = Array.from({ length: 30 }, (_, index) => ({
    game_id: String(index + 1), status: 'finished', result: 'win', gold_delta: 10000, moves: 20, motivo: 'mate',
  }));
  await writeFile(file, records.map((record) => JSON.stringify(record)).join('\n') + '\n');
  const stats = await summarizeHistoryFile(file);
  assert.equal(stats.games, 30);
  assert.equal(stats.lastGames.length, 20);
  assert.equal(stats.lastGames[0].game_id, '30'); // newest first
  assert.equal(stats.lastGames[19].game_id, '11'); // oldest kept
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

test('readBudgetLedger reads the fail-closed campaign ledger, or null when absent', async () => {
  const dir = await tempDataDir();
  await mkdir(dir, { recursive: true });
  await writeFile(
    path.join(dir, '.chess-state.default.json'),
    JSON.stringify({ version: 1, games_claimed: 142, games_completed: 140, active_game_id: '999272' }),
  );
  const ledger = await readBudgetLedger(dir, 'default');
  assert.deepEqual(ledger, { gamesClaimed: 142, gamesCompleted: 140, activeGameId: '999272' });
  assert.equal(await readBudgetLedger(dir, 'missing'), null);
  await writeFile(path.join(dir, '.chess-state.broken.json'), 'not-json');
  assert.equal(await readBudgetLedger(dir, 'broken'), null);
});

test('readChessStats attaches the budget ledger to each account', async () => {
  const dir = await tempDataDir();
  await mkdir(dir, { recursive: true });
  await writeFile(path.join(dir, 'chess-history.default.jsonl'), '{"result":"win","gold_delta":1,"moves":20,"motivo":"mate"}\n');
  await writeFile(path.join(dir, '.chess-state.default.json'), JSON.stringify({ games_claimed: 5, games_completed: 4, active_game_id: null }));
  const { accounts } = await readChessStats(dir, ['default']);
  assert.equal(accounts[0].budget.gamesClaimed, 5);
  assert.equal(accounts[0].budget.gamesCompleted, 4);
  assert.equal(accounts[0].budget.activeGameId, null);
});
