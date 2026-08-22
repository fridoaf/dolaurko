const ACCOUNT_PATTERN = /^[A-Za-z0-9][A-Za-z0-9_-]{0,63}$/;
const ENGINE_PATTERN = /^\/[A-Za-z0-9_./+ -]{1,511}$/;

export class ValidationError extends Error {
  constructor(message) {
    super(message);
    this.name = 'ValidationError';
    this.statusCode = 400;
  }
}

function requirePlainObject(value, label = 'body') {
  if (value === undefined) return {};
  if (value === null || typeof value !== 'object' || Array.isArray(value)) {
    throw new ValidationError(`${label} must be an object`);
  }
  return value;
}

function numberRule({ min, max, integer = false }) {
  return (value, key) => {
    if (typeof value !== 'number' || !Number.isFinite(value)) {
      throw new ValidationError(`${key} must be a finite number`);
    }
    if (integer && !Number.isInteger(value)) {
      throw new ValidationError(`${key} must be an integer`);
    }
    if (value < min || value > max) {
      throw new ValidationError(`${key} must be between ${min} and ${max}`);
    }
    return value;
  };
}

function booleanRule(value, key) {
  if (typeof value !== 'boolean') throw new ValidationError(`${key} must be a boolean`);
  return value;
}

function safePathRule(value, key) {
  if (typeof value !== 'string' || !ENGINE_PATTERN.test(value) || value.includes('..')) {
    throw new ValidationError(`${key} must be a safe absolute path`);
  }
  return value;
}

function engineRule(value) {
  return safePathRule(value, 'engine');
}

const farmRules = Object.freeze({
  dryRun: booleanRule,
  stateOnly: booleanRule,
  durationMinutes: numberRule({ min: 0, max: 10_080 }),
  maxTaps: numberRule({ min: 0, max: 1_000_000_000, integer: true }),
  speedMultiplier: numberRule({ min: 0.1, max: 100 }),
  reserveEnergy: numberRule({ min: 0, max: 1_000_000_000, integer: true }),
  pollSeconds: numberRule({ min: 1, max: 3_600, integer: true }),
  dust: booleanRule,
  dustTask: booleanRule,
  freeWheel: booleanRule,
  autoUpgrade: booleanRule,
  chessGames: numberRule({ min: 0, max: 1_000, integer: true }),
  chessBet: numberRule({ min: 0, max: 1_000_000_000, integer: true }),
  chessReserveGold: numberRule({ min: 0, max: 1_000_000_000, integer: true }),
  chessThinkSeconds: numberRule({ min: 0.01, max: 60 }),
});

const chessRules = Object.freeze({
  games: numberRule({ min: 0, max: 1_000, integer: true }),
  bet: numberRule({ min: 0, max: 1_000_000_000, integer: true }),
  reserveGold: numberRule({ min: 0, max: 1_000_000_000, integer: true }),
  engine: engineRule,
  threads: numberRule({ min: 1, max: 12, integer: true }),
  hashMb: numberRule({ min: 1, max: 2_048, integer: true }),
  thinkSeconds: numberRule({ min: 0.01, max: 60 }),
  pollSeconds: numberRule({ min: 0.1, max: 3_600 }),
  gameTimeoutMinutes: numberRule({ min: 0.1, max: 1_440 }),
  dryRun: booleanRule,
  continueBudget: booleanRule,
});

function validateOptions(value, rules, label) {
  const input = requirePlainObject(value, label);
  const output = {};
  for (const [key, raw] of Object.entries(input)) {
    const rule = rules[key];
    if (!rule) throw new ValidationError(`unknown option: ${key}`);
    output[key] = rule(raw, key);
  }
  return output;
}

export function validateFarmOptions(value) {
  return validateOptions(value, farmRules, 'farm options');
}

export function validateChessOptions(value) {
  return validateOptions(value, chessRules, 'chess options');
}

export function validateMode(value) {
  if (value !== 'farm' && value !== 'chess') {
    throw new ValidationError('mode must be farm or chess');
  }
  return value;
}

export function validateAccount(value, savedAccounts) {
  if (typeof value !== 'string' || !ACCOUNT_PATTERN.test(value)) {
    throw new ValidationError('account has an invalid name');
  }
  if (!Array.isArray(savedAccounts) || !savedAccounts.includes(value)) {
    throw new ValidationError('account is not a saved account');
  }
  return value;
}

export function validateAccountName(value) {
  if (typeof value !== 'string' || !ACCOUNT_PATTERN.test(value)) {
    throw new ValidationError('account has an invalid name');
  }
  return value;
}

export function validateStartRequest(value, mode, savedAccounts) {
  const body = requirePlainObject(value);
  for (const key of Object.keys(body)) {
    if (key !== 'account' && key !== 'options') throw new ValidationError(`unknown field: ${key}`);
  }
  const account = validateAccount(body.account, savedAccounts);
  const options = mode === 'farm'
    ? validateFarmOptions(body.options)
    : validateChessOptions(body.options);
  return { account, options };
}

export function validateBatchRequest(value, savedAccounts) {
  const body = requirePlainObject(value);
  for (const key of Object.keys(body)) {
    if (key !== 'mode' && key !== 'accounts' && key !== 'options') {
      throw new ValidationError(`unknown field: ${key}`);
    }
  }
  const mode = validateMode(body.mode);
  if (!Array.isArray(body.accounts) || body.accounts.length < 1 || body.accounts.length > 100) {
    throw new ValidationError('accounts must be an array containing 1 to 100 account names');
  }
  const accounts = [...new Set(body.accounts.map((account) => validateAccount(account, savedAccounts)))];
  const options = mode === 'farm'
    ? validateFarmOptions(body.options)
    : validateChessOptions(body.options);
  return { mode, accounts, options };
}

export function validateLogLimit(value) {
  if (value === undefined) return 500;
  if (!/^\d+$/.test(String(value))) throw new ValidationError('limit must be an integer');
  const limit = Number(value);
  if (limit < 1 || limit > 500) throw new ValidationError('limit must be between 1 and 500');
  return limit;
}

export function validateAccountList(value, savedAccounts, { allowEmpty = false } = {}) {
  if (!Array.isArray(value) || (!allowEmpty && value.length < 1) || value.length > 100) {
    throw new ValidationError(`accounts must be an array containing ${allowEmpty ? '0' : '1'} to 100 account names`);
  }
  return [...new Set(value.map((account) => validateAccount(account, savedAccounts)))];
}

export function validateAuthRequest(value) {
  const body = requirePlainObject(value);
  for (const key of Object.keys(body)) {
    if (key !== 'account' && key !== 'url') throw new ValidationError(`unknown field: ${key}`);
  }
  const account = validateAccountName(body.account);
  if (typeof body.url !== 'string' || body.url.trim().length < 20 || body.url.length > 64 * 1024) {
    throw new ValidationError('url must be a valid Telegram Mini App URL or initData');
  }
  const url = body.url.trim();
  const telegramPayload = /(?:tgWebAppData|query_id|auth_date|hash)=/i.test(url);
  let safeProtocol = false;
  try {
    const parsed = new URL(url);
    safeProtocol = parsed.protocol === 'https:';
  } catch {
    safeProtocol = false;
  }
  if (!telegramPayload || (!safeProtocol && !/^query_id=/i.test(url))) {
    throw new ValidationError('url must be an HTTPS Telegram Mini App URL or initData');
  }
  return { account, url };
}
