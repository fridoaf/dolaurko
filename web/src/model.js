export const EM_DASH = '—'
export const CHESS_BETS = [3000, 5000, 10000, 20000, 30000, 50000, 100000]

const firstDefined = (...values) => values.find((value) => value !== undefined && value !== null)

export function finiteNumber(value) {
  if (value === '' || value === null || value === undefined) return null
  const normalized = typeof value === 'string' ? value.replaceAll(',', '').trim() : value
  const number = Number(normalized)
  return Number.isFinite(number) ? number : null
}

export function normalizeList(payload, key) {
  if (Array.isArray(payload)) return payload
  if (Array.isArray(payload?.[key])) return payload[key]
  if (Array.isArray(payload?.data)) return payload.data
  if (Array.isArray(payload?.data?.[key])) return payload.data[key]
  return []
}

export function normalizeProcesses(payload) {
  return normalizeList(payload, 'processes').map((raw, index) => {
    const accounts = Array.isArray(raw?.accounts)
      ? raw.accounts.map(String)
      : [firstDefined(raw?.account, raw?.accountName, raw?.name)].filter(Boolean).map(String)
    return {
      ...raw,
      id: String(firstDefined(raw?.id, raw?.pid, raw?.processId, `${accounts.join('-') || 'process'}-${index}`)),
      accounts,
      mode: firstDefined(raw?.mode, raw?.type, raw?.command),
      status: firstDefined(raw?.status, raw?.state, raw?.running === true ? 'RUNNING' : undefined),
      pid: firstDefined(raw?.pid, raw?.processId),
      startedAt: firstDefined(raw?.startedAt, raw?.started_at, raw?.startTime),
      phase: firstDefined(raw?.phase, raw?.activityPhase),
      recovery: raw?.recovery ?? null,
    }
  })
}

const TERMINAL_PROCESS_STATUSES = ['STOPPED', 'EXITED', 'DONE']

export function isActiveProcess(processItem) {
  return !TERMINAL_PROCESS_STATUSES.includes(String(processItem?.status ?? '').toUpperCase())
}

export function processForAccount(processes, accountName) {
  return processes.find((process) => process.accounts.includes(accountName) && isActiveProcess(process)) || null
}

export function isAuthMutationBlocked(account) {
  return ['STARTING', 'RUNNING', 'STOPPING'].includes(String(account?.process?.status || '').toUpperCase())
}

export function normalizeAccounts(payload, processes = []) {
  return normalizeList(payload, 'accounts').map((raw, index) => {
    const state = raw?.state && typeof raw.state === 'object' ? raw.state : {}
    const rawName = firstDefined(raw?.name, raw?.account, raw?.id)
    const name = rawName === undefined ? EM_DASH : String(rawName)
    const process = processForAccount(processes, name)
    return {
      ...raw,
      key: String(firstDefined(raw?.id, rawName, `unidentified-${index}`)),
      name,
      operable: rawName !== undefined,
      error: firstDefined(raw?.error, state?.error),
      gold: finiteNumber(firstDefined(state?.gold, raw?.gold, state?.balance?.gold)),
      urko: finiteNumber(firstDefined(state?.urko, raw?.urko, state?.balance?.urko)),
      energy: finiteNumber(firstDefined(state?.energy, raw?.energy, state?.currentEnergy)),
      maxEnergy: finiteNumber(firstDefined(state?.maxEnergy, state?.max_energy, raw?.maxEnergy, raw?.max_energy, state?.energyLimit)),
      status: firstDefined(state?.status, raw?.status, raw?.error ? 'ERROR' : undefined),
      process,
      rawState: Object.keys(state).length ? state : null,
    }
  })
}

export function normalizeLogs(payload) {
  const source = Array.isArray(payload)
    ? payload
    : firstDefined(payload?.logs, payload?.lines, payload?.data?.logs, payload?.data?.lines, payload?.data, [])
  if (typeof source === 'string') return source.split(/\r?\n/).filter(Boolean)
  if (!Array.isArray(source)) return []
  return source.map((line) => {
    if (typeof line === 'string') return line
    return String(firstDefined(line?.line, line?.message, line?.text, JSON.stringify(line)))
  })
}

export function normalizeLogEntries(payload) {
  const source = Array.isArray(payload) ? payload : firstDefined(payload?.logs, payload?.data?.logs, [])
  if (!Array.isArray(source)) return []
  return source.map((entry, index) => typeof entry === 'string'
    ? { id: `log-${index}`, account: EM_DASH, timestamp: null, line: entry }
    : {
        id: String(firstDefined(entry?.id, `${entry?.account || 'log'}-${entry?.timestamp || index}-${index}`)),
        account: String(firstDefined(entry?.account, entry?.accountName, EM_DASH)),
        timestamp: firstDefined(entry?.timestamp, entry?.time, null),
        line: String(firstDefined(entry?.line, entry?.message, entry?.text, '')),
      }).filter((entry) => entry.line)
}

export function sessionAnalytics(entries = [], accounts = []) {
  const summary = { taps: 0, chessGames: 0, wins: 0, losses: 0, draws: 0, chessNetGold: 0, upgrades: 0 }
  const recent = []
  for (const entry of normalizeLogEntries(entries)) {
    const tap = entry.line.match(/Tap \+(\d+)/i)
    if (tap) {
      summary.taps += Number(tap[1])
      recent.push({ ...entry, kind: 'tap', label: `+${tap[1]} taps` })
    }
    const chess = entry.line.match(/Chess #\S+: finished\/(win|loss|draw).*?\(Δ\s*([+-]?[\d,]+)\)/i)
    if (chess) {
      const result = chess[1].toLowerCase()
      summary.chessGames += 1
      if (result === 'win') summary.wins += 1
      else if (result === 'loss') summary.losses += 1
      else summary.draws += 1
      const delta = Number(chess[2].replaceAll(',', ''))
      summary.chessNetGold += Number.isFinite(delta) ? delta : 0
      recent.push({ ...entry, kind: 'chess', label: `Chess ${result} · Δ ${chess[2]} Gold` })
    }
    if (/BOOST UPGRADED/i.test(entry.line)) {
      summary.upgrades += 1
      const name = entry.line.match(/BOOST UPGRADED\s*\|\s*([^|]+)/i)?.[1]?.trim()
      recent.push({ ...entry, kind: 'upgrade', label: name ? `Upgrade ${name}` : 'Booster upgraded' })
    }
    if (/^CHESS (?:QUEUED|SEARCHING|MATCHED|SESSION COMPLETE|QUEUE CANCELLED)/i.test(entry.line)) {
      recent.push({ ...entry, kind: 'queue', label: entry.line.split('|')[0].trim().replace('CHESS ', 'Chess ') })
    }
  }
  const maxGold = Math.max(0, ...accounts.map((account) => finiteNumber(account.gold) ?? 0))
  const accountBars = accounts.map((account) => {
    const gold = finiteNumber(account.gold)
    const energy = finiteNumber(account.energy)
    const maxEnergy = finiteNumber(account.maxEnergy)
    return {
      name: account.name,
      gold,
      goldPercent: gold === null || maxGold <= 0 ? 0 : Math.round((gold / maxGold) * 100),
      energy,
      maxEnergy,
      energyPercent: energy === null || maxEnergy === null || maxEnergy <= 0
        ? null
        : Math.max(0, Math.min(100, Math.round((energy / maxEnergy) * 100))),
    }
  })
  return { ...summary, accountBars, recent: recent.reverse().slice(0, 8) }
}

export function formatMetric(value, options = {}) {
  const number = finiteNumber(value)
  if (number === null) return EM_DASH
  return new Intl.NumberFormat('id-ID', { maximumFractionDigits: 2, ...options }).format(number)
}

// Human-readable label for the server ending reason (`motivo`) stored per game.
// URKO emits Spanish reason codes; map the common ones and gracefully fall
// back to a de-slugged version of anything unknown.
const MOTIVO_LABELS = {
  mate: 'Skakmat',
  jaque_mate: 'Skakmat',
  tiempo: 'Kalah waktu',
  rendicion: 'Menyerah',
  abandono: 'Lawan kabur',
  tablas: 'Remis',
  tablas_repeticion: 'Remis (repetisi)',
  tablas_material: 'Remis (materi mati)',
  tablas_sin_comer: 'Remis (50 langkah)',
  tablas_acuerdo: 'Remis (sepakat)',
  ahogado: 'Remis (stalemate)',
}

export function motivoLabel(motivo) {
  if (!motivo) return EM_DASH
  const key = String(motivo).toLowerCase()
  return MOTIVO_LABELS[key] || key.replace(/_/g, ' ')
}

export function opponentLabel(opponentBot) {
  if (opponentBot === true) return 'Bot'
  if (opponentBot === false) return 'Manusia'
  return EM_DASH
}

// Normalize one account's extended chess stats coming from GET /api/chess/stats.
// Tolerates missing/legacy fields so an older backend never breaks the UI.
export function normalizeChessStats(payload) {
  const source = Array.isArray(payload) ? payload : normalizeList(payload, 'accounts')
  return source.map((raw) => {
    const wins = finiteNumber(raw?.wins) ?? 0
    const losses = finiteNumber(raw?.losses) ?? 0
    const draws = finiteNumber(raw?.draws) ?? 0
    const finishedGames = wins + losses + draws
    const netGold = finiteNumber(raw?.netGold) ?? 0
    const byMotivo = raw?.byMotivo && typeof raw.byMotivo === 'object' ? raw.byMotivo : {}
    const motivoBreakdown = Object.entries(byMotivo)
      .map(([motivo, count]) => ({ motivo, label: motivoLabel(motivo), count: finiteNumber(count) ?? 0 }))
      .filter((item) => item.count > 0)
      .sort((left, right) => right.count - left.count)
    const budgetRaw = raw?.budget && typeof raw.budget === 'object' ? raw.budget : null
    const budget = budgetRaw
      ? {
          gamesClaimed: finiteNumber(budgetRaw.gamesClaimed) ?? 0,
          gamesCompleted: finiteNumber(budgetRaw.gamesCompleted) ?? 0,
          activeGameId: budgetRaw.activeGameId ?? null,
        }
      : null
    const lastGames = Array.isArray(raw?.lastGames)
      ? raw.lastGames.map((game, index) => {
          const delta = finiteNumber(game?.gold_delta)
          const result = String(game?.result || 'unknown').toLowerCase()
          return {
            id: String(game?.game_id ?? `game-${index}`),
            gameId: game?.game_id ?? null,
            result,
            resultClass: resultSparkClass(result),
            goldDelta: delta,
            goldTone: delta === null || delta === 0 ? 'neutral' : delta > 0 ? 'positive' : 'error',
            moves: finiteNumber(game?.moves),
            opponentLabel: opponentLabel(typeof game?.opponent_bot === 'boolean' ? game.opponent_bot : null),
            motivo: game?.motivo ?? null,
            motivoLabel: motivoLabel(game?.motivo),
            bet: finiteNumber(game?.bet),
            // A win that still lost Gold (e.g. lost on time) is the key anomaly
            // the flat sparkline hides — flag it so the UI can highlight it.
            anomaly: result === 'win' && delta !== null && delta < 0,
          }
        })
      : []
    return {
      account: String(raw?.account ?? EM_DASH),
      games: finiteNumber(raw?.games) ?? 0,
      finished: finiteNumber(raw?.finished) ?? 0,
      wins,
      losses,
      draws,
      other: finiteNumber(raw?.other) ?? 0,
      finishedGames,
      winRate: finishedGames > 0 ? Math.round((wins / finishedGames) * 100) : null,
      netGold,
      netGoldTone: netGold < 0 ? 'error' : netGold > 0 ? 'positive' : 'neutral',
      avgMoves: finiteNumber(raw?.avgMoves),
      bestGold: raw?.bestGold ?? null,
      worstGold: raw?.worstGold ?? null,
      motivoBreakdown,
      budget,
      budgetPercent:
        budget && budget.gamesClaimed > 0
          ? Math.max(0, Math.min(100, Math.round((budget.gamesCompleted / budget.gamesClaimed) * 100)))
          : null,
      lastGames,
      lastResults: Array.isArray(raw?.lastResults) ? raw.lastResults : [],
      vsBot: raw?.vsBot ?? { games: 0, wins: 0, losses: 0, draws: 0 },
      vsHuman: raw?.vsHuman ?? { games: 0, wins: 0, losses: 0, draws: 0 },
      anomalyCount: lastGames.filter((game) => game.anomaly).length,
    }
  })
}

function resultSparkClass(result) {
  if (result === 'win') return 'spark--win'
  if (result === 'loss') return 'spark--loss'
  if (result === 'draw') return 'spark--draw'
  return 'spark--other'
}

export function aggregateAccounts(accounts, processes) {
  const sumKnown = (key) => {
    const known = accounts.map((account) => account[key]).filter((value) => finiteNumber(value) !== null)
    return known.length ? known.reduce((sum, value) => sum + finiteNumber(value), 0) : null
  }
  return {
    accountCount: accounts.length,
    activeProcessCount: processes.filter(isActiveProcess).length,
    gold: sumKnown('gold'),
    urko: sumKnown('urko'),
    energy: sumKnown('energy'),
    maxEnergy: sumKnown('maxEnergy'),
  }
}

const numberOrZero = (value) => finiteNumber(value) ?? 0

export function buildFarmOptions(form) {
  return {
    dryRun: Boolean(form.dryRun),
    stateOnly: Boolean(form.stateOnly),
    durationMinutes: numberOrZero(form.duration),
    maxTaps: numberOrZero(form.maxTaps),
    speedMultiplier: numberOrZero(form.speed),
    reserveEnergy: numberOrZero(form.reserveEnergy),
    pollSeconds: numberOrZero(form.poll),
    dust: Boolean(form.dust),
    dustTask: Boolean(form.dustTask),
    freeWheel: Boolean(form.freeWheel),
    autoUpgrade: Boolean(form.autoUpgrade),
    chessGames: numberOrZero(form.chessGames),
    chessBet: numberOrZero(form.chessBet),
    chessReserveGold: numberOrZero(form.chessReserveGold),
    chessThinkSeconds: numberOrZero(form.chessThink),
  }
}

export function buildChessOptions(form) {
  const bet = numberOrZero(form.bet)
  if (!CHESS_BETS.includes(bet)) throw new Error('Pilihan taruhan Chess tidak valid.')
  const result = {
    games: numberOrZero(form.games),
    bet,
    reserveGold: numberOrZero(form.reserveGold),
    threads: numberOrZero(form.threads),
    hashMb: numberOrZero(form.hashMb),
    thinkSeconds: numberOrZero(form.think),
    pollSeconds: numberOrZero(form.poll),
    gameTimeoutMinutes: numberOrZero(form.timeout),
    dryRun: Boolean(form.dryRun),
  }
  const engine = String(form.engine || '').trim()
  if (engine) result.engine = engine
  return result
}
