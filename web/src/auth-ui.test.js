import { flushPromises, mount } from '@vue/test-utils'
import { beforeAll, beforeEach, describe, expect, it, vi } from 'vitest'

const apiMock = vi.hoisted(() => ({
  health: vi.fn(),
  accounts: vi.fn(),
  processes: vi.fn(),
  status: vi.fn(),
  allLogs: vi.fn(),
  logs: vi.fn(),
  saveAuth: vi.fn(),
  removeAuth: vi.fn(),
}))

vi.mock('./api.js', () => ({ api: apiMock }))

import App from './App.vue'

class EventSourceStub {
  addEventListener() {}
  close() {}
}

beforeAll(() => {
  vi.stubGlobal('EventSource', EventSourceStub)
  HTMLDialogElement.prototype.showModal = function showModal() { this.setAttribute('open', '') }
  HTMLDialogElement.prototype.close = function close() {
    this.removeAttribute('open')
    this.dispatchEvent(new Event('close'))
  }
})

beforeEach(() => {
  vi.clearAllMocks()
  apiMock.health.mockResolvedValue({ ok: true })
  apiMock.accounts.mockResolvedValue({ accounts: [] })
  apiMock.processes.mockResolvedValue({ processes: [] })
  apiMock.status.mockResolvedValue({ accounts: [] })
  apiMock.allLogs.mockResolvedValue({ logs: [] })
  apiMock.logs.mockResolvedValue({ logs: [] })
  apiMock.saveAuth.mockResolvedValue({ ok: true, account: 'akun_baru' })
  apiMock.removeAuth.mockResolvedValue({ ok: true, account: 'akun_idle' })
})

describe('pengelolaan auth akun', () => {
  it('menambah auth dari empty state lalu membersihkan secret dan menutup dialog', async () => {
    const wrapper = mount(App)
    await flushPromises()

    await wrapper.get('[data-test="empty-add-auth"]').trigger('click')
    const dialog = wrapper.get('[data-test="auth-dialog"]')
    expect(dialog.attributes()).toHaveProperty('open')

    await wrapper.get('[data-test="auth-account"]').setValue('akun_baru')
    await wrapper.get('[data-test="auth-url"]').setValue('https://example.invalid/#tgWebAppData=secret')
    await wrapper.get('[data-test="auth-form"]').trigger('submit')
    await flushPromises()

    expect(apiMock.saveAuth).toHaveBeenCalledWith('akun_baru', 'https://example.invalid/#tgWebAppData=secret')
    expect(wrapper.get('[data-test="auth-url"]').element.value).toBe('')
    expect(dialog.attributes()).not.toHaveProperty('open')
    expect(wrapper.text()).toContain('Auth akun berhasil disimpan.')
  })

  it('tidak pernah prefill URL saat edit dan mengunci nama akun', async () => {
    apiMock.accounts.mockResolvedValue({ accounts: [{ name: 'akun_idle' }] })
    apiMock.status.mockResolvedValue({ accounts: [{ name: 'akun_idle', status: 'idle' }] })
    const wrapper = mount(App)
    await flushPromises()

    await wrapper.get('[aria-label="Edit auth akun akun_idle"]').trigger('click')

    expect(wrapper.get('[data-test="auth-account"]').element.value).toBe('akun_idle')
    expect(wrapper.get('[data-test="auth-account"]').attributes()).toHaveProperty('readonly')
    expect(wrapper.get('[data-test="auth-url"]').element.value).toBe('')
  })

  it('meminta konfirmasi remove lalu menyegarkan daftar akun', async () => {
    apiMock.accounts.mockResolvedValue({ accounts: [{ name: 'akun_idle' }] })
    apiMock.status.mockResolvedValue({ accounts: [{ name: 'akun_idle', status: 'idle' }] })
    const wrapper = mount(App)
    await flushPromises()

    await wrapper.get('[aria-label="Remove auth akun akun_idle"]').trigger('click')
    expect(wrapper.get('[data-test="remove-dialog"]').attributes()).toHaveProperty('open')
    await wrapper.get('[data-test="confirm-remove"]').trigger('click')
    await flushPromises()

    expect(apiMock.removeAuth).toHaveBeenCalledWith('akun_idle')
    expect(apiMock.accounts).toHaveBeenCalledTimes(2)
    expect(wrapper.text()).toContain('Auth akun berhasil dihapus.')
  })

  it('menonaktifkan edit dan remove saat proses akun aktif tetapi Add auth tetap tersedia', async () => {
    apiMock.accounts.mockResolvedValue({ accounts: [{ name: 'akun_live' }] })
    apiMock.processes.mockResolvedValue({ processes: [{ account: 'akun_live', mode: 'chess', status: 'running' }] })
    const wrapper = mount(App)
    await flushPromises()

    expect(wrapper.get('[aria-label="Edit auth akun akun_live"]').attributes()).toHaveProperty('disabled')
    expect(wrapper.get('[aria-label="Remove auth akun akun_live"]').attributes()).toHaveProperty('disabled')
    expect(wrapper.get('[data-test="add-auth"]').attributes()).not.toHaveProperty('disabled')
    expect(wrapper.text()).toContain('Auth terkunci selama proses running.')
  })
})
