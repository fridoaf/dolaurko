import { readdir } from 'node:fs/promises';

export async function listSavedAccounts(dataDirectory) {
  let entries;
  try {
    entries = await readdir(dataDirectory, { withFileTypes: true });
  } catch (error) {
    if (error?.code === 'ENOENT') return [];
    throw error;
  }

  return entries
    .filter((entry) => entry.isFile())
    .map((entry) => entry.name)
    .filter((name) => !name.startsWith('.') && !name.endsWith('.lock') && !name.endsWith('~'))
    .filter((name) => /^[A-Za-z0-9][A-Za-z0-9_-]{0,63}$/.test(name))
    .sort((left, right) => left.localeCompare(right));
}
