import { defineStore } from 'pinia'
import { computed, ref } from 'vue'

import { authApi } from '@/api/auth'
import {
  clearSessionToken,
  getSessionToken,
  resetCsrfToken,
  setExpectedUserId,
  setSessionToken,
} from '@/api/client'
import { clearTabSession, readTabSession, writeTabSession } from '@/utils/tabSession'

import { resetSessionData } from './session'

const SESSION_NOTICES = {
  switched:
    'Your session changed to a different account. This tab was cleared so your actions are not submitted under the wrong account.',
  signed_out: 'Your session ended. Please sign in again.',
}

/**
 * Who is signed in for THIS browser tab.
 *
 * Each tab holds its own opaque server-managed session token in sessionStorage (isolated per
 * tab, survives page refreshes of that tab, never shared with other tabs). Passwords, emails
 * and sensitive account data are never written to browser storage.
 */
export const useAuthStore = defineStore('auth', () => {
  const user = ref(null)
  const resources = ref(null)
  // 'unknown' until the first /auth/me answer (or if the server could not be reached).
  const status = ref('unknown')
  // Human-readable notice shown when a session is unexpectedly switched or revoked.
  const sessionNotice = ref('')
  let pending = null
  let sessionChangedCallback = null
  let visibilityHandler = null
  let focusHandler = null
  let syncing = false

  const isAuthenticated = computed(() => status.value === 'authenticated')

  function currentUserId() {
    return user.value?.id !== undefined && user.value?.id !== null ? String(user.value.id) : null
  }

  function hydrateTokenFromTabStorage() {
    if (getSessionToken()) return true
    const saved = readTabSession()
    if (!saved?.token) return false
    setSessionToken(saved.token, saved.csrfToken, saved.userId ?? undefined)
    return true
  }

  function applySessionUser(nextUser, nextResources) {
    const incomingId =
      nextUser?.id !== undefined && nextUser?.id !== null ? String(nextUser.id) : null
    const existingId = currentUserId()

    // Defense-in-depth: never silently swap accounts inside an authenticated tab.
    if (status.value === 'authenticated' && existingId && incomingId && existingId !== incomingId) {
      handleSessionChanged('switched')
      return false
    }

    user.value = nextUser
    if (nextResources !== undefined) resources.value = nextResources
    status.value = 'authenticated'
    setExpectedUserId(incomingId)
    return true
  }

  function activateAuthPayload(data) {
    const nextUser = data.user
    resetSessionData() // never show a previous user's data to the next one
    user.value = nextUser
    resources.value = null
    status.value = 'authenticated'
    sessionNotice.value = ''

    const nextId = nextUser?.id !== undefined && nextUser?.id !== null ? String(nextUser.id) : null
    setExpectedUserId(nextId)

    if (data?.session_token) {
      setSessionToken(data.session_token, data.csrf_token || null, nextId)
      writeTabSession({
        token: data.session_token,
        csrfToken: data.csrf_token || null,
        userId: nextId,
        expiresAt: data.expires_at || null,
      })
    }
  }

  async function loadUser() {
    hydrateTokenFromTabStorage()
    try {
      const data = await authApi.me()
      applySessionUser(data.user, data.resources ?? null)
    } catch (error) {
      if (error.isUnauthorized) {
        if (status.value === 'authenticated') handleSessionChanged('signed_out')
        else clear()
      } else if (status.value !== 'authenticated') {
        status.value = 'unknown'
      }
    }
  }

  /** Refresh authoritative plan limits and current usage from /auth/me. */
  async function refreshResources() {
    hydrateTokenFromTabStorage()
    try {
      const data = await authApi.me()
      if (data?.user) {
        const accepted = applySessionUser(data.user, data.resources)
        if (!accepted) return false
      } else if (data?.resources !== undefined) {
        resources.value = data.resources
      }
      return true
    } catch (error) {
      if (error?.isUnauthorized) {
        if (status.value === 'authenticated') handleSessionChanged('signed_out')
        else clear()
        return false
      }
      return false
    }
  }

  /** Re-check this tab's own session against /auth/me while authenticated. */
  async function verifySession() {
    if (status.value !== 'authenticated') return true
    return refreshResources()
  }

  /** Resolve the session once; concurrent callers share the same request. */
  function ensureLoaded() {
    if (status.value !== 'unknown') return Promise.resolve()
    if (!pending) {
      pending = loadUser().finally(() => {
        pending = null
      })
    }
    return pending
  }

  async function login(credentials) {
    // Switching accounts inside the same tab revokes this tab's previous token first.
    if (getSessionToken()) {
      try {
        await authApi.logout()
      } catch {
        /* ignore stale/revoked previous token */
      }
      clearSessionToken()
      clearTabSession()
    }
    const data = await authApi.login(credentials)
    activateAuthPayload(data)
  }

  async function register(credentials) {
    if (getSessionToken()) {
      try {
        await authApi.logout()
      } catch {
        /* ignore stale/revoked previous token */
      }
      clearSessionToken()
      clearTabSession()
    }
    const data = await authApi.register(credentials)
    activateAuthPayload(data)
    return data
  }

  async function signOut() {
    try {
      await authApi.logout()
    } finally {
      // Revokes/clears ONLY this tab's session; other tabs stay signed in.
      clear()
    }
  }

  /** Clear local state if this tab's session changed or was revoked unexpectedly. */
  function handleSessionChanged(reason = 'switched') {
    const wasAuthenticated = status.value === 'authenticated' || Boolean(user.value)
    clear()
    if (!wasAuthenticated) return
    sessionNotice.value = SESSION_NOTICES[reason] || SESSION_NOTICES.switched
    if (sessionChangedCallback) {
      sessionChangedCallback(reason)
    }
  }

  function clearSessionNotice() {
    sessionNotice.value = ''
  }

  /** Verify this tab's own session on tab focus/visibility (never kicks other tabs). */
  function startCrossTabSync(onSessionChanged) {
    sessionChangedCallback = onSessionChanged || null
    if (syncing) return
    syncing = true

    if (typeof document !== 'undefined' && typeof document.addEventListener === 'function') {
      visibilityHandler = () => {
        if (document.visibilityState === 'visible') void verifySession()
      }
      document.addEventListener('visibilitychange', visibilityHandler)
    }
    if (typeof window !== 'undefined' && typeof window.addEventListener === 'function') {
      focusHandler = () => {
        void verifySession()
      }
      window.addEventListener('focus', focusHandler)
    }
  }

  function stopCrossTabSync() {
    if (visibilityHandler && typeof document !== 'undefined') {
      document.removeEventListener('visibilitychange', visibilityHandler)
      visibilityHandler = null
    }
    if (focusHandler && typeof window !== 'undefined') {
      window.removeEventListener('focus', focusHandler)
      focusHandler = null
    }
    sessionChangedCallback = null
    syncing = false
  }

  /** Forget the user locally for THIS tab only (sign-out, expiry, or revocation). */
  function clear() {
    user.value = null
    resources.value = null
    status.value = 'anonymous'
    setExpectedUserId(null)
    clearSessionToken()
    clearTabSession()
    resetCsrfToken()
    resetSessionData()
  }

  return {
    user,
    resources,
    status,
    sessionNotice,
    isAuthenticated,
    loadUser,
    refreshResources,
    verifySession,
    ensureLoaded,
    login,
    register,
    signOut,
    handleSessionChanged,
    clearSessionNotice,
    startCrossTabSync,
    stopCrossTabSync,
    clear,
  }
})
