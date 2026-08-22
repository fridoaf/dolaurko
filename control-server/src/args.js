function pushValue(args, flag, value) {
  if (value !== undefined) args.push(flag, String(value));
}

function pushEnabled(args, flag, value) {
  if (value === true) args.push(flag);
}

function pushDisabled(args, flag, value) {
  if (value === false) args.push(flag);
}

export function buildFarmArgs(account, options = {}) {
  const args = ['--account', account];
  pushEnabled(args, '--dry-run', options.dryRun);
  pushEnabled(args, '--state-only', options.stateOnly);
  pushValue(args, '--duration-minutes', options.durationMinutes);
  pushValue(args, '--max-taps', options.maxTaps);
  pushValue(args, '--speed-multiplier', options.speedMultiplier);
  pushValue(args, '--reserve-energy', options.reserveEnergy);
  pushValue(args, '--poll-seconds', options.pollSeconds);
  pushDisabled(args, '--no-dust', options.dust);
  pushDisabled(args, '--no-dust-task', options.dustTask);
  pushDisabled(args, '--no-free-wheel', options.freeWheel);
  pushDisabled(args, '--no-auto-upgrade', options.autoUpgrade);
  pushValue(args, '--chess-games', options.chessGames);
  pushValue(args, '--chess-bet', options.chessBet);
  pushValue(args, '--chess-reserve-gold', options.chessReserveGold);
  pushValue(args, '--chess-think-seconds', options.chessThinkSeconds);
  return args;
}

export function buildChessArgs(account, options = {}) {
  const args = ['--account', account];
  pushValue(args, '--games', options.games);
  pushValue(args, '--bet', options.bet);
  pushValue(args, '--reserve-gold', options.reserveGold);
  pushValue(args, '--engine', options.engine);
  pushValue(args, '--threads', options.threads);
  pushValue(args, '--hash-mb', options.hashMb);
  pushValue(args, '--think-seconds', options.thinkSeconds);
  pushValue(args, '--poll-seconds', options.pollSeconds);
  pushValue(args, '--game-timeout-minutes', options.gameTimeoutMinutes);
  pushEnabled(args, '--dry-run', options.dryRun);
  // Auto-restarts continue the saved budget ledger; manual starts reset it.
  // The watchdog may request continuation explicitly after a crash/reboot.
  if (Number(options.recoveryAttempt) > 0 || options.continueBudget === true) {
    args.push('--continue-budget');
  }
  return args;
}
