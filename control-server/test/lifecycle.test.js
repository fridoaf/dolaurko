import test from 'node:test';
import assert from 'node:assert/strict';

import { gracefulShutdown } from '../src/lifecycle.js';

test('graceful shutdown closes listeners, workers, and persistent SSE connections', async () => {
  const calls = [];
  let resolveClose;
  const closed = new Promise((resolve) => { resolveClose = resolve; });
  const server = {
    close(callback) {
      calls.push('close');
      closed.then(callback);
    },
    closeAllConnections() {
      calls.push('closeAllConnections');
      resolveClose();
    },
  };
  const supervisor = {
    async stopAll() { calls.push('stopAll'); return 0; },
  };

  await gracefulShutdown({ server, supervisor, signal: 'SIGTERM' });

  assert.deepEqual(calls, ['close', 'stopAll', 'closeAllConnections']);
});

test('graceful shutdown still destroys connections when worker shutdown fails', async () => {
  const calls = [];
  let resolveClose;
  const closed = new Promise((resolve) => { resolveClose = resolve; });
  const server = {
    close(callback) {
      calls.push('close');
      closed.then(callback);
    },
    closeAllConnections() {
      calls.push('closeAllConnections');
      resolveClose();
    },
  };
  const supervisor = {
    async stopAll() { calls.push('stopAll'); throw new Error('worker stop failed'); },
  };

  await assert.rejects(
    gracefulShutdown({ server, supervisor, signal: 'SIGTERM' }),
    /worker stop failed/,
  );
  assert.deepEqual(calls, ['close', 'stopAll', 'closeAllConnections']);
});
