import { createReadStream } from 'node:fs';
import { readFile, readdir } from 'node:fs/promises';
import { createInterface } from 'node:readline';

const HISTORY_PATTERN = /^chess-history\.([A-Za-z0-9][A-Za-z0-9_-]{0,63})\.jsonl$/;
// How many most-recent games to return in full detail for the dashboard table.
const RECENT_GAMES_LIMIT = 20;

function emptyStats(account) {
  return {
    account,
    games: 0,
    finished: 0,
    wins: 0,
    losses: 0,
    draws: 0,
    other: 0,
    netGold: 0,
    // --- extended aggregates (previously discarded) ---
    // Total submitted moves across finished games + derived average, so the
    // dashboard can show "how long games run" instead of only W/L/D.
    totalMoves: 0,
    finishedMovesGames: 0,
    // Ending-reason histogram (server `motivo`: mate, tiempo, tablas_*, ...).
    // This is what explains a "win" that still lost Gold (e.g. lost on time).
    byMotivo: {},
    // Biggest single-game swings so anomalies (a -339,840 "win") surface.
    bestGold: null,
    worstGold: null,
    // Last few games in full detail for a per-game table.
    lastGames: [],
    // Budget ledger from .chess-state.<account>.json (games_claimed/completed).
    budget: null,
    vsBot: { games: 0, wins: 0, losses: 0, draws: 0 },
    vsHuman: { games: 0, wins: 0, losses: 0, draws: 0 },
    lastResults: [],
  };
}

function bucketFor(stats, opponentBot) {
  if (opponentBot === true) return stats.vsBot;
  if (opponentBot === false) return stats.vsHuman;
  return null;
}

export async function summarizeHistoryFile(filePath) {
  const stats = emptyStats(null);
  const detailBuffer = [];
  const stream = createReadStream(filePath, { encoding: 'utf8' });
  const lines = createInterface({ input: stream, crlfDelay: Infinity });
  try {
    for await (const line of lines) {
      if (!line.trim()) continue;
      let record;
      try {
        record = JSON.parse(line);
      } catch {
        continue;
      }
      if (!record || typeof record !== 'object') continue;
      stats.games += 1;
      const delta = Number(record.gold_delta);
      const hasDelta = Number.isFinite(delta);
      if (hasDelta) stats.netGold += delta;
      if (record.status === 'finished') stats.finished += 1;
      const result = String(record.result || '').toLowerCase();
      if (result === 'win') stats.wins += 1;
      else if (result === 'loss') stats.losses += 1;
      else if (result === 'draw') stats.draws += 1;
      else stats.other += 1;

      // Moves: only count games that actually finished with a numeric count.
      const moves = Number(record.moves);
      if (record.status === 'finished' && Number.isFinite(moves)) {
        stats.totalMoves += moves;
        stats.finishedMovesGames += 1;
      }

      // Ending reason histogram.
      const motivo = record.motivo == null ? null : String(record.motivo);
      if (motivo) stats.byMotivo[motivo] = (stats.byMotivo[motivo] || 0) + 1;

      // Biggest gold swings (win/loss extremes), useful for spotting anomalies.
      if (hasDelta) {
        if (stats.bestGold === null || delta > stats.bestGold.gold_delta) {
          stats.bestGold = { game_id: record.game_id ?? null, gold_delta: delta, result, motivo };
        }
        if (stats.worstGold === null || delta < stats.worstGold.gold_delta) {
          stats.worstGold = { game_id: record.game_id ?? null, gold_delta: delta, result, motivo };
        }
      }

      const opponentBot = typeof record.opponent_bot === 'boolean' ? record.opponent_bot : null;
      const bucket = bucketFor(stats, opponentBot);
      if (bucket) {
        bucket.games += 1;
        if (result === 'win') bucket.wins += 1;
        else if (result === 'loss') bucket.losses += 1;
        else if (result === 'draw') bucket.draws += 1;
      }
      stats.lastResults.push(result || 'unknown');

      // Keep a rolling window of full per-game detail (file is append-order, so
      // the tail is the most recent). Store only safe, display-ready fields.
      detailBuffer.push({
        ts: record.ts == null ? null : String(record.ts),
        game_id: record.game_id == null ? null : String(record.game_id),
        status: record.status == null ? null : String(record.status),
        result: result || 'unknown',
        gold_delta: hasDelta ? delta : null,
        moves: Number.isFinite(moves) ? moves : null,
        opponent_bot: opponentBot,
        motivo,
        bet: Number.isFinite(Number(record.bet)) ? Number(record.bet) : null,
      });
      if (detailBuffer.length > RECENT_GAMES_LIMIT) detailBuffer.shift();
    }
  } catch (error) {
    if (error?.code !== 'ENOENT') throw error;
  }
  stats.lastResults = stats.lastResults.slice(-50);
  // Newest first so the UI can render the table top-down.
  stats.lastGames = detailBuffer.slice().reverse();
  stats.avgMoves = stats.finishedMovesGames > 0
    ? Math.round((stats.totalMoves / stats.finishedMovesGames) * 10) / 10
    : null;
  return stats;
}

// Read the fail-closed budget ledger urko_chess.py maintains per account.
// Returns null when absent/unreadable so the dashboard simply omits it.
export async function readBudgetLedger(dataDirectory, account) {
  const file = `${dataDirectory}/.chess-state.${account}.json`;
  try {
    const raw = JSON.parse(await readFile(file, 'utf8'));
    if (!raw || typeof raw !== 'object') return null;
    return {
      gamesClaimed: Number.isFinite(Number(raw.games_claimed)) ? Number(raw.games_claimed) : 0,
      gamesCompleted: Number.isFinite(Number(raw.games_completed)) ? Number(raw.games_completed) : 0,
      activeGameId: raw.active_game_id == null ? null : String(raw.active_game_id),
    };
  } catch {
    return null;
  }
}

export async function readChessStats(dataDirectory, accounts) {
  const names = Array.isArray(accounts) && accounts.length ? accounts : await discoverHistoryAccounts(dataDirectory);
  const results = [];
  for (const name of names) {
    if (!/^[A-Za-z0-9][A-Za-z0-9_-]{0,63}$/.test(name)) continue;
    const stats = await summarizeHistoryFile(`${dataDirectory}/chess-history.${name}.jsonl`);
    stats.account = name;
    stats.budget = await readBudgetLedger(dataDirectory, name);
    results.push(stats);
  }
  return { accounts: results };
}

async function discoverHistoryAccounts(dataDirectory) {
  let entries;
  try {
    entries = await readdir(dataDirectory);
  } catch {
    return [];
  }
  return entries
    .map((entry) => entry.match(HISTORY_PATTERN)?.[1])
    .filter(Boolean)
    .sort();
}
