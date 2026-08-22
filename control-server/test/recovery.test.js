import test from 'node:test';
import assert from 'node:assert/strict';

import { RecoveryAdvisor, deterministicRecovery } from '../src/recovery.js';

test('auth failure always fails closed and requires fresh auth', () => {
  const decision = deterministicRecovery({
    mode: 'chess', exitCode: 2, logs: [{ line: 'Error: auth ditolak/kedaluwarsa; buka ulang Mini App' }], recoveryAttempt: 0,
  });
  assert.equal(decision.action, 'stop_needs_auth');
  assert.equal(decision.autoRestart, false);
});

test('chess non-auth error auto-restarts up to 3 times with backoff', () => {
  const d0 = deterministicRecovery({ mode: 'chess', exitCode: 2, logs: [{ line: 'Error: request timed out' }], recoveryAttempt: 0 });
  assert.equal(d0.action, 'retry_after_backoff');
  assert.equal(d0.autoRestart, true);
  assert.equal(d0.delayMs, 10_000);

  const d2 = deterministicRecovery({ mode: 'chess', exitCode: 2, logs: [{ line: 'timeout' }], recoveryAttempt: 2 });
  assert.equal(d2.autoRestart, true);
  assert.equal(d2.delayMs, 30_000);

  const d3 = deterministicRecovery({ mode: 'chess', exitCode: 2, logs: [{ line: 'timeout' }], recoveryAttempt: 3 });
  assert.equal(d3.action, 'stop_needs_manual_review');
  assert.equal(d3.autoRestart, false);
});

test('farm transient error can retry up to 3 times with bounded backoff', () => {
  const d1 = deterministicRecovery({ mode: 'farm', exitCode: 2, logs: [{ line: 'Socket connection reset' }], recoveryAttempt: 1 });
  assert.equal(d1.action, 'retry_after_backoff');
  assert.equal(d1.autoRestart, true);
  assert.equal(d1.delayMs, 30_000);

  const d3 = deterministicRecovery({ mode: 'farm', exitCode: 2, logs: [{ line: 'timeout' }], recoveryAttempt: 3 });
  assert.equal(d3.autoRestart, false);
});

test('AI can propose chess restart and it is honored', async () => {
  const advisor = new RecoveryAdvisor({
    baseUrl: 'http://model.local/v1', apiKey: 'test-key', model: 'classifier',
    fetchImpl: async () => ({
      ok: true,
      json: async () => ({ choices: [{ message: { content: '{"action":"retry_after_backoff","reason":"restart chess"}' } }] }),
    }),
  });
  const fallback = deterministicRecovery({ mode: 'chess', exitCode: 2, logs: [{ line: 'timeout' }], recoveryAttempt: 0 });
  const decision = await advisor.advise({ mode: 'chess', exitCode: 2, logs: [{ line: 'timeout' }], recoveryAttempt: 0 }, fallback);
  assert.equal(decision.action, 'retry_after_backoff');
  assert.equal(decision.source, 'ai');
  assert.equal(decision.autoRestart, true);
});

test('AI cannot override auth failure to restart', async () => {
  const advisor = new RecoveryAdvisor({
    baseUrl: 'http://model.local/v1', apiKey: 'test-key', model: 'classifier',
    fetchImpl: async () => ({
      ok: true,
      json: async () => ({ choices: [{ message: { content: '{"action":"retry_after_backoff","reason":"just retry"}' } }] }),
    }),
  });
  const fallback = deterministicRecovery({ mode: 'chess', exitCode: 2, logs: [{ line: '401 unauthorized' }], recoveryAttempt: 0 });
  const decision = await advisor.advise({ mode: 'chess', exitCode: 2, logs: [{ line: '401 unauthorized' }], recoveryAttempt: 0 }, fallback);
  assert.equal(decision.action, 'stop_needs_auth');
  assert.equal(decision.autoRestart, false);
});

// No credentials are sent in this fixture. The real advisor receives only
// redacted process-log text and does not receive Telegram launch data.
