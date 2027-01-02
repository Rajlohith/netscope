import { createPinia, setActivePinia } from 'pinia'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

import { ApiError } from '@/api/errors'
import { useActivityStore } from '@/stores/activity'
import { useAnalyticsStore } from '@/stores/analytics'
import { useAuthStore } from '@/stores/auth'
import { useCaptureDetailStore } from '@/stores/captureDetail'
import { useCapturesStore } from '@/stores/captures'
import { useDashboardStore } from '@/stores/dashboard'

vi.mock('@/api/auth', () => ({ authApi: { me: vi.fn(), login: vi.fn(), register: vi.fn(), logout: vi.fn() } }))
vi.mock('@/api/client', () => ({
  resetCsrfToken: vi.fn(),
  setExpectedUserId: vi.fn(),
  setSessionToken: vi.fn(),
  clearSessionToken: vi.fn(),
  getSessionToken: vi.fn(() => null),
}))
const { authApi } = await import('@/api/auth')
const { clearSessionToken, resetCsrfToken, setExpectedUserId, setSessionToken } = await import('@/api/client')

const alice = { id: 'user-a', email: 'alice@example.com' }
const bob = { id: 'user-b', email: 'bob@example.com' }

class MockBroadcastChannel {
  static channels = new Map()
  constructor(name) {
    this.name = name
    this.onmessage = null
    if (!MockBroadcastChannel.channels.has(name)) MockBroadcastChannel.channels.set(name, new Set())
    MockBroadcastChannel.channels.get(name).add(this)
  }
  postMessage(data) {
    for (const peer of MockBroadcastChannel.channels.get(this.name) || []) {
      if (peer !== this && typeof peer.onmessage === 'function') {
        peer.onmessage({ data })
      }
    }
  }
  close() {
    MockBroadcastChannel.channels.get(this.name)?.delete(this)
  }
}

beforeEach(() => {
  setActivePinia(createPinia())
  vi.clearAllMocks()
  localStorage.clear()
  sessionStorage.clear()
  MockBroadcastChannel.channels.clear()
})

afterEach(() => {
  useAuthStore().stopCrossTabSync()
  vi.unstubAllGlobals()
})

describe('auth store', () => {
  it('starts unknown and resolves the session once', async () => {
    authApi.me.mockResolvedValue({ user: alice })
    const auth = useAuthStore()
    expect(auth.status).toBe('unknown')
    await Promise.all([auth.ensureLoaded(), auth.ensureLoaded()])
    await auth.ensureLoaded()
    expect(authApi.me).toHaveBeenCalledTimes(1)
    expect(auth.isAuthenticated).toBe(true)
    expect(auth.user).toEqual(alice)
  })

  it('is anonymous after a 401 and unknown when the server is unreachable', async () => {
    authApi.me.mockRejectedValueOnce(new ApiError({ message: 'no', status: 401 }))
    const auth = useAuthStore()
    await auth.ensureLoaded()
    expect(auth.status).toBe('anonymous')

    setActivePinia(createPinia())
    authApi.me.mockRejectedValueOnce(new ApiError({ message: 'down', kind: 'network' }))
    const second = useAuthStore()
    await second.ensureLoaded()
    expect(second.status).toBe('unknown') // not claimed anonymous: the API will still decide
  })

  it('logs in and registers, and starts from a clean slate for the new user', async () => {
    authApi.login.mockResolvedValue({ user: alice })
    authApi.register.mockResolvedValue({ user: alice })
    const captures = useCapturesStore()
    captures.items = [{ id: 'someone-elses' }]
    const auth = useAuthStore()

    await auth.login({ email: 'alice@example.com', password: 'pw' })
    expect(authApi.login).toHaveBeenCalledWith({ email: 'alice@example.com', password: 'pw' })
    expect(auth.user).toEqual(alice)
    expect(captures.items).toEqual([]) // nothing of a previous session survives a login

    await auth.register({ email: 'alice@example.com', password: 'pw' })
    expect(auth.isAuthenticated).toBe(true)
  })

  it('leaves state untouched when login fails, and lets the error reach the caller', async () => {
    authApi.login.mockRejectedValue(new ApiError({ message: 'Invalid email or password.', status: 401 }))
    const auth = useAuthStore()
    await expect(auth.login({})).rejects.toThrow('Invalid email or password.')
    expect(auth.isAuthenticated).toBe(false)
  })

  it('signs out locally even if the server call fails, wiping user data and the CSRF token', async () => {
    authApi.logout.mockRejectedValue(new ApiError({ message: 'down', kind: 'network' }))
    const auth = useAuthStore()
    auth.user = alice
    auth.status = 'authenticated'
    useDashboardStore().data = { totals: {} }
    await expect(auth.signOut()).rejects.toBeTruthy()
    expect(auth.status).toBe('anonymous')
    expect(auth.user).toBeNull()
    expect(useDashboardStore().data).toBeNull()
    expect(resetCsrfToken).toHaveBeenCalled()
  })

  it('stores only opaque per-tab credentials in sessionStorage and never writes to localStorage', async () => {
    authApi.login.mockResolvedValue({
      user: alice,
      session_token: 'opaque-token-a',
      csrf_token: 'csrf-a',
      expires_at: '2027-01-09T00:00:00+00:00',
    })
    await useAuthStore().login({ email: 'alice@example.com', password: 'secret' })
    expect(localStorage.length).toBe(0)
    const saved = JSON.parse(sessionStorage.getItem('netscope.tabSession'))
    expect(saved).toEqual({
      token: 'opaque-token-a',
      csrfToken: 'csrf-a',
      userId: 'user-a',
      expiresAt: '2027-01-09T00:00:00+00:00',
    })
    expect(JSON.stringify(saved)).not.toContain('secret')
    expect(JSON.stringify(saved)).not.toContain('alice@example.com')
    expect(setSessionToken).toHaveBeenCalledWith('opaque-token-a', 'csrf-a', 'user-a')
  })

  it('hydrates this tab token from sessionStorage on refresh and verifies via /auth/me', async () => {
    sessionStorage.setItem(
      'netscope.tabSession',
      JSON.stringify({ token: 'persisted-tok', csrfToken: 'persisted-csrf', userId: 'user-a', expiresAt: null }),
    )
    authApi.me.mockResolvedValue({ user: alice })

    const auth = useAuthStore()
    await auth.ensureLoaded()
    expect(setSessionToken).toHaveBeenCalledWith('persisted-tok', 'persisted-csrf', 'user-a')
    expect(auth.user).toEqual(alice)
    expect(auth.isAuthenticated).toBe(true)
  })

  it('clears only this tab sessionStorage and stores on logout', async () => {
    authApi.logout.mockResolvedValue({ status: 'logged_out' })
    sessionStorage.setItem(
      'netscope.tabSession',
      JSON.stringify({ token: 'tok-a', csrfToken: 'csrf-a', userId: 'user-a', expiresAt: null }),
    )
    const auth = useAuthStore()
    auth.user = alice
    auth.status = 'authenticated'

    await auth.signOut()
    expect(sessionStorage.getItem('netscope.tabSession')).toBeNull()
    expect(clearSessionToken).toHaveBeenCalled()
    expect(localStorage.length).toBe(0)
  })

  it('detects user ID mismatch on /auth/me and clears every user-specific store', async () => {
    const auth = useAuthStore()
    const onChanged = vi.fn()
    auth.startCrossTabSync(onChanged)
    auth.user = alice
    auth.status = 'authenticated'

    useActivityStore().items = [{ id: 'ev-1' }]
    useAnalyticsStore().document = { kpis: {} }
    useCapturesStore().items = [{ id: 'cap-1' }]
    useDashboardStore().data = { totals: { captures: 1 } }
    useCaptureDetailStore().capture = { id: 'cap-1' }

    authApi.me.mockResolvedValue({ user: bob, resources: { plan: 'pro' } })
    const accepted = await auth.refreshResources()

    expect(accepted).toBe(false)
    expect(auth.user).toBeNull()
    expect(auth.resources).toBeNull()
    expect(auth.status).toBe('anonymous')
    expect(auth.sessionNotice).toMatch(/different account/i)
    expect(useActivityStore().items).toEqual([])
    expect(useAnalyticsStore().document).toBeNull()
    expect(useCapturesStore().items).toEqual([])
    expect(useDashboardStore().data).toBeNull()
    expect(useCaptureDetailStore().capture).toBeNull()
    expect(setExpectedUserId).toHaveBeenLastCalledWith(null)
    expect(resetCsrfToken).toHaveBeenCalled()
    expect(onChanged).toHaveBeenCalledWith('switched')
  })

  it('re-verifies this tab session when the tab regains focus', async () => {
    const auth = useAuthStore()
    const onChanged = vi.fn()
    auth.startCrossTabSync(onChanged)
    auth.user = alice
    auth.status = 'authenticated'
    authApi.me.mockRejectedValue(new ApiError({ message: 'revoked', status: 401 }))

    window.dispatchEvent(new Event('focus'))
    await vi.waitFor(() => expect(onChanged).toHaveBeenCalledWith('signed_out'))
  })
})
