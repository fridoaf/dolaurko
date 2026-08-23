import { describe, expect, it } from 'vitest'
import {
  aggregateAccounts,
  buildChessOptions,
  buildFarmOptions,
  normalizeAccounts,
  normalizeChessStats,
  normalizeLogs,
  normalizeProcesses,
  isActiveProcess,
  isAuthMutationBlocked,
  sessionAnalytics,
} from './model.js'

describe('normalisasi kontrak API', () => {
  it('menerima account wrapper dan field state snake/camel case', () => {
    const processes = normalizeProcesses({ processes: [{ pid: 91, account: 'default', type: 'farm', state: 'RUNNING' }] })
    const accounts = normalizeAccounts({ accounts: [{ name: 'default', state: { gold: '12,500', urko: 2.5, energy: 90, max_energy: 120 } }] }, processes)

    expect(accounts[0]).toMatchObject({
      name: 'default',
      gold: 12500,
      urko: 2.5,
      energy: 90,
      maxEnergy: 120,
    })
    expect(accounts[0].process.pid).toBe(91)
  })

  it('tidak mengubah state yang hilang menjadi nilai palsu', () => {
    const [account] = normalizeAccounts({ accounts: [{ name: 'akun2' }] })
    expect(account.gold).toBeNull()
    expect(account.energy).toBeNull()
    expect(account.status).toBeUndefined()
  })

  it('menandai account tanpa identitas sebagai tidak operable', () => {
    const [account] = normalizeAccounts({ accounts: [{}] })
    expect(account.name).toBe('—')
    expect(account.operable).toBe(false)
  })

  it('menjumlahkan hanya field numerik yang diketahui', () => {
    const result = aggregateAccounts([
      { gold: 100, urko: null, energy: 10, maxEnergy: 20 },
      { gold: null, urko: null, energy: null, maxEnergy: null },
    ], [{ status: 'RUNNING' }, { status: 'DONE' }])
    expect(result).toMatchObject({ gold: 100, urko: null, energy: 10, maxEnergy: 20, activeProcessCount: 1 })
  })

  it('menerima string maupun array untuk logs', () => {
    expect(normalizeLogs({ logs: 'one\ntwo' })).toEqual(['one', 'two'])
    expect(normalizeLogs({ lines: [{ message: 'ready' }] })).toEqual(['ready'])
  })
})

describe('analytics sesi dari event aman', () => {
  it('meringkas taps, hasil Chess, delta Gold, upgrade, dan recent events', () => {
    const result = sessionAnalytics([
      { account: 'default', timestamp: '2026-08-16T08:00:00Z', line: 'Tap +120 (session 120) | gold=10,000' },
      { account: 'akun2', timestamp: '2026-08-16T08:01:00Z', line: 'Chess #9: finished/win, moves=13, Gold 80,000 → 83,000 (Δ +3,000)' },
      { account: 'default', timestamp: '2026-08-16T08:02:00Z', line: 'BOOST UPGRADED | Energy Lv.1→2 | cost=5,000 Gold' },
      { account: 'akun3', timestamp: '2026-08-16T08:03:00Z', line: 'Chess #10: finished/loss, moves=8, Gold 20,000 → 17,000 (Δ -3,000)' },
    ])
    expect(result).toMatchObject({ taps: 120, chessGames: 2, wins: 1, losses: 1, draws: 0, chessNetGold: 0, upgrades: 1 })
    expect(result.recent).toHaveLength(4)
    expect(result.recent[0]).toMatchObject({ account: 'akun3', kind: 'chess' })
  })

  it('meringkas lifecycle matchmaking tanpa membaca raw log', () => {
    const result = sessionAnalytics([
      { account: 'default', timestamp: '2026-08-16T08:00:00Z', line: 'CHESS QUEUED | account=default | waiting for local slot' },
      { account: 'default', timestamp: '2026-08-16T08:00:01Z', line: 'CHESS SEARCHING | account=default | local slot locked' },
      { account: 'default', timestamp: '2026-08-16T08:00:02Z', line: 'CHESS MATCHED | game=99 | local matchmaking slot released' },
      { account: 'default', timestamp: '2026-08-16T08:00:03Z', line: 'CHESS SESSION COMPLETE | account=default' },
    ])
    expect(result.recent.map((event) => event.label)).toEqual([
      'Chess SESSION COMPLETE', 'Chess MATCHED', 'Chess SEARCHING', 'Chess QUEUED',
    ])
  })

  it('menghitung tinggi Gold relatif dan energy sebagai persentase dibatasi', () => {
    const result = sessionAnalytics([], [
      { name: 'a', gold: 100, energy: 25, maxEnergy: 100 },
      { name: 'b', gold: 200, energy: 120, maxEnergy: 100 },
    ])
    expect(result.accountBars).toEqual([
      { name: 'a', gold: 100, goldPercent: 50, energy: 25, maxEnergy: 100, energyPercent: 25 },
      { name: 'b', gold: 200, goldPercent: 100, energy: 120, maxEnergy: 100, energyPercent: 100 },
    ])
  })
})

describe('payload kontrol', () => {
  it('menganggap hanya proses non-terminal sebagai aktif', () => {
    for (const status of ['starting', 'running', 'stopping', 'searching', 'playing']) {
      expect(isActiveProcess({ status })).toBe(true)
    }
    for (const status of ['STOPPED', 'exited', 'done', 'EXITED']) {
      expect(isActiveProcess({ status })).toBe(false)
    }
    expect(isActiveProcess({})).toBe(true)
    expect(isActiveProcess(null)).toBe(true)
  })

  it('memblokir mutasi auth hanya selama proses aktif atau transisi', () => {
    for (const status of ['starting', 'RUNNING', 'stopping']) {
      expect(isAuthMutationBlocked({ process: { status } })).toBe(true)
    }
    for (const status of ['stopped', 'exited', 'done', 'failed', undefined]) {
      expect(isAuthMutationBlocked({ process: status ? { status } : null })).toBe(false)
    }
  })

  it('membangun semua opsi farming termasuk chess pre-farm', () => {
    expect(buildFarmOptions({
      dryRun: false,
      stateOnly: false,
      duration: 60,
      maxTaps: 500,
      speed: 3,
      reserveEnergy: 40,
      poll: 60,
      dust: true,
      dustTask: false,
      freeWheel: true,
      autoUpgrade: false,
      chessGames: 2,
      chessBet: 5000,
      chessReserveGold: 10000,
      chessThink: 0.2,
    })).toEqual({
      dryRun: false,
      stateOnly: false,
      durationMinutes: 60,
      maxTaps: 500,
      speedMultiplier: 3,
      reserveEnergy: 40,
      pollSeconds: 60,
      dust: true,
      dustTask: false,
      freeWheel: true,
      autoUpgrade: false,
      chessGames: 2,
      chessBet: 5000,
      chessReserveGold: 10000,
      chessThinkSeconds: 0.2,
    })
  })

  it('membatasi bet Chess pada pilihan CLI resmi', () => {
    const form = {
      games: 1,
      bet: 3000,
      reserveGold: 50000,
      engine: ' /home/user/stockfish18 ',
      threads: 2,
      hashMb: 128,
      think: 1,
      poll: 1,
      timeout: 30,
      dryRun: true,
    }
    expect(buildChessOptions(form)).toEqual({
      games: 1,
      bet: 3000,
      reserveGold: 50000,
      engine: '/home/user/stockfish18',
      threads: 2,
      hashMb: 128,
      thinkSeconds: 1,
      pollSeconds: 1,
      gameTimeoutMinutes: 30,
      dryRun: true,
    })
    expect(buildChessOptions({ ...form, engine: '' })).not.toHaveProperty('engine')
    expect(() => buildChessOptions({ ...form, bet: 1234 })).toThrow('Pilihan taruhan Chess tidak valid.')
  })
})

describe('normalizeChessStats — kontrak /api/chess/stats yang diperluas', () => {
  it('menurunkan winRate, tone Gold, avgMoves, dan breakdown motivo', () => {
    const [stats] = normalizeChessStats({
      accounts: [{
        account: 'tohir',
        games: 4,
        finished: 3,
        wins: 2,
        losses: 1,
        draws: 0,
        netGold: -279840,
        avgMoves: 40.5,
        byMotivo: { mate: 2, tiempo: 1, tablas_repeticion: 3 },
        vsBot: { games: 0, wins: 0, losses: 0, draws: 0 },
        vsHuman: { games: 3, wins: 2, losses: 1, draws: 0 },
        lastResults: ['win', 'loss', 'win'],
      }],
    })
    expect(stats.winRate).toBe(67) // 2/3
    expect(stats.netGoldTone).toBe('error')
    expect(stats.avgMoves).toBe(40.5)
    // Diurutkan menurun berdasarkan count, dengan label ramah.
    expect(stats.motivoBreakdown[0]).toMatchObject({ motivo: 'tablas_repeticion', label: 'Remis (repetisi)', count: 3 })
    expect(stats.motivoBreakdown.map((item) => item.count)).toEqual([3, 2, 1])
  })

  it('menandai anomali: menang tapi Gold berkurang (kalah waktu)', () => {
    const [stats] = normalizeChessStats({
      accounts: [{
        account: 'tohir',
        wins: 1,
        losses: 0,
        draws: 0,
        netGold: -339840,
        lastGames: [
          { game_id: '998447', result: 'win', gold_delta: -339840, moves: 54, opponent_bot: false, motivo: 'tiempo', bet: 50000 },
          { game_id: '998177', result: 'win', gold_delta: 10000, moves: 18, opponent_bot: false, motivo: 'mate' },
        ],
      }],
    })
    expect(stats.anomalyCount).toBe(1)
    const [anomaly, normal] = stats.lastGames
    expect(anomaly).toMatchObject({ anomaly: true, goldTone: 'error', motivoLabel: 'Kalah waktu', opponentLabel: 'Manusia' })
    expect(normal).toMatchObject({ anomaly: false, goldTone: 'positive', motivoLabel: 'Skakmat' })
  })

  it('menghitung budgetPercent dari ledger campaign dan menoleransi tanpa ledger', () => {
    const [withBudget] = normalizeChessStats({ accounts: [{ account: 'a', budget: { gamesClaimed: 400, gamesCompleted: 100, activeGameId: '999' } }] })
    expect(withBudget.budgetPercent).toBe(25)
    expect(withBudget.budget.activeGameId).toBe('999')
    const [without] = normalizeChessStats({ accounts: [{ account: 'b' }] })
    expect(without.budget).toBeNull()
    expect(without.budgetPercent).toBeNull()
  })

  it('tidak pecah pada payload backend lama tanpa field baru', () => {
    const [stats] = normalizeChessStats({ accounts: [{ account: 'legacy', wins: 1, losses: 0, draws: 0, netGold: 5, lastResults: ['win'] }] })
    expect(stats.lastGames).toEqual([])
    expect(stats.motivoBreakdown).toEqual([])
    expect(stats.avgMoves).toBeNull()
    expect(stats.anomalyCount).toBe(0)
    expect(stats.winRate).toBe(100)
  })

  it('menerima array telanjang maupun pembungkus accounts', () => {
    expect(normalizeChessStats([{ account: 'x' }])).toHaveLength(1)
    expect(normalizeChessStats(null)).toEqual([])
  })
})
