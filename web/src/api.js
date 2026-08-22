export class ApiError extends Error {
  constructor(message, status = 0, detail = null) {
    super(message)
    this.name = 'ApiError'
    this.status = status
    this.detail = detail
  }
}

async function request(path, options = {}) {
  const response = await fetch(path, {
    ...options,
    headers: {
      Accept: 'application/json',
      ...(options.body ? { 'Content-Type': 'application/json' } : {}),
      ...options.headers,
    },
  })

  const contentType = response.headers.get('content-type') || ''
  const data = contentType.includes('application/json')
    ? await response.json().catch(() => null)
    : await response.text().catch(() => '')

  if (!response.ok) {
    const message = data?.error || data?.message || `Permintaan gagal dengan status ${response.status}.`
    throw new ApiError(message, response.status, data)
  }
  return data
}

export const api = {
  health: () => request('/api/health'),
  accounts: () => request('/api/accounts'),
  status: (accounts) => request('/api/accounts/status', {
    method: 'POST',
    body: JSON.stringify({ accounts }),
  }),
  saveAuth: (account, url) => request('/api/accounts/auth', {
    method: 'POST',
    body: JSON.stringify({ account, url }),
  }),
  removeAuth: (account) => request(`/api/accounts/${encodeURIComponent(account)}/auth`, {
    method: 'DELETE',
  }),
  processes: () => request('/api/processes'),
  logs: (account) => request(`/api/logs?account=${encodeURIComponent(account)}`),
  allLogs: () => request('/api/logs?limit=500'),
  farm: (accounts, options) => request('/api/processes/farm', {
    method: 'POST',
    body: JSON.stringify({ accounts, options }),
  }),
  chess: (accounts, options) => request('/api/processes/chess', {
    method: 'POST',
    body: JSON.stringify({ accounts, options }),
  }),
  stop: (accounts) => request('/api/processes/stop', {
    method: 'POST',
    body: JSON.stringify({ accounts }),
  }),
  getRecovery: () => request('/api/recovery'),
  updateRecovery: (maxRecoveryAttempts) => request('/api/recovery', {
    method: 'PATCH',
    body: JSON.stringify({ maxRecoveryAttempts }),
  }),
  chessStats: () => request('/api/chess/stats'),
}
