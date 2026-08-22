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
