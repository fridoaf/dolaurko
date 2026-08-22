import { spawn as nodeSpawn } from 'node:child_process';

const MAX_OUTPUT_BYTES = 256 * 1024;

export class AdapterError extends Error {
  constructor(message, statusCode = 400) {
    super(message);
    this.name = 'AdapterError';
    this.statusCode = statusCode;
  }
}

function safeMessage(value) {
  const text = String(value || 'Adapter gagal.');
  if (/query_id=|launchParams|launch-params|tgWebAppData|user=%7B/i.test(text)) {
    return 'Credential atau autentikasi ditolak; buka ulang Mini App dari DM bot.';
  }
  return text.slice(0, 240);
}

export function runJsonAdapter({ pythonPath, script, args = [], stdin, spawnImpl = nodeSpawn, timeoutMs = 45_000 }) {
  return new Promise((resolve, reject) => {
    const child = spawnImpl(pythonPath, [script, ...args], {
      shell: false,
      detached: false,
      stdio: ['pipe', 'pipe', 'pipe'],
      env: process.env,
    });
    let stdout = '';
    let stderr = '';
    let outputBytes = 0;
    let settled = false;

    const finish = (callback, value) => {
      if (settled) return;
      settled = true;
      clearTimeout(timer);
      callback(value);
    };
    const timer = setTimeout(() => {
      child.kill('SIGKILL');
      finish(reject, new AdapterError('Permintaan ke URKO melewati batas waktu.', 504));
    }, timeoutMs);
    timer.unref?.();

    const collect = (target) => (chunk) => {
      outputBytes += chunk.length;
      if (outputBytes > MAX_OUTPUT_BYTES) {
        child.kill('SIGKILL');
        finish(reject, new AdapterError('Output adapter melewati batas aman.', 502));
        return;
      }
      if (target === 'stdout') stdout += chunk.toString('utf8');
      else stderr += chunk.toString('utf8');
    };
    child.stdout.on('data', collect('stdout'));
    child.stderr.on('data', collect('stderr'));
    child.once('error', (error) => finish(reject, new AdapterError(safeMessage(error), 502)));
    child.once('close', (code) => {
      if (settled) return;
      let data;
      try {
        data = JSON.parse(stdout.trim() || '{}');
      } catch {
        finish(reject, new AdapterError(safeMessage(stderr || 'Adapter mengembalikan respons non-JSON.'), 502));
        return;
      }
      if (code !== 0 || data.ok === false) {
        finish(reject, new AdapterError(safeMessage(data.error || stderr), code === 2 ? 400 : 502));
        return;
      }
      finish(resolve, data);
    });

    if (stdin !== undefined) child.stdin.end(String(stdin));
    else child.stdin.end();
  });
}

export function createAdapters({ pythonPath, statusScript, authScript, spawnImpl }) {
  return {
    readStatus(accounts) {
      const args = ['--accounts', accounts.join(','), '--timeout', '20'];
      return runJsonAdapter({ pythonPath, script: statusScript, args, spawnImpl, timeoutMs: 60_000 });
    },
    saveAuth(account, url) {
      return runJsonAdapter({
        pythonPath,
        script: authScript,
        args: ['save', '--account', account],
        stdin: url,
        spawnImpl,
      });
    },
    clearAuth(account) {
      return runJsonAdapter({
        pythonPath,
        script: authScript,
        args: ['clear', '--account', account],
        spawnImpl,
      });
    },
  };
}
