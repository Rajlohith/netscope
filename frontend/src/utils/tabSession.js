/**
 * Per-tab authentication credential storage using sessionStorage.
 *
 * sessionStorage is isolated to a single browser tab and survives refreshes of that tab,
 * while never leaking credentials to other tabs or persisting across browser restarts.
 * Only an opaque server-managed token, its bound CSRF token, user ID, and expiry are stored —
 * never passwords, emails, or sensitive account data.
 */

const STORAGE_KEY = 'netscope.tabSession'

function storage() {
  try {
    return typeof window !== 'undefined' && window.sessionStorage ? window.sessionStorage : null
  } catch {
    return null
  }
}

/** @returns {{token: string, csrfToken: string | null, userId: string | null, expiresAt: string | null} | null} */
export function readTabSession() {
  const s = storage()
  if (!s) return null
  try {
    const raw = s.getItem(STORAGE_KEY)
    if (!raw) return null
    const parsed = JSON.parse(raw)
    if (!parsed || typeof parsed !== 'object' || typeof parsed.token !== 'string' || !parsed.token) {
      return null
    }
    return {
      token: parsed.token,
      csrfToken: typeof parsed.csrfToken === 'string' && parsed.csrfToken ? parsed.csrfToken : null,
      userId: typeof parsed.userId === 'string' && parsed.userId ? parsed.userId : null,
      expiresAt: typeof parsed.expiresAt === 'string' && parsed.expiresAt ? parsed.expiresAt : null,
    }
  } catch {
    return null
  }
}

/**
 * Persist this tab's opaque session credential in sessionStorage.
 * @param {{token: string, csrfToken?: string | null, userId?: string | null, expiresAt?: string | null}} session
 */
export function writeTabSession({ token, csrfToken = null, userId = null, expiresAt = null }) {
  const s = storage()
  if (!s || !token) return
  try {
    s.setItem(STORAGE_KEY, JSON.stringify({ token, csrfToken, userId, expiresAt }))
  } catch {
    /* private mode or quota limit: credential still lives in memory for this page view */
  }
}

/** Remove only this tab's stored credential. */
export function clearTabSession() {
  const s = storage()
  if (!s) return
  try {
    s.removeItem(STORAGE_KEY)
  } catch {
    /* ignore */
  }
}
