import { spawn as nodeSpawn } from 'node:child_process';
import { randomUUID } from 'node:crypto';
import { fileURLToPath } from 'node:url';
import { buildFarmArgs, buildChessArgs } from './args.js';
import { RecoveryAdvisor, deterministicRecovery } from './recovery.js';

export class ProcessConflictError extends Error {
  constructor(account) {
    super(`account ${account} already has a running process`);
    this.name = 'ProcessConflictError';
    this.statusCode = 409;
  }
}

function publicRecord(record) {
  return {
    id: record.id,
    account: record.account,
    mode: record.mode,
    pid: record.pid,
    status: record.status,
    startedAt: record.startedAt,
    stoppedAt: record.stoppedAt ?? null,
    exitCode: record.exitCode ?? null,
    signal: record.signal ?? null,
    phase: record.phase ?? null,
    recovery: record.recovery ?? null,
  };
}

function appendLines(record, stream, chunk, emit, journal) {
  const text = record.fragments[stream] + chunk.toString('utf8');
  const lines = text.split(/\r?\n/);
  record.fragments[stream] = lines.pop() ?? '';
  for (const line of lines) {
    const safeLine = /(?:query_id|tgWebAppData|auth_date|hash|initData|launchParams|user)=/i.test(line)
      ? '[REDACTED: possible credential data]'
      : line;
    const entry = {
      timestamp: new Date().toISOString(),
      account: record.account,
      mode: record.mode,
      stream,
      line: safeLine,
    };
    const previousPhase = record.phase;
    // urko_farm.log() prefixes every line with "[YYYY-mm-dd HH:MM:SS] "; strip
    // it before matching so phase transitions fire on prefixed output too.
    const phaseLine = safeLine.replace(/^\[\d{4}-\d{2}-\d{2}[ T]\d{2}:\d{2}:\d{2}\]\s*/, '');
    if (/^CHESS QUEUED\b/.test(phaseLine)) record.phase = 'chess-queued';
    else if (/^CHESS (?:LOCK ACQUIRED|SEARCHING)\b/.test(phaseLine)) record.phase = 'chess-searching';
    else if (/^CHESS MATCHED\b/.test(phaseLine)) record.phase = 'chess-playing';
    else if (/^CHESS SESSION COMPLETE\b/.test(phaseLine)) {
      record.phase = record.mode === 'farm' ? 'farm-running' : 'chess-complete';
    } else if (/^CHESS QUEUE CANCELLED\b/.test(phaseLine)) record.phase = 'chess-cancelled';
    if (record.phase !== previousPhase) emit('process', publicRecord(record));
    record.logs.push(entry);
    if (record.logs.length > 500) record.logs.splice(0, record.logs.length - 500);
    journal.push(entry);
    if (journal.length > 2_000) journal.splice(0, journal.length - 2_000);
    emit('log', entry);
  }
}

export class ProcessSupervisor {
  constructor({
    pythonPath,
    farmScript,
    chessScript,
    spawnImpl = nodeSpawn,
    killImpl = process.kill.bind(process),
    stopTimeoutMs = 5_000,
    recoveryAdvisor = new RecoveryAdvisor(),
    maxRecoveryAttempts = 3,
    healthyUptimeMs = 5 * 60 * 1000,
  }) {
    this.pythonPath = pythonPath;
    this.scripts = { farm: farmScript, chess: chessScript };
    this.spawnImpl = spawnImpl;
    this.killImpl = killImpl;
    this.stopTimeoutMs = stopTimeoutMs;
    this.recoveryAdvisor = recoveryAdvisor;
    this.maxRecoveryAttempts = maxRecoveryAttempts;
    this.healthyUptimeMs = healthyUptimeMs;
    this.records = new Map();
    this.logJournal = [];
    this.listeners = new Set();
  }

  subscribe(listener) {
    this.listeners.add(listener);
    return () => this.listeners.delete(listener);
  }

  emit(type, data) {
    for (const listener of this.listeners) listener({ type, data });
  }

  list() {
    return [...this.records.values()]
      .map(publicRecord)
      .sort((left, right) => right.startedAt.localeCompare(left.startedAt));
  }

  start(account, mode, options = {}) {
    const existing = this.records.get(account);
    if (existing && (existing.status === 'starting' || existing.status === 'running' || existing.status === 'stopping')) {
      throw new ProcessConflictError(account);
    }

    const optionArgs = mode === 'farm'
      ? buildFarmArgs(account, options)
      : buildChessArgs(account, options);
    const argv = [this.scripts[mode], ...optionArgs];
    const child = this.spawnImpl(this.pythonPath, argv, {
      cwd: fileURLToPath(new URL('../..', import.meta.url)),
      detached: true,
      shell: false,
      stdio: ['ignore', 'pipe', 'pipe'],
      env: process.env,
    });
    const record = {
      id: randomUUID(),
      account,
      mode,
      child,
      pid: child.pid ?? null,
      status: 'starting',
      phase: mode === 'chess' || Number(options.chessGames || 0) > 0
        ? 'chess-starting'
        : 'farm-starting',
      startedAt: new Date().toISOString(),
      options: { ...options },
      recoveryAttempt: Number.isInteger(options.recoveryAttempt) ? options.recoveryAttempt : 0,
      recovery: null,
      logs: [],
      fragments: { stdout: '', stderr: '' },
    };
    this.records.set(account, record);

    child.stdout?.on('data', (chunk) => appendLines(record, 'stdout', chunk, this.emit.bind(this), this.logJournal));
    child.stderr?.on('data', (chunk) => appendLines(record, 'stderr', chunk, this.emit.bind(this), this.logJournal));
    child.once('spawn', () => {
      record.pid = child.pid;
      record.status = 'running';
      this.emit('process', publicRecord(record));
    });
    child.once('error', (error) => {
      record.status = 'failed';
      record.stoppedAt = new Date().toISOString();
      const entry = {
        timestamp: record.stoppedAt,
        account,
        mode,
        stream: 'stderr',
        line: `Failed to start process: ${error.message}`,
      };
      record.logs.push(entry);
      this.logJournal.push(entry);
      if (this.logJournal.length > 2_000) this.logJournal.splice(0, this.logJournal.length - 2_000);
      this.emit('log', entry);
      this.emit('process', publicRecord(record));
    });
    child.once('close', (code, signal) => {
      for (const stream of ['stdout', 'stderr']) {
        if (record.fragments[stream]) {
          appendLines(record, stream, '\n', this.emit.bind(this), this.logJournal);
        }
      }
      record.status = code === 0 ? 'exited' : (record.status === 'stopping' ? 'stopped' : 'failed');
      record.stoppedAt = new Date().toISOString();
      record.exitCode = code;
      record.signal = signal;
      this.emit('process', publicRecord(record));

      // Only the web supervisor owns auto-restart.  Chess is deliberately
      // fail-closed here: a process exit never proves whether a wager/entry was
      // accepted. Terminal draw races are recovered inside urko_chess.py.
      if (record.status !== 'failed') return;
      // A worker that ran healthy past the uptime threshold proves the earlier
      // failures were independent flakes, not a crash loop: reset the attempt
      // quota so spaced-out errors don't cause a permanent stop.
      const uptimeMs = Date.now() - new Date(record.startedAt).getTime();
      if (uptimeMs >= this.healthyUptimeMs && record.recoveryAttempt > 0) {
        record.recoveryAttempt = 0;
      }
      const fallback = deterministicRecovery({
        mode: record.mode,
        exitCode: code,
        logs: record.logs,
        recoveryAttempt: record.recoveryAttempt,
        maxAttempts: this.maxRecoveryAttempts,
      });
      Promise.resolve(this.recoveryAdvisor.advise({
        mode: record.mode,
        exitCode: code,
        logs: record.logs,
        recoveryAttempt: record.recoveryAttempt,
      }, fallback)).catch(() => fallback).then((decision) => {
        if (this.records.get(record.account) !== record) return;
        record.recovery = decision;
        const entry = {
          timestamp: new Date().toISOString(),
          account: record.account,
          mode: record.mode,
          stream: 'system',
          line: `RECOVERY ${decision.action} | ${decision.source} | ${decision.reason}`,
        };
        record.logs.push(entry);
        this.logJournal.push(entry);
        if (this.logJournal.length > 2_000) this.logJournal.splice(0, this.logJournal.length - 2_000);
        this.emit('log', entry);
        this.emit('process', publicRecord(record));
        if (!decision.autoRestart) return;
        const delayMs = Math.max(1_000, Number(decision.delayMs) || 15_000);
        const timer = setTimeout(() => {
          if (this.records.get(record.account) !== record || record.status !== 'failed') return;
          try {
            this.start(record.account, record.mode, {
              ...record.options,
              recoveryAttempt: record.recoveryAttempt + 1,
            });
          } catch {
            // A manual start/stop won the race; leave its record authoritative.
          }
        }, delayMs);
        timer.unref?.();
      });
    });

    this.emit('process', publicRecord(record));
    return publicRecord(record);
  }

  getLogs(account, mode, limit = 500) {
    return this.logJournal
      .filter((entry) => (!account || entry.account === account) && (!mode || entry.mode === mode))
      .sort((left, right) => left.timestamp.localeCompare(right.timestamp))
      .slice(-limit);
  }

  signalGroup(record, signal) {
    if (!record.pid) return false;
    try {
      this.killImpl(-record.pid, signal);
      return true;
    } catch (error) {
      if (error.code === 'ESRCH') return false;
      throw error;
    }
  }

  async stop(account) {
    const record = this.records.get(account);
    if (!record || !['starting', 'running', 'stopping'].includes(record.status)) return false;
    record.status = 'stopping';
    this.emit('process', publicRecord(record));

    await new Promise((resolve) => {
      let termTimer;
      let killTimer;
      const done = () => {
        clearTimeout(termTimer);
        clearTimeout(killTimer);
        resolve();
      };
      record.child.once('close', done);
      this.signalGroup(record, 'SIGINT');
      termTimer = setTimeout(() => this.signalGroup(record, 'SIGTERM'), this.stopTimeoutMs);
      killTimer = setTimeout(() => {
        this.signalGroup(record, 'SIGKILL');
        resolve();
      }, this.stopTimeoutMs * 2);
      termTimer.unref?.();
      killTimer.unref?.();
    });
    return true;
  }

  async stopAll() {
    const activeAccounts = [...this.records.values()]
      .filter((record) => ['starting', 'running', 'stopping'].includes(record.status))
      .map((record) => record.account);
    await Promise.all(activeAccounts.map((account) => this.stop(account)));
    return activeAccounts.length;
  }
}
