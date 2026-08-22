import { createReadStream } from 'node:fs';
import { readdir } from 'node:fs/promises';
import { createInterface } from 'node:readline';

const HISTORY_PATTERN = /^chess-history\.([A-Za-z0-9][A-Za-z0-9_-]{0,63})\.jsonl$/;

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
      if (Number.isFinite(delta)) stats.netGold += delta;
      if (record.status === 'finished') stats.finished += 1;
      const result = String(record.result || '').toLowerCase();
      if (result === 'win') stats.wins += 1;
      else if (result === 'loss') stats.losses += 1;
      else if (result === 'draw') stats.draws += 1;
      else stats.other += 1;
      const bucket = bucketFor(stats, typeof record.opponent_bot === 'boolean' ? record.opponent_bot : null);
      if (bucket) {
        bucket.games += 1;
        if (result === 'win') bucket.wins += 1;
        else if (result === 'loss') bucket.losses += 1;
        else if (result === 'draw') bucket.draws += 1;
      }
      stats.lastResults.push(result || 'unknown');
    }
  } catch (error) {
    if (error?.code !== 'ENOENT') throw error;
  }
  stats.lastResults = stats.lastResults.slice(-50);
  return stats;
}

export async function readChessStats(dataDirectory, accounts) {
  const names = Array.isArray(accounts) && accounts.length ? accounts : await discoverHistoryAccounts(dataDirectory);
  const results = [];
  for (const name of names) {
    if (!/^[A-Za-z0-9][A-Za-z0-9_-]{0,63}$/.test(name)) continue;
    const stats = await summarizeHistoryFile(`${dataDirectory}/chess-history.${name}.jsonl`);
    results.push({ ...stats, account: name });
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
