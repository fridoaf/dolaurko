const ACTIONS = new Set([
  'resume_active_game',
  'start_next_game',
  'retry_after_backoff',
  'restart_engine',
  'stop_needs_auth',
  'stop_needs_manual_review',
]);

const AUTH_PATTERN = /\b(?:401|403|auth(?:entication)?\s*(?:ditolak|expired|kedaluwarsa|failed)|unauthori[sz]ed|forbidden)\b/i;
const TRANSIENT_PATTERN = /\b(?:429|5\d\d|timeout|timed out|socket|connection reset|network|table busy|try again|retry)\b/i;
const TERMINAL_GAME_PATTERN = /(?:game|partida).*?(?:already )?(?:ended|finished)|(?:already )?(?:ended|finished).*?(?:game|partida)/i;
const DRAW_PATTERN = /\b(?:draw|empate|tablas)\b/i;

function compactLogs(logs = [], limit = 80) {
  return logs.slice(-limit).map((entry) => String(entry.line || '')).filter(Boolean);
}

export function deterministicRecovery({ mode, exitCode, logs = [], recoveryAttempt = 0, maxAttempts = 3 }) {
  const text = compactLogs(logs).join('\n');
  if (AUTH_PATTERN.test(text)) {
    return {
      action: 'stop_needs_auth',
      source: 'rule',
      reason: 'Auth URKO ditolak atau kedaluwarsa; URL Mini App baru diperlukan.',
      autoRestart: false,
    };
  }
  // Chess: always restart unless auth error. Terminal draw is handled inside
  // urko_chess.py itself so a process exit here means something unexpected.
  if (mode === 'chess' && recoveryAttempt < maxAttempts) {
    return {
      action: 'retry_after_backoff',
      source: 'rule',
      reason: `Chess worker exit (code ${exitCode}); restart #${recoveryAttempt + 1}/${maxAttempts} dengan konfigurasi sama.`,
      autoRestart: true,
      delayMs: 10_000 * (recoveryAttempt + 1),
    };
  }
  if (mode === 'farm' && recoveryAttempt < maxAttempts && (exitCode !== 0 || TRANSIENT_PATTERN.test(text))) {
    return {
      action: 'retry_after_backoff',
      source: 'rule',
      reason: 'Worker farm berhenti; restart dengan konfigurasi yang sama.',
      autoRestart: true,
      delayMs: 15_000 * (recoveryAttempt + 1),
    };
  }
  return {
    action: 'stop_needs_manual_review',
    source: 'rule',
    reason: `Sudah restart ${recoveryAttempt}x masih gagal. Perlu pengecekan manual.`,
    autoRestart: false,
  };
}

function parseAssistantJson(payload) {
  const message = payload?.choices?.[0]?.message;
  const content = message?.content || message?.reasoning_content;
  if (typeof content !== 'string') return null;
  const match = content.match(/\{[\s\S]*\}/);
  if (!match) return null;
  try {
    const parsed = JSON.parse(match[0]);
    return ACTIONS.has(parsed.action) ? parsed : null;
  } catch {
    return null;
  }
}

export class RecoveryAdvisor {
  constructor({ baseUrl = process.env.URKO_RECOVERY_AI_BASE_URL, apiKey = process.env.URKO_RECOVERY_AI_KEY, model = process.env.URKO_RECOVERY_AI_MODEL, fetchImpl = globalThis.fetch } = {}) {
    this.baseUrl = baseUrl?.replace(/\/$/, '') || null;
    this.apiKey = apiKey || null;
    this.model = model || null;
    this.fetchImpl = fetchImpl;
  }

  get enabled() {
    return Boolean(this.baseUrl && this.apiKey && this.model && this.fetchImpl);
  }

  async advise(context, fallback) {
    if (!this.enabled) return fallback;
    const controller = new AbortController();
    const timeout = setTimeout(() => controller.abort(), 8_000);
    timeout.unref?.();
    try {
      const response = await this.fetchImpl(`${this.baseUrl}/chat/completions`, {
        method: 'POST',
        headers: {
          Authorization: `Bearer ${this.apiKey}`,
          'Content-Type': 'application/json',
        },
        signal: controller.signal,
        body: JSON.stringify({
          model: this.model,
          temperature: 0,
          max_tokens: 180,
          messages: [
            {
              role: 'system',
              content: 'Classify an URKO worker failure. Return JSON only: {"action":"resume_active_game|start_next_game|retry_after_backoff|restart_engine|stop_needs_auth|stop_needs_manual_review","reason":"short"}. Never propose shell commands, auth replacement, wagers, moves, or retries of a Chess entry/move.',
            },
            {
              role: 'user',
              content: JSON.stringify({
                mode: context.mode,
                exitCode: context.exitCode,
                recoveryAttempt: context.recoveryAttempt,
                logs: compactLogs(context.logs, 80),
                deterministicFallback: fallback.action,
              }),
            },
          ],
        }),
      });
      if (!response.ok) return fallback;
      const proposed = parseAssistantJson(await response.json());
      if (!proposed) return fallback;
      // Auth errors always stop — AI cannot override that.
      if (proposed.action === 'stop_needs_auth' || fallback.action === 'stop_needs_auth') {
        return { ...fallback, action: 'stop_needs_auth', source: 'ai-confirmed-auth', autoRestart: false };
      }
      return {
        ...fallback,
        action: proposed.action,
        source: 'ai',
        reason: String(proposed.reason || fallback.reason).slice(0, 240),
        autoRestart: proposed.action === 'retry_after_backoff' && fallback.autoRestart,
      };
    } catch {
      return fallback;
    } finally {
      clearTimeout(timeout);
    }
  }
}

export { ACTIONS };
