<script setup>
import { computed, nextTick, onBeforeUnmount, onMounted, reactive, ref, watch } from 'vue'
import {
  PhArrowClockwise,
  PhChartBar,
  PhCaretDown,
  PhCaretRight,
  PhCheck,
  PhCircleNotch,
  PhCloudSlash,
  PhCommand,
  PhInfo,
  PhKey,
  PhNotePencil,
  PhPlus,
  PhPlay,
  PhPulse,
  PhStop,
  PhTerminalWindow,
  PhTrash,
  PhUsersThree,
  PhWarning,
  PhX,
} from '@phosphor-icons/vue'
import { api } from './api.js'
import {
  CHESS_BETS,
  EM_DASH,
  aggregateAccounts,
  buildChessOptions,
  buildFarmOptions,
  formatMetric,
  isActiveProcess,
  isAuthMutationBlocked,
  normalizeAccounts,
  normalizeChessStats,
  normalizeLogEntries,
  normalizeLogs,
  normalizeProcesses,
  sessionAnalytics,
} from './model.js'

const loading = ref(true)
const refreshing = ref(false)
const pageError = ref('')
const actionError = ref('')
const actionBusy = ref('')
const health = ref(null)
const accountsPayload = ref(null)
const processItems = ref([])
const selected = ref(new Set())
const activeMode = ref('farm')
const logAccount = ref('')
const logs = ref([])
const logsLoading = ref(false)
const logsError = ref('')
const analyticsEntries = ref([])
const logsOpen = ref(false)
const sseState = ref('connecting')
const lastSync = ref(null)
const detailAccount = ref(null)
const detailDialog = ref(null)
const logViewport = ref(null)
const authDialog = ref(null)
const removeDialog = ref(null)
const authNotice = ref(null)
const authBusy = ref(false)
const removeTarget = ref(null)
const authForm = reactive({ mode: 'add', account: '', url: '' })
const chessStats = ref([])
const expandedChessAccount = ref('')
let source = null
let refreshTimer = null
let logTimer = null

const farm = reactive({
  dryRun: false,
  stateOnly: false,
  duration: 0,
  maxTaps: 0,
  speed: 3,
  reserveEnergy: 0,
  poll: 60,
  dust: true,
  dustTask: true,
  freeWheel: true,
  autoUpgrade: true,
  chessGames: 0,
  chessBet: 3000,
  chessReserveGold: 0,
  chessThink: 1,
})

// Biarkan kosong supaya worker memakai auto-discovery find_stockfish():
// ~/.local/bin/stockfish18 → /usr/games/stockfish → /usr/bin/stockfish → `stockfish` di PATH.
// Jangan hardcode path mesin tertentu (mis. /home/<user>/...) karena di Docker beda.
const STOCKFISH_PATH = ''

const chess = reactive({
  games: 1,
  bet: 3000,
  reserveGold: 0,
  engine: STOCKFISH_PATH,
  threads: 2,
  hashMb: 128,
  think: 1,
  poll: 1,
  timeout: 30,
  dryRun: false,
})

const recoveryConfig = reactive({ maxRecoveryAttempts: 3 })
const recoverySaving = ref(false)
const recoveryNotice = ref('')

async function loadRecovery() {
  try {
    const data = await api.getRecovery()
    recoveryConfig.maxRecoveryAttempts = data.maxRecoveryAttempts ?? 3
  } catch { /* ignore */ }
}

async function loadChessStats() {
  try {
    const data = await api.chessStats()
    chessStats.value = normalizeChessStats(data)
  } catch {
    // Persistent stats are secondary; keep controls available without them.
  }
}

function winRateText(stats) {
  if (stats.winRate === null) return EM_DASH
  return `${stats.winRate}%`
}

function resultSparkClass(result) {
  if (result === 'win') return 'spark--win'
  if (result === 'loss') return 'spark--loss'
  if (result === 'draw') return 'spark--draw'
  return 'spark--other'
}

function toggleChessDetail(account) {
  expandedChessAccount.value = expandedChessAccount.value === account ? '' : account
}

function signedGold(value) {
  if (value === null || value === undefined) return EM_DASH
  return `${value > 0 ? '+' : ''}${formatMetric(value)}`
}

async function saveRecovery() {
  recoverySaving.value = true
  recoveryNotice.value = ''
  try {
    const data = await api.updateRecovery(recoveryConfig.maxRecoveryAttempts)
    recoveryConfig.maxRecoveryAttempts = data.maxRecoveryAttempts
    recoveryNotice.value = 'Tersimpan.'
  } catch (error) {
    recoveryNotice.value = error.message || 'Gagal menyimpan.'
  } finally {
    recoverySaving.value = false
  }
}

const accounts = computed(() => normalizeAccounts(accountsPayload.value, processItems.value))
const aggregate = computed(() => aggregateAccounts(accounts.value, processItems.value))
const operableAccounts = computed(() => accounts.value.filter((account) => account.operable))
const selectedNames = computed(() => operableAccounts.value.filter((account) => selected.value.has(account.name)).map((account) => account.name))
const allSelected = computed(() => operableAccounts.value.length > 0 && selectedNames.value.length === operableAccounts.value.length)
const serverOnline = computed(() => Boolean(health.value) && health.value?.ok !== false && health.value?.status !== 'error')
const serverLabel = computed(() => {
  if (loading.value) return 'Memeriksa server'
  if (!serverOnline.value) return 'Server tidak tersedia'
  return String(health.value?.status || 'Server siap')
})
const connectionLabel = computed(() => ({ open: 'Live tersambung', connecting: 'Live menghubungkan', error: 'Live terputus' }[sseState.value]))
const energyText = computed(() => {
  if (aggregate.value.energy === null) return EM_DASH
  const current = formatMetric(aggregate.value.energy)
  return aggregate.value.maxEnergy === null ? current : `${current} / ${formatMetric(aggregate.value.maxEnergy)}`
})
const analytics = computed(() => sessionAnalytics(analyticsEntries.value, accounts.value))
const chessQueue = computed(() => processItems.value.filter((process) => process.phase === 'chess-queued'))

function toggleAccount(name) {
  const next = new Set(selected.value)
  next.has(name) ? next.delete(name) : next.add(name)
  selected.value = next
}

function toggleAll() {
  selected.value = allSelected.value ? new Set() : new Set(operableAccounts.value.map((account) => account.name))
}

function reconcileSelection() {
  const available = new Set(operableAccounts.value.map((account) => account.name))
  selected.value = new Set([...selected.value].filter((name) => available.has(name)))
  if (!logAccount.value || !available.has(logAccount.value)) logAccount.value = operableAccounts.value[0]?.name || ''
}

async function loadData({ quiet = false } = {}) {
  if (quiet) refreshing.value = true
  else loading.value = true
  pageError.value = ''
  const results = await Promise.allSettled([api.health(), api.accounts(), api.processes()])
  const [healthResult, accountsResult, processesResult] = results

  health.value = healthResult.status === 'fulfilled' ? healthResult.value : null
  if (processesResult.status === 'fulfilled') processItems.value = normalizeProcesses(processesResult.value)
  if (accountsResult.status === 'fulfilled') {
    const listed = normalizeAccounts(accountsResult.value)
    const previous = new Map(normalizeAccounts(accountsPayload.value).map((item) => [item.name, item]))
    const active = new Set(
      processItems.value
        .filter(isActiveProcess)
        .flatMap((item) => item.accounts)
    )
    const idleNames = listed.map((item) => item.name).filter((name) => !active.has(name))
    let live = []
    if (idleNames.length) {
      try {
        live = normalizeAccounts(await api.status(idleNames))
      } catch (error) {
        pageError.value = error.message || 'State akun idle tidak dapat dibaca.'
      }
    }
    const liveMap = new Map(live.map((item) => [item.name, item]))
    accountsPayload.value = {
      accounts: listed.map(({ name }) => ({ ...previous.get(name), ...liveMap.get(name), name })),
    }
  }

  const failures = results.filter((result) => result.status === 'rejected')
  if (failures.length) {
    const messages = [...new Set(failures.map((result) => result.reason?.message || 'API tidak dapat dibaca.'))]
    pageError.value = failures.length > 1 && messages.length === 1
      ? `${failures.length} endpoint gagal: ${messages[0]}`
      : messages.join(' ')
  }
  lastSync.value = new Date()
  reconcileSelection()
  try {
    analyticsEntries.value = normalizeLogEntries(await api.allLogs())
  } catch {
    // Analytics is secondary; process controls remain available without it.
  }
  loadRecovery()
  loadChessStats()
  loading.value = false
  refreshing.value = false
}

function scheduleRefresh({ includeLogs = false } = {}) {
  window.clearTimeout(refreshTimer)
  refreshTimer = window.setTimeout(() => loadData({ quiet: true }), 180)
  if (includeLogs && logAccount.value) {
    window.clearTimeout(logTimer)
    logTimer = window.setTimeout(() => loadLogs({ quiet: true }), 220)
  }
}

function parseEvent(event) {
  try {
    return JSON.parse(event.data)
  } catch {
    return { message: event.data }
  }
}

function applyLogState(account, line) {
  const current = normalizeAccounts(accountsPayload.value)
  const index = current.findIndex((item) => item.name === account)
  if (index < 0) return
  const state = line.match(/gold=([\d,]+).*?urko=([\d.]+).*?energy=(\d+)\/(\d+).*?gold\/click=([\d.]+).*?level=(\S+)/i)
  const next = { ...current[index] }
  if (state) Object.assign(next, {
    gold: Number(state[1].replaceAll(',', '')),
    urko: Number(state[2]),
    energy: Number(state[3]),
    maxEnergy: Number(state[4]),
    goldPerClick: Number(state[5]),
    level: state[6],
  })
  if (/Tap \+/.test(line)) next.status = 'TAPPING'
  else if (/COOLDOWN|Menunggu regenerasi/.test(line)) next.status = 'COOLDOWN'
  else if (/Initial state|Refreshed|ENERGY FULL/.test(line)) next.status = 'READY'
  else if (/Selesai/.test(line)) next.status = 'DONE'
  else if (/error|gagal|ditolak/i.test(line)) next.status = 'ERROR'
  current[index] = next
  accountsPayload.value = { accounts: current }
}

function handleEvent(event) {
  const payload = parseEvent(event)
  const account = payload?.account || payload?.accountName || payload?.name
  const line = payload?.line || payload?.message || payload?.text
  if (account === logAccount.value && line) {
    logs.value = [...logs.value.slice(-499), String(line)]
    nextTick(() => {
      if (logViewport.value) logViewport.value.scrollTop = logViewport.value.scrollHeight
    })
  }
  if (account && line) {
    analyticsEntries.value = [...analyticsEntries.value.slice(-1999), {
      id: `${account}-${payload?.timestamp || Date.now()}-${analyticsEntries.value.length}`,
      account: String(account),
      timestamp: payload?.timestamp || new Date().toISOString(),
      line: String(line),
    }]
    applyLogState(account, String(line))
  }
  if (!line) scheduleRefresh({ includeLogs: true })
}

function connectEvents() {
  if (!('EventSource' in window)) {
    sseState.value = 'error'
    return
  }
  source?.close()
  sseState.value = 'connecting'
  source = new EventSource('/api/events')
  source.onopen = () => { sseState.value = 'open' }
  source.onerror = () => { sseState.value = 'error' }
  source.onmessage = handleEvent
  ;['account', 'accounts', 'state', 'process', 'processes', 'log'].forEach((type) => source.addEventListener(type, handleEvent))
}

async function loadLogs({ quiet = false } = {}) {
  if (!logAccount.value) {
    logs.value = []
    return
  }
  if (!quiet) logsLoading.value = true
  logsError.value = ''
  try {
    logs.value = normalizeLogs(await api.logs(logAccount.value))
    await nextTick()
    if (logViewport.value) logViewport.value.scrollTop = logViewport.value.scrollHeight
  } catch (error) {
    logsError.value = error.message || 'Log tidak dapat dimuat.'
  } finally {
    logsLoading.value = false
  }
}

async function runAction(label, operation) {
  if (!selectedNames.value.length) {
    actionError.value = 'Pilih sedikitnya satu akun sebelum menjalankan perintah.'
    return
  }
  actionBusy.value = label
  actionError.value = ''
  try {
    await operation()
    await loadData({ quiet: true })
  } catch (error) {
    actionError.value = error.message || 'Perintah gagal dijalankan. Periksa server lalu coba lagi.'
  } finally {
    actionBusy.value = ''
  }
}

function startFarm() {
  return runAction('farm', () => api.farm(selectedNames.value, buildFarmOptions(farm)))
}

function startChess() {
  return runAction('chess', () => api.chess(selectedNames.value, buildChessOptions(chess)))
}

function stopSelected() {
  return runAction('stop', () => api.stop(selectedNames.value))
}

function setMode(mode) {
  activeMode.value = mode
  nextTick(() => document.getElementById(`tab-${mode}`)?.focus({ preventScroll: true }))
}

function onTabKey(event) {
  if (!['ArrowLeft', 'ArrowRight'].includes(event.key)) return
  event.preventDefault()
  setMode(activeMode.value === 'farm' ? 'chess' : 'farm')
}

function openDetails(account) {
  detailAccount.value = account
  nextTick(() => detailDialog.value?.showModal())
}

function closeDetails() {
  detailDialog.value?.close()
  detailAccount.value = null
}

function closeOnBackdrop(event) {
  if (event.target === detailDialog.value) closeDetails()
}

function clearAuthSecret() {
  authForm.url = ''
}

function showAuthNotice(tone, message) {
  authNotice.value = { tone, message }
}

function openAddAuth() {
  authForm.mode = 'add'
  authForm.account = ''
  clearAuthSecret()
  authNotice.value = null
  nextTick(() => authDialog.value?.showModal())
}

function openEditAuth(account) {
  if (isAuthMutationBlocked(account)) {
    showAuthNotice('error', 'Hentikan proses akun sebelum mengubah auth.')
    return
  }
  authForm.mode = 'edit'
  authForm.account = account.name
  clearAuthSecret()
  authNotice.value = null
  nextTick(() => authDialog.value?.showModal())
}

function closeAuthDialog() {
  clearAuthSecret()
  authDialog.value?.close()
}

function closeAuthOnBackdrop(event) {
  if (event.target === authDialog.value) closeAuthDialog()
}

async function submitAuth() {
  const accountName = String(authForm.account || '').trim()
  const url = authForm.url
  const existing = accounts.value.find((account) => account.name === accountName)
  if (existing && isAuthMutationBlocked(existing)) {
    clearAuthSecret()
    closeAuthDialog()
    showAuthNotice('error', 'Hentikan proses akun sebelum mengubah auth.')
    return
  }
  authBusy.value = true
  authNotice.value = null
  try {
    await api.saveAuth(accountName, url)
    closeAuthDialog()
    showAuthNotice('success', 'Auth akun berhasil disimpan.')
    await loadData({ quiet: true })
  } catch (error) {
    closeAuthDialog()
    showAuthNotice('error', error?.status === 409
      ? 'Hentikan proses akun sebelum mengubah auth.'
      : 'Auth gagal disimpan. Periksa nama akun dan URL, lalu coba lagi.')
  } finally {
    clearAuthSecret()
    authBusy.value = false
  }
}

function openRemoveAuth(account) {
  if (isAuthMutationBlocked(account)) {
    showAuthNotice('error', 'Hentikan proses akun sebelum menghapus auth.')
    return
  }
  removeTarget.value = account
  authNotice.value = null
  nextTick(() => removeDialog.value?.showModal())
}

function closeRemoveDialog() {
  removeDialog.value?.close()
  removeTarget.value = null
}

function closeRemoveOnBackdrop(event) {
  if (event.target === removeDialog.value) closeRemoveDialog()
}

async function confirmRemoveAuth() {
  const account = removeTarget.value
  if (!account) return
  if (isAuthMutationBlocked(accounts.value.find((item) => item.name === account.name) || account)) {
    closeRemoveDialog()
    showAuthNotice('error', 'Hentikan proses akun sebelum menghapus auth.')
    return
  }
  authBusy.value = true
  authNotice.value = null
  try {
    await api.removeAuth(account.name)
    closeRemoveDialog()
    showAuthNotice('success', 'Auth akun berhasil dihapus.')
    await loadData({ quiet: true })
  } catch (error) {
    closeRemoveDialog()
    showAuthNotice('error', error?.status === 409
      ? 'Hentikan proses akun sebelum menghapus auth.'
      : 'Auth gagal dihapus. Coba lagi setelah memeriksa status akun.')
  } finally {
    clearAuthSecret()
    authBusy.value = false
  }
}

function statusTone(status) {
  const value = String(status || '').toUpperCase()
  if (['ERROR', 'FAILED', 'CRASHED', 'AUTH'].some((item) => value.includes(item))) return 'error'
  if (['RUNNING', 'READY', 'TAPPING', 'ONLINE', 'ACTIVE', 'PLAYING'].some((item) => value.includes(item))) return 'positive'
  if (['STARTING', 'WAITING', 'QUEUED', 'SEARCHING', 'COOLDOWN', 'STOPPING', 'RETRY'].some((item) => value.includes(item))) return 'warning'
  return 'neutral'
}

function recoveryLabel(recovery) {
  if (!recovery?.action) return EM_DASH
  return String(recovery.action).replaceAll('_', ' ')
}

function recoveryTone(recovery) {
  if (!recovery?.action) return 'neutral'
  if (recovery.action === 'stop_needs_auth') return 'error'
  if (recovery.autoRestart) return 'warning'
  if (recovery.action === 'stop_needs_manual_review') return 'error'
  return 'warning'
}

function accountRecovery(processItems, accountName) {
  for (const process of processItems) {
    if (process.accounts?.includes(accountName) && process.recovery) return process.recovery
  }
  return null
}

function dateLabel(value) {
  if (!value) return EM_DASH
  const date = new Date(value)
  if (Number.isNaN(date.getTime())) return String(value)
  return new Intl.DateTimeFormat('id-ID', { dateStyle: 'short', timeStyle: 'medium' }).format(date)
}

watch(logAccount, () => loadLogs())
watch(accounts, reconcileSelection)

onMounted(async () => {
  await loadData()
  connectEvents()
  if (logAccount.value) await loadLogs()
})

onBeforeUnmount(() => {
  source?.close()
  window.clearTimeout(refreshTimer)
  window.clearTimeout(logTimer)
})
</script>

<template>
  <div class="app-shell">
    <header class="topbar">
      <div class="topbar__command" aria-label="URKO control workbench">
        <PhCommand :size="18" weight="bold" aria-hidden="true" />
        <span class="prompt">$</span>
        <strong>urko control</strong>
        <span class="command-flags">--multi --live</span>
        <span class="cursor" aria-hidden="true">▮</span>
      </div>
      <div class="topbar__status" aria-live="polite">
        <span class="connection" :data-tone="serverOnline ? 'positive' : 'error'">
          <PhPulse v-if="serverOnline" :size="17" weight="bold" aria-hidden="true" />
          <PhCloudSlash v-else :size="17" weight="bold" aria-hidden="true" />
          {{ serverLabel }}
        </span>
        <span class="connection" :data-tone="sseState === 'open' ? 'positive' : sseState === 'error' ? 'error' : 'warning'">
          {{ connectionLabel }}
        </span>
        <button class="icon-button" type="button" :disabled="refreshing" aria-label="Segarkan semua data" @click="loadData({ quiet: true })">
          <PhCircleNotch v-if="refreshing" class="spin" :size="20" aria-hidden="true" />
          <PhArrowClockwise v-else :size="20" weight="bold" aria-hidden="true" />
        </button>
      </div>
    </header>

    <main class="workbench">
      <div v-if="pageError" class="notice notice--error" role="alert">
        <PhWarning :size="20" weight="fill" aria-hidden="true" />
        <div><strong>Sebagian data gagal dimuat.</strong><span>{{ pageError }}</span></div>
        <button class="text-button" type="button" @click="loadData()">Coba lagi</button>
      </div>

      <section class="aggregate-strip" aria-label="Ringkasan semua akun">
        <div class="aggregate-item">
          <span>Akun</span>
          <strong>{{ loading ? EM_DASH : aggregate.accountCount }}</strong>
        </div>
        <div class="aggregate-item">
          <span>Proses aktif</span>
          <strong>{{ loading ? EM_DASH : aggregate.activeProcessCount }}</strong>
        </div>
        <div class="aggregate-item">
          <span>Total Gold</span>
          <strong>{{ loading ? EM_DASH : formatMetric(aggregate.gold) }}</strong>
        </div>
        <div class="aggregate-item">
          <span>Total URKO</span>
          <strong>{{ loading ? EM_DASH : formatMetric(aggregate.urko) }}</strong>
        </div>
        <div class="aggregate-item aggregate-item--energy">
          <span>Energy diketahui</span>
          <strong>{{ loading ? EM_DASH : energyText }}</strong>
        </div>
      </section>

      <section class="analytics" aria-labelledby="analytics-title">
        <div class="section-heading section-heading--compact">
          <div><h2 id="analytics-title">Operational overview</h2><p>Ringkasan state akun dan event selama control server aktif.</p></div>
          <span v-if="chessQueue.length" class="queue-alert">{{ chessQueue.length }} akun antre Chess</span>
          <span v-else class="queue-safe">Anti self-match aktif</span>
        </div>
        <div class="analytics-kpis">
          <div><span>Taps sesi</span><strong>{{ formatMetric(analytics.taps) }}</strong></div>
          <div><span>Chess</span><strong>{{ analytics.wins }}W · {{ analytics.losses }}L · {{ analytics.draws }}D</strong></div>
          <div><span>Net Chess Gold</span><strong :data-tone="analytics.chessNetGold < 0 ? 'error' : analytics.chessNetGold > 0 ? 'positive' : 'neutral'">{{ analytics.chessNetGold > 0 ? '+' : '' }}{{ formatMetric(analytics.chessNetGold) }}</strong></div>
          <div><span>Booster upgrade</span><strong>{{ analytics.upgrades }}</strong></div>
        </div>
        <div v-if="chessStats.length" class="chess-stats" aria-label="Win rate Chess permanen per akun">
          <article v-for="stats in chessStats" :key="`chess-stats-${stats.account}`" class="chess-stats-card">
            <header>
              <strong :title="stats.account">{{ stats.account }}</strong>
              <span class="chess-stats-rate" :data-tone="stats.netGoldTone">win {{ winRateText(stats) }}</span>
            </header>
            <p class="chess-stats-line">{{ stats.wins }}W · {{ stats.losses }}L · {{ stats.draws }}D <span class="chess-stats-dim">({{ stats.games }} game)</span></p>
            <p class="chess-stats-line">Net <strong :data-tone="stats.netGoldTone">{{ signedGold(stats.netGold) }}</strong> <span class="chess-stats-dim">· vs bot {{ stats.vsBot.wins }}W/{{ stats.vsBot.losses }}L/{{ stats.vsBot.draws }}D · vs manusia {{ stats.vsHuman.wins }}W/{{ stats.vsHuman.losses }}L/{{ stats.vsHuman.draws }}D</span></p>
            <p class="chess-stats-line chess-stats-dim">
              Rata-rata {{ stats.avgMoves === null ? EM_DASH : stats.avgMoves }} langkah
              <span v-if="stats.anomalyCount" class="chess-anomaly-flag" :title="`${stats.anomalyCount} game menang tapi Gold berkurang (mis. kalah waktu)`"><PhWarning :size="13" weight="fill" aria-hidden="true" />{{ stats.anomalyCount }} menang-rugi</span>
            </p>
            <div v-if="stats.budget" class="chess-budget" :title="`Campaign ${stats.budget.gamesCompleted}/${stats.budget.gamesClaimed} game`">
              <div class="chess-budget-head"><span>Budget campaign</span><strong>{{ stats.budget.gamesCompleted }}/{{ stats.budget.gamesClaimed }}</strong></div>
              <div class="chess-budget-track"><span class="chess-budget-fill" :style="{ width: `${stats.budgetPercent || 0}%` }"></span></div>
            </div>
            <div v-if="stats.motivoBreakdown.length" class="chess-motivo" aria-label="Alasan game berakhir">
              <span v-for="item in stats.motivoBreakdown" :key="`motivo-${stats.account}-${item.motivo}`" class="chess-motivo-chip" :title="item.motivo">{{ item.label }} <strong>{{ item.count }}</strong></span>
            </div>
            <div v-if="stats.lastResults.length" class="chess-spark" role="img" aria-label="Hasil 50 game terakhir">
              <span v-for="(result, index) in stats.lastResults" :key="`spark-${stats.account}-${index}`" class="chess-spark-cell" :class="resultSparkClass(result)" :title="result"></span>
            </div>
            <button v-if="stats.lastGames.length" class="chess-detail-toggle" type="button" :aria-expanded="expandedChessAccount === stats.account" @click="toggleChessDetail(stats.account)">
              <PhCaretDown :class="{ 'turn-half': expandedChessAccount === stats.account }" :size="15" weight="bold" aria-hidden="true" />
              {{ expandedChessAccount === stats.account ? 'Tutup detail game' : `Lihat ${stats.lastGames.length} game terakhir` }}
            </button>
            <div v-if="expandedChessAccount === stats.account && stats.lastGames.length" class="chess-games-table" role="table" aria-label="Detail game Chess terakhir">
              <div class="chess-games-row chess-games-row--head" role="row">
                <span role="columnheader">Hasil</span><span role="columnheader">Δ Gold</span><span role="columnheader">Langkah</span><span role="columnheader">Lawan</span><span role="columnheader">Alasan</span>
              </div>
              <div v-for="game in stats.lastGames" :key="`game-${stats.account}-${game.id}`" class="chess-games-row" :class="{ 'chess-games-row--anomaly': game.anomaly }" role="row">
                <span role="cell" data-label="Hasil"><span class="chess-result-mark" :class="game.resultClass">{{ game.result }}</span></span>
                <span role="cell" data-label="Δ Gold" :data-tone="game.goldTone">{{ signedGold(game.goldDelta) }}</span>
                <span role="cell" data-label="Langkah">{{ game.moves === null ? EM_DASH : game.moves }}</span>
                <span role="cell" data-label="Lawan">{{ game.opponentLabel }}</span>
                <span role="cell" data-label="Alasan"><span :title="game.motivo || ''">{{ game.motivoLabel }}</span><PhWarning v-if="game.anomaly" class="chess-inline-warn" :size="13" weight="fill" aria-hidden="true" /></span>
              </div>
            </div>
          </article>
        </div>
        <div class="analytics-grid">
          <article class="chart-card" aria-labelledby="gold-chart-title">
            <header><div><h3 id="gold-chart-title">Gold per akun</h3><p>Skala relatif terhadap saldo tertinggi</p></div><PhChartBar :size="20" weight="bold" aria-hidden="true" /></header>
            <div v-if="!analytics.accountBars.length" class="chart-empty">Data Gold belum tersedia.</div>
            <div v-else class="vertical-chart" role="img" aria-label="Bar chart Gold per akun">
              <div v-for="bar in analytics.accountBars" :key="`gold-${bar.name}`" class="vertical-bar">
                <span class="bar-value">{{ formatMetric(bar.gold) }}</span>
                <div class="bar-track"><span class="bar-fill bar-fill--gold" :style="{ height: `${bar.goldPercent}%` }"></span></div>
                <strong :title="bar.name">{{ bar.name }}</strong>
              </div>
            </div>
          </article>
          <article class="chart-card" aria-labelledby="energy-chart-title">
            <header><div><h3 id="energy-chart-title">Energy per akun</h3><p>Kapasitas terisi saat ini</p></div><PhPulse :size="20" weight="bold" aria-hidden="true" /></header>
            <div v-if="!analytics.accountBars.length" class="chart-empty">Data Energy belum tersedia.</div>
            <div v-else class="vertical-chart" role="img" aria-label="Bar chart Energy per akun">
              <div v-for="bar in analytics.accountBars" :key="`energy-${bar.name}`" class="vertical-bar">
                <span class="bar-value">{{ bar.energyPercent === null ? EM_DASH : `${bar.energyPercent}%` }}</span>
                <div class="bar-track"><span class="bar-fill bar-fill--energy" :style="{ height: `${bar.energyPercent || 0}%` }"></span></div>
                <strong :title="bar.name">{{ bar.name }}</strong>
              </div>
            </div>
          </article>
          <article class="events-card" aria-labelledby="events-title">
            <header><div><h3 id="events-title">Recent events</h3><p>Aktivitas penting tanpa membaca raw log</p></div><span>{{ analytics.recent.length }}</span></header>
            <div v-if="!analytics.recent.length" class="chart-empty">Belum ada aktivitas sesi yang dapat diringkas.</div>
            <ol v-else class="event-list">
              <li v-for="event in analytics.recent" :key="event.id"><span class="event-kind" :data-kind="event.kind"></span><div><strong>{{ event.label }}</strong><small>{{ event.account }} · {{ dateLabel(event.timestamp) }}</small></div></li>
            </ol>
          </article>
        </div>
      </section>

      <section class="recovery-settings" aria-labelledby="recovery-title">
        <div class="section-heading section-heading--compact">
          <div><h2 id="recovery-title">Auto Recovery</h2><p>Atur restart otomatis saat worker error (kecuali auth).</p></div>
        </div>
        <form class="recovery-form" @submit.prevent="saveRecovery">
          <label class="field">
            <span>Maks restart</span>
            <input v-model.number="recoveryConfig.maxRecoveryAttempts" type="number" min="0" max="50" step="1" required />
          </label>
          <button class="button button--primary" type="submit" :disabled="recoverySaving">
            <PhCircleNotch v-if="recoverySaving" class="spin" :size="16" aria-hidden="true" />
            {{ recoverySaving ? 'Menyimpan' : 'Simpan' }}
          </button>
          <span v-if="recoveryNotice" class="recovery-notice">{{ recoveryNotice }}</span>
        </form>
      </section>

      <div class="workbench-grid">
        <section class="account-workbench" aria-labelledby="accounts-title">
          <div class="section-heading">
            <div>
              <h1 id="accounts-title">Account workbench</h1>
              <p>Pilih target, baca state server, lalu jalankan satu mode kontrol.</p>
            </div>
            <div class="account-heading-actions">
              <button class="select-all" type="button" :disabled="loading || !operableAccounts.length" @click="toggleAll">
                <PhCheck :size="18" weight="bold" aria-hidden="true" />
                {{ allSelected ? 'Batal pilih' : 'Pilih semua' }}
              </button>
              <button class="button button--secondary" type="button" :disabled="loading" data-test="add-auth" @click="openAddAuth">
                <PhPlus :size="18" weight="bold" aria-hidden="true" />Add auth
              </button>
            </div>
          </div>

          <div v-if="authNotice" class="auth-notice" :data-tone="authNotice.tone" :role="authNotice.tone === 'error' ? 'alert' : 'status'">
            <PhCheck v-if="authNotice.tone === 'success'" :size="18" weight="bold" aria-hidden="true" />
            <PhWarning v-else :size="18" weight="fill" aria-hidden="true" />
            {{ authNotice.message }}
          </div>

          <div v-if="loading" class="account-list" aria-busy="true" aria-label="Memuat akun">
            <div v-for="index in 3" :key="index" class="account-skeleton"><span></span><span></span><span></span></div>
          </div>

          <div v-else-if="!accounts.length" class="empty-state">
            <PhUsersThree :size="28" weight="regular" aria-hidden="true" />
            <strong>Belum ada akun dari API.</strong>
            <span>Tambahkan auth URL pertama. Dashboard tidak pernah membaca atau menampilkan kembali isi credential.</span>
            <div class="empty-state__actions">
              <button class="button button--primary" type="button" data-test="empty-add-auth" @click="openAddAuth"><PhPlus :size="18" weight="bold" aria-hidden="true" />Add auth</button>
              <button class="button button--secondary" type="button" @click="loadData()">Periksa lagi</button>
            </div>
          </div>

          <div v-else class="account-list">
            <article v-for="account in accounts" :key="account.key" class="account-row" :data-selected="selected.has(account.name)">
              <label class="account-select">
                <input type="checkbox" :checked="selected.has(account.name)" :disabled="!account.operable" :aria-label="account.operable ? `Pilih akun ${account.name}` : 'Akun tanpa nama tidak dapat dipilih'" @change="toggleAccount(account.name)" />
                <span class="account-name">{{ account.name }}</span>
              </label>
              <dl class="account-metrics">
                <div><dt>Gold</dt><dd>{{ formatMetric(account.gold) }}</dd></div>
                <div><dt>URKO</dt><dd>{{ formatMetric(account.urko) }}</dd></div>
                <div><dt>Energy</dt><dd>{{ account.energy === null ? EM_DASH : `${formatMetric(account.energy)}${account.maxEnergy === null ? '' : ` / ${formatMetric(account.maxEnergy)}`}` }}</dd></div>
                <div><dt>Status</dt><dd><span class="status-mark" :data-tone="statusTone(account.status)">{{ account.status || EM_DASH }}</span><span v-if="accountRecovery(processItems, account.name)" class="status-mark recovery-badge" :data-tone="recoveryTone(accountRecovery(processItems, account.name))" :title="accountRecovery(processItems, account.name).reason || ''">{{ recoveryLabel(accountRecovery(processItems, account.name)) }}</span></dd></div>
                <div><dt>Process</dt><dd>{{ account.process ? `${account.process.mode || 'process'} · ${account.process.status || EM_DASH}` : EM_DASH }}</dd></div>
              </dl>
              <div class="account-actions">
                <button class="detail-button" type="button" :aria-label="`Lihat detail akun ${account.name}`" @click="openDetails(account)">
                  <PhInfo :size="19" aria-hidden="true" /><span>Detail</span><PhCaretRight :size="16" aria-hidden="true" />
                </button>
                <button class="account-action" type="button" :disabled="isAuthMutationBlocked(account)" :title="isAuthMutationBlocked(account) ? 'Hentikan proses akun sebelum mengubah auth' : ''" :aria-label="`Edit auth akun ${account.name}`" @click="openEditAuth(account)">
                  <PhNotePencil :size="18" aria-hidden="true" /><span>Edit auth</span>
                </button>
                <button class="account-action account-action--danger" type="button" :disabled="isAuthMutationBlocked(account)" :title="isAuthMutationBlocked(account) ? 'Hentikan proses akun sebelum menghapus auth' : ''" :aria-label="`Remove auth akun ${account.name}`" @click="openRemoveAuth(account)">
                  <PhTrash :size="18" aria-hidden="true" /><span>Remove auth</span>
                </button>
              </div>
              <p v-if="isAuthMutationBlocked(account)" class="auth-locked"><PhKey :size="16" aria-hidden="true" />Auth terkunci selama proses {{ account.process.status }}.</p>
              <p v-if="account.error" class="account-error"><PhWarning :size="17" weight="fill" aria-hidden="true" />{{ account.error }}</p>
            </article>
          </div>
        </section>

        <aside class="control-panel" aria-labelledby="controls-title">
          <div class="control-header">
            <div>
              <h2 id="controls-title">Control mode</h2>
              <p>{{ selectedNames.length }} akun dipilih</p>
            </div>
            <button class="button button--danger" type="button" :disabled="!selectedNames.length || Boolean(actionBusy)" @click="stopSelected">
              <PhCircleNotch v-if="actionBusy === 'stop'" class="spin" :size="18" aria-hidden="true" />
              <PhStop v-else :size="18" weight="fill" aria-hidden="true" />
              {{ actionBusy === 'stop' ? 'Menghentikan' : 'Stop' }}
            </button>
          </div>

          <div class="mode-tabs" role="tablist" aria-label="Mode kontrol" @keydown="onTabKey">
            <button id="tab-farm" role="tab" type="button" :aria-selected="activeMode === 'farm'" aria-controls="panel-farm" @click="setMode('farm')">Farming</button>
            <button id="tab-chess" role="tab" type="button" :aria-selected="activeMode === 'chess'" aria-controls="panel-chess" @click="setMode('chess')">Chess</button>
          </div>

          <form v-show="activeMode === 'farm'" id="panel-farm" class="option-form" role="tabpanel" aria-labelledby="tab-farm" @submit.prevent="startFarm">
            <fieldset>
              <legend>Tap cycle</legend>
              <div class="field-grid">
                <label class="field"><span>Duration <small>menit, 0 tanpa batas</small></span><input v-model.number="farm.duration" type="number" min="0" step="0.5" /></label>
                <label class="field"><span>Max taps <small>0 tanpa batas</small></span><input v-model.number="farm.maxTaps" type="number" min="0" step="1" /></label>
                <label class="field"><span>Speed multiplier</span><input v-model.number="farm.speed" type="number" min="0.1" step="0.1" required /></label>
                <label class="field"><span>Reserve energy</span><input v-model.number="farm.reserveEnergy" type="number" min="0" step="1" /></label>
                <label class="field"><span>Poll interval <small>detik</small></span><input v-model.number="farm.poll" type="number" min="1" step="1" required /></label>
              </div>
            </fieldset>
            <fieldset>
              <legend>Execution mode</legend>
              <div class="check-grid">
                <label class="check-field"><input v-model="farm.dryRun" type="checkbox" /><span>Dry run — tanpa mutasi</span></label>
                <label class="check-field"><input v-model="farm.stateOnly" type="checkbox" /><span>State only — baca lalu selesai</span></label>
              </div>
            </fieldset>
            <fieldset>
              <legend>Automation</legend>
              <div class="check-grid">
                <label class="check-field"><input v-model="farm.dust" type="checkbox" /><span>Claim free dust</span></label>
                <label class="check-field"><input v-model="farm.dustTask" type="checkbox" /><span>Check dust task</span></label>
                <label class="check-field"><input v-model="farm.freeWheel" type="checkbox" /><span>Use free wheel</span></label>
                <label class="check-field"><input v-model="farm.autoUpgrade" type="checkbox" /><span>Auto-upgrade booster</span></label>
              </div>
            </fieldset>
            <fieldset>
              <legend>Chess sebelum farming</legend>
              <div class="field-grid">
                <label class="field"><span>Games <small>0 nonaktif</small></span><input v-model.number="farm.chessGames" type="number" min="0" step="1" /></label>
                <label class="field"><span>Bet</span><select v-model.number="farm.chessBet"><option v-for="bet in CHESS_BETS" :key="bet" :value="bet">{{ formatMetric(bet) }}</option></select></label>
                <label class="field"><span>Reserve Gold</span><input v-model.number="farm.chessReserveGold" type="number" min="0" step="1" /></label>
                <label class="field"><span>Think time <small>detik</small></span><input v-model.number="farm.chessThink" type="number" min="0.01" step="0.01" /></label>
              </div>
            </fieldset>
            <button class="button button--primary form-submit" type="submit" :disabled="!selectedNames.length || Boolean(actionBusy)">
              <PhCircleNotch v-if="actionBusy === 'farm'" class="spin" :size="18" aria-hidden="true" />
              <PhPlay v-else :size="18" weight="fill" aria-hidden="true" />
              {{ actionBusy === 'farm' ? 'Memulai farming' : 'Start farming' }}
            </button>
          </form>

          <form v-show="activeMode === 'chess'" id="panel-chess" class="option-form" role="tabpanel" aria-labelledby="tab-chess" @submit.prevent="startChess">
            <fieldset>
              <legend>Game runner</legend>
              <div class="field-grid">
                <label class="field"><span>Games</span><input v-model.number="chess.games" type="number" min="0" step="1" required /></label>
                <label class="field"><span>Allowed bet</span><select v-model.number="chess.bet"><option v-for="bet in CHESS_BETS" :key="bet" :value="bet">{{ formatMetric(bet) }}</option></select></label>
                <label class="field"><span>Reserve Gold</span><input v-model.number="chess.reserveGold" type="number" min="0" step="1" /></label>
                <label class="field"><span>Threads</span><input v-model.number="chess.threads" type="number" min="1" max="12" step="1" required /></label>
                <label class="field"><span>Hash <small>MB</small></span><input v-model.number="chess.hashMb" type="number" min="1" max="2048" step="1" required /></label>
                <label class="field field--wide"><span>Stockfish 18 executable</span><input v-model="chess.engine" type="text" autocomplete="off" spellcheck="false" /></label>
                <label class="field"><span>Think time <small>detik</small></span><input v-model.number="chess.think" type="number" min="0.01" step="0.01" required /></label>
                <label class="field"><span>Poll interval <small>detik</small></span><input v-model.number="chess.poll" type="number" min="0.1" step="0.1" required /></label>
                <label class="field"><span>Timeout <small>menit</small></span><input v-model.number="chess.timeout" type="number" min="1" step="0.5" required /></label>
              </div>
              <p class="form-note">Full strength aktif: Skill Level 20, UCI_LimitStrength off, Ponder default off. Forced move dikirim langsung tanpa membuang think time.</p>
              <label class="check-field check-field--standalone"><input v-model="chess.dryRun" type="checkbox" /><span>Dry run — baca lobby, jangan masuk atau bergerak</span></label>
            </fieldset>
            <button class="button button--primary form-submit" type="submit" :disabled="!selectedNames.length || Boolean(actionBusy)">
              <PhCircleNotch v-if="actionBusy === 'chess'" class="spin" :size="18" aria-hidden="true" />
              <PhPlay v-else :size="18" weight="fill" aria-hidden="true" />
              {{ actionBusy === 'chess' ? 'Memulai Chess' : 'Start Chess' }}
            </button>
          </form>

          <p v-if="actionError" class="inline-error" role="alert"><PhWarning :size="18" weight="fill" aria-hidden="true" />{{ actionError }}</p>
        </aside>
      </div>

      <section class="monitor" aria-labelledby="process-title">
        <div class="section-heading section-heading--compact">
          <div><h2 id="process-title">Live process monitor</h2><p>PID dan waktu mulai berasal langsung dari control server.</p></div>
          <span class="count-label">{{ processItems.length }} record</span>
        </div>
        <div v-if="loading" class="monitor-loading" aria-busy="true"><PhCircleNotch class="spin" :size="22" /> Memuat process list</div>
        <div v-else-if="!processItems.length" class="empty-inline"><PhPulse :size="21" aria-hidden="true" />Tidak ada proses yang dilaporkan server.</div>
        <div v-else class="process-table" role="table" aria-label="Daftar proses live">
          <div class="process-row process-row--head" role="row"><span role="columnheader">Akun</span><span role="columnheader">Mode</span><span role="columnheader">Status</span><span role="columnheader">PID</span><span role="columnheader">Mulai</span><span role="columnheader">Recovery</span></div>
          <div v-for="process in processItems" :key="process.id" class="process-row" role="row">
            <span role="cell" data-label="Akun">{{ process.accounts.join(', ') || EM_DASH }}</span>
            <span role="cell" data-label="Mode">{{ process.mode || EM_DASH }}</span>
            <span role="cell" data-label="Status"><span class="status-mark" :data-tone="statusTone(process.phase || process.status)">{{ process.phase || process.status || EM_DASH }}</span></span>
            <span role="cell" data-label="PID">{{ process.pid || EM_DASH }}</span>
            <span role="cell" data-label="Mulai">{{ dateLabel(process.startedAt) }}</span>
            <span role="cell" data-label="Recovery"><span v-if="process.recovery" class="status-mark" :data-tone="recoveryTone(process.recovery)" :title="process.recovery.reason || ''">{{ recoveryLabel(process.recovery) }}</span><span v-else>{{ EM_DASH }}</span></span>
          </div>
        </div>
      </section>

      <section class="logs-panel" aria-labelledby="logs-title">
        <div class="logs-toolbar">
          <div><h2 id="logs-title"><PhTerminalWindow :size="21" weight="bold" aria-hidden="true" />Account logs</h2><p>Hanya output proses; credential tidak pernah diminta.</p></div>
          <div class="logs-actions">
            <label><span>Pilih akun</span><select v-model="logAccount" :disabled="!operableAccounts.length"><option v-for="account in operableAccounts" :key="account.key" :value="account.name">{{ account.name }}</option></select></label>
            <button class="icon-button icon-button--terminal" type="button" :disabled="logsLoading || !logAccount" aria-label="Segarkan log akun" @click="loadLogs()"><PhArrowClockwise :class="{ spin: logsLoading }" :size="19" weight="bold" /></button>
            <button class="logs-toggle" type="button" :aria-expanded="logsOpen" aria-controls="raw-log-output" @click="logsOpen = !logsOpen"><PhCaretDown :class="{ 'turn-half': logsOpen }" :size="18" weight="bold" />{{ logsOpen ? 'Tutup raw logs' : 'Buka raw logs' }}</button>
          </div>
        </div>
        <div v-show="logsOpen" id="raw-log-output" ref="logViewport" class="terminal-output" tabindex="0" aria-label="Output log akun terpilih" aria-live="polite">
          <div v-if="logsLoading" class="terminal-state"><PhCircleNotch class="spin" :size="18" /> Membaca log</div>
          <div v-else-if="logsError" class="terminal-state terminal-state--error"><PhWarning :size="18" weight="fill" /> {{ logsError }}</div>
          <div v-else-if="!logAccount" class="terminal-state">Pilih akun untuk membaca log.</div>
          <div v-else-if="!logs.length" class="terminal-state">Belum ada baris log untuk {{ logAccount }}.</div>
          <ol v-else class="log-lines"><li v-for="(line, index) in logs" :key="`${index}-${line}`"><span>{{ String(index + 1).padStart(3, '0') }}</span><code>{{ line }}</code></li></ol>
        </div>
      </section>
    </main>

    <footer class="footer">
      <span>URKO Control Workbench</span><span aria-hidden="true">|</span><span>API + SSE</span><span aria-hidden="true">|</span><span>{{ lastSync ? `Sinkron ${lastSync.toLocaleTimeString('id-ID')}` : 'Belum sinkron' }}</span>
    </footer>

    <dialog ref="detailDialog" class="detail-dialog" aria-labelledby="detail-title" @click="closeOnBackdrop" @close="detailAccount = null">
      <div v-if="detailAccount" class="detail-sheet">
        <header><div><span>Account state</span><h2 id="detail-title">{{ detailAccount.name }}</h2></div><button class="icon-button" type="button" aria-label="Tutup detail akun" @click="closeDetails"><PhX :size="20" weight="bold" /></button></header>
        <dl>
          <div><dt>Gold</dt><dd>{{ formatMetric(detailAccount.gold) }}</dd></div>
          <div><dt>URKO</dt><dd>{{ formatMetric(detailAccount.urko) }}</dd></div>
          <div><dt>Energy</dt><dd>{{ detailAccount.energy === null ? EM_DASH : `${formatMetric(detailAccount.energy)}${detailAccount.maxEnergy === null ? '' : ` / ${formatMetric(detailAccount.maxEnergy)}`}` }}</dd></div>
          <div><dt>Status</dt><dd>{{ detailAccount.status || EM_DASH }}</dd></div>
          <div><dt>Process mode</dt><dd>{{ detailAccount.process?.mode || EM_DASH }}</dd></div>
          <div><dt>Process status</dt><dd>{{ detailAccount.process?.status || EM_DASH }}</dd></div>
          <div><dt>PID</dt><dd>{{ detailAccount.process?.pid || EM_DASH }}</dd></div>
          <div><dt>Process start</dt><dd>{{ dateLabel(detailAccount.process?.startedAt) }}</dd></div>
          <div><dt>Recovery</dt><dd><span v-if="detailAccount.process?.recovery" class="status-mark" :data-tone="recoveryTone(detailAccount.process.recovery)">{{ recoveryLabel(detailAccount.process.recovery) }} ({{ detailAccount.process.recovery.source || 'rule' }})</span><span v-else>{{ EM_DASH }}</span></dd></div>
          <div v-if="detailAccount.process?.recovery?.reason"><dt>Recovery reason</dt><dd class="recovery-reason">{{ detailAccount.process.recovery.reason }}</dd></div>
        </dl>
        <p v-if="detailAccount.error" class="inline-error"><PhWarning :size="18" weight="fill" />{{ detailAccount.error }}</p>
        <button class="button button--secondary detail-close" type="button" @click="closeDetails">Tutup detail</button>
      </div>
    </dialog>

    <dialog ref="authDialog" class="detail-dialog auth-dialog" aria-labelledby="auth-title" data-test="auth-dialog" @click="closeAuthOnBackdrop" @cancel.prevent="closeAuthDialog" @close="clearAuthSecret">
      <form class="detail-sheet auth-sheet" data-test="auth-form" @submit.prevent="submitAuth">
        <header>
          <div><span>Account credential</span><h2 id="auth-title">{{ authForm.mode === 'edit' ? 'Edit auth' : 'Add auth' }}</h2></div>
          <button class="icon-button" type="button" aria-label="Tutup dialog auth" @click="closeAuthDialog"><PhX :size="20" weight="bold" /></button>
        </header>
        <p class="auth-guidance">URL dikirim langsung ke server dan tidak pernah diambil atau ditampilkan kembali oleh dashboard.</p>
        <label class="field">
          <span>Nama akun</span>
          <input v-model="authForm.account" data-test="auth-account" type="text" required autocomplete="off" spellcheck="false" :readonly="authForm.mode === 'edit'" />
        </label>
        <label class="field">
          <span>Auth URL <small>selalu masukkan URL lengkap yang baru</small></span>
          <input v-model="authForm.url" data-test="auth-url" type="password" required autocomplete="new-password" spellcheck="false" />
        </label>
        <div class="dialog-actions">
          <button class="button button--secondary" type="button" :disabled="authBusy" @click="closeAuthDialog">Batal</button>
          <button class="button button--primary" type="submit" :disabled="authBusy">
            <PhCircleNotch v-if="authBusy" class="spin" :size="18" aria-hidden="true" />
            <PhKey v-else :size="18" weight="bold" aria-hidden="true" />
            {{ authBusy ? 'Menyimpan' : 'Simpan auth' }}
          </button>
        </div>
      </form>
    </dialog>

    <dialog ref="removeDialog" class="detail-dialog auth-dialog" aria-labelledby="remove-auth-title" data-test="remove-dialog" @click="closeRemoveOnBackdrop" @cancel.prevent="closeRemoveDialog" @close="removeTarget = null">
      <div v-if="removeTarget" class="detail-sheet auth-sheet">
        <header>
          <div><span>Konfirmasi perubahan</span><h2 id="remove-auth-title">Remove auth</h2></div>
          <button class="icon-button" type="button" aria-label="Tutup konfirmasi remove auth" @click="closeRemoveDialog"><PhX :size="20" weight="bold" /></button>
        </header>
        <p class="auth-guidance">Hapus auth untuk akun <strong>{{ removeTarget.name }}</strong>? Akun tidak dapat dijalankan lagi sampai auth baru disimpan.</p>
        <div class="dialog-actions">
          <button class="button button--secondary" type="button" :disabled="authBusy" @click="closeRemoveDialog">Batal</button>
          <button class="button button--danger" data-test="confirm-remove" type="button" :disabled="authBusy" @click="confirmRemoveAuth">
            <PhCircleNotch v-if="authBusy" class="spin" :size="18" aria-hidden="true" />
            <PhTrash v-else :size="18" aria-hidden="true" />
            {{ authBusy ? 'Menghapus' : 'Remove auth' }}
          </button>
        </div>
      </div>
    </dialog>
  </div>
</template>
