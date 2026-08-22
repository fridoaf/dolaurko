import { afterEach, describe, expect, it, vi } from 'vitest'

import { api } from './api.js'

afterEach(() => {
  vi.unstubAllGlobals()
})

describe('helper auth API', () => {
  it('menyimpan auth lewat JSON tanpa mengubah URL', async () => {
    const fetchMock = vi.fn().mockResolvedValue(new Response(
      JSON.stringify({ ok: true, account: 'akun baru' }),
      { status: 201, headers: { 'content-type': 'application/json' } },
    ))
    vi.stubGlobal('fetch', fetchMock)

    const url = 'https://example.invalid/#tgWebAppData=secret'
    await expect(api.saveAuth('akun baru', url)).resolves.toEqual({ ok: true, account: 'akun baru' })
    expect(fetchMock).toHaveBeenCalledOnce()
    expect(fetchMock).toHaveBeenCalledWith('/api/accounts/auth', expect.objectContaining({
      method: 'POST',
      body: JSON.stringify({ account: 'akun baru', url }),
    }))
  })

  it('menghapus auth memakai nama akun yang di-encode pada path', async () => {
    const fetchMock = vi.fn().mockResolvedValue(new Response(
      JSON.stringify({ ok: true, account: 'akun dua' }),
      { status: 200, headers: { 'content-type': 'application/json' } },
    ))
    vi.stubGlobal('fetch', fetchMock)

    await api.removeAuth('akun dua')

    expect(fetchMock).toHaveBeenCalledWith('/api/accounts/akun%20dua/auth', expect.objectContaining({
      method: 'DELETE',
    }))
  })
})