import test from 'node:test';
import assert from 'node:assert/strict';

import {
  ValidationError,
  validateAccount,
  validateFarmOptions,
  validateChessOptions,
  validateBatchRequest,
} from '../src/validators.js';
import { buildFarmArgs, buildChessArgs } from '../src/args.js';

test('validateAccount only accepts a saved account from the supplied allowlist', () => {
  assert.equal(validateAccount('akun-2', ['default', 'akun-2']), 'akun-2');
  assert.throws(() => validateAccount('../secret', ['default']), ValidationError);
  assert.throws(() => validateAccount('missing', ['default']), /saved account/i);
});

test('farm validation rejects unknown keys, wrong types, and out-of-range values', () => {
  assert.deepEqual(validateFarmOptions({ dryRun: true, pollSeconds: 30 }), {
    dryRun: true,
    pollSeconds: 30,
  });
  assert.throws(() => validateFarmOptions({ shell: true }), /unknown option/i);
  assert.throws(() => validateFarmOptions({ dryRun: 'true' }), /boolean/i);
  assert.throws(() => validateFarmOptions({ speedMultiplier: 0 }), /between/i);
});

test('chess validation accepts supported controls and constrains engine paths', () => {
  assert.deepEqual(
    validateChessOptions({
      games: 4,
      engine: '/usr/games/stockfish',
      thinkSeconds: 0.2,
      threads: 2,
      hashMb: 128,
    }),
    {
      games: 4,
      engine: '/usr/games/stockfish',
      thinkSeconds: 0.2,
      threads: 2,
      hashMb: 128,
    },
  );
  assert.throws(() => validateChessOptions({ engine: '../../bin/sh' }), /engine/i);
  assert.throws(() => validateChessOptions({ games: 1.5 }), /integer/i);
});

test('argument builders return argv arrays with no shell interpolation', () => {
  assert.deepEqual(
    buildFarmArgs('akun2', {
      dryRun: true,
      durationMinutes: 12.5,
      dust: false,
      autoUpgrade: false,
      chessGames: 2,
    }),
    [
      '--account', 'akun2', '--dry-run', '--duration-minutes', '12.5',
      '--no-dust', '--no-auto-upgrade', '--chess-games', '2',
    ],
  );
  assert.deepEqual(
    buildChessArgs('akun2', {
      games: 3,
      bet: 3000,
      reserveGold: 100,
      threads: 2,
      hashMb: 128,
      dryRun: true,
    }),
    [
      '--account', 'akun2', '--games', '3', '--bet', '3000',
      '--reserve-gold', '100', '--threads', '2', '--hash-mb', '128',
      '--dry-run',
    ],
  );
});

test('batch request deduplicates accounts and validates mode/options', () => {
  assert.deepEqual(
    validateBatchRequest(
      { mode: 'farm', accounts: ['default', 'akun2', 'default'], options: { maxTaps: 10 } },
      ['default', 'akun2'],
    ),
    { mode: 'farm', accounts: ['default', 'akun2'], options: { maxTaps: 10 } },
  );
  assert.throws(
    () => validateBatchRequest({ mode: 'other', accounts: ['default'] }, ['default']),
    /mode/i,
  );
});
