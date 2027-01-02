/**
 * The one Axios instance the app uses to talk to the Flask API.
 *
 * - Same-origin base URL (see config.js).
 * - Each browser tab attaches its own opaque Bearer token (`Authorization: Bearer <token>`)
 *   loaded from sessionStorage, so multiple accounts remain independently signed in across tabs.
 * - State-changing requests carry a CSRF token in `X-CSRFToken`: session-bound for Bearer
 *   requests, cookie-bound for anonymous login/registration.
 * - Every failure is rethrown as an ApiError; 401s also notify the registered handler.
 */
import axios from 'axios'

import {
  API_BASE_URL,
  AUTH_HEADER,
  AUTH_MODE_HEADER,
  CSRF_HEADER,
  EXPECTED_USER_HEADER,
  REQUEST_TIMEOUT_MS,
  STATE_CHANGING_METHODS,
} from './config'
import { createCsrfTokenStore } from './csrf'
import { ApiError, toApiError } from './errors'

const baseConfig = {
  baseURL: API_BASE_URL,
  timeout: REQUEST_TIMEOUT_MS,
  withCredentials: true,
  headers: { Accept: 'application/json' },
}

// Interceptor-free instance, used only to fetch CSRF tokens (avoids recursion).
const tokenClient = axios.create(baseConfig)

let unauthorizedHandler = null
let sessionChangedHandler = null
let expectedUserId = null
let sessionToken = null

const parseCsrfResponse = (data) => ({
  token: data?.csrf_token,
  userId: Object.prototype.hasOwnProperty.call(data || {}, 'user_id') ? data.user_id : undefined,
})

const csrf = createCsrfTokenStore(async () => {
  const headers = sessionToken ? { [AUTH_HEADER]: `Bearer ${sessionToken}` } : {}
  const { data } = await tokenClient.get('/auth/csrf', { headers })
  return parseCsrfResponse(data)
})

async function fetchAnonymousCsrfToken() {
  const { data } = await tokenClient.get('/auth/csrf')
  const parsed = parseCsrfResponse(data)
  if (typeof parsed.token !== 'string' || !parsed.token) {
    throw new Error('The server returned an empty CSRF token.')
  }
  return parsed.token
}

/** Forget the cached token; the next state-changing request fetches a fresh one. */
export const resetCsrfToken = csrf.reset

export const apiClient = axios.create(baseConfig)

const isStateChanging = (config) =>
  STATE_CHANGING_METHODS.includes((config?.method || 'get').toLowerCase())

// Login, registration and logout replace/end a session, which invalidates cached CSRF tokens.
const SESSION_CHANGING_URL = /\/auth\/(login|register|logout)$/
// Login/register mint a brand-new per-tab token; they must not carry an old tab Bearer token.
const NEW_SESSION_URL = /\/auth\/(login|register)$/
// Identity guard does not apply to endpoints that establish, inspect, or end the session.
const IDENTITY_EXEMPT_URL = /\/auth\/(login|register|logout|validate-email|me|csrf)$/

/** Register a function called whenever the API answers 401 (e.g. to clear the signed-in user). */
export function setUnauthorizedHandler(handler) {
  unauthorizedHandler = handler
}

/** Register a function called when a request detects an unexpected account mismatch. */
export function setSessionChangedHandler(handler) {
  sessionChangedHandler = handler
}

/** Set the account ID this tab expects to act as (null when signed out). */
export function setExpectedUserId(userId) {
  expectedUserId = userId ? String(userId) : null
}

/** Activate this tab's opaque server-managed session token (and optional bound CSRF token). */
export function setSessionToken(token, csrfToken = null, userId = undefined) {
  const next = token ? String(token) : null
  if (next !== sessionToken) {
    sessionToken = next
    csrf.reset()
  }
  if (csrfToken) {
    csrf.setEntry({
      token: csrfToken,
      userId: userId !== undefined ? (userId ? String(userId) : null) : undefined,
    })
  }
}

/** Clear this tab's in-memory session token and CSRF cache. */
export function clearSessionToken() {
  sessionToken = null
  csrf.reset()
}

export function getSessionToken() {
  return sessionToken
}

apiClient.interceptors.request.use(async (config) => {
  const url = config?.url || ''
  const isNewSession = NEW_SESSION_URL.test(url)

  if (isNewSession) {
    config.headers.set(AUTH_MODE_HEADER, 'token')
    config.headers.delete(AUTH_HEADER)
    config._isNewSession = true
  } else {
    const authToken = config._authToken !== undefined ? config._authToken : sessionToken
    if (authToken) {
      config._authToken = authToken
      config.headers.set(AUTH_HEADER, `Bearer ${authToken}`)
    }
  }

  const expected = config._expectedUserId ?? expectedUserId
  if (expected && !IDENTITY_EXEMPT_URL.test(url)) {
    config._expectedUserId = expected
    config.headers.set(EXPECTED_USER_HEADER, expected)
  }

  if (isStateChanging(config)) {
    if (isNewSession) {
      config.headers.set(CSRF_HEADER, await fetchAnonymousCsrfToken())
    } else if (config._authToken && config._authToken !== sessionToken) {
      const { data } = await tokenClient.get('/auth/csrf', {
        headers: { [AUTH_HEADER]: `Bearer ${config._authToken}` },
      })
      config.headers.set(CSRF_HEADER, parseCsrfResponse(data).token)
    } else {
      config.headers.set(CSRF_HEADER, await csrf.get())
    }
  }
  return config
})

apiClient.interceptors.response.use(
  (response) => {
    if (isStateChanging(response.config) && SESSION_CHANGING_URL.test(response.config.url || '')) {
      csrf.reset()
    }
    return response
  },
  async (error) => {
    const apiError = toApiError(error)
    const config = error?.config

    if (apiError.isSessionUserChanged) {
      csrf.reset()
      if (sessionChangedHandler) sessionChangedHandler('switched', apiError)
      return Promise.reject(apiError)
    }

    if (apiError.isCsrfFailure && config && !config._csrfRetried && isStateChanging(config)) {
      config._csrfRetried = true
      csrf.reset()
      const initiatorUserId = config._expectedUserId ?? null

      // Login/register always retry against an anonymous cookie CSRF token.
      if (config._isNewSession) {
        return apiClient.request(config)
      }

      let entry
      try {
        if (config._authToken) {
          const { data } = await tokenClient.get('/auth/csrf', {
            headers: { [AUTH_HEADER]: `Bearer ${config._authToken}` },
          })
          entry = parseCsrfResponse(data)
        } else {
          entry = await csrf.getEntry()
        }
      } catch (refreshError) {
        const err = toApiError(refreshError)
        if (err.isUnauthorized && unauthorizedHandler && !config.skipAuthRedirect) {
          unauthorizedHandler(err)
        }
        return Promise.reject(err)
      }

      if (initiatorUserId && entry.userId !== undefined && entry.userId !== initiatorUserId) {
        csrf.reset()
        if (entry.userId === null) {
          const endedError = new ApiError({
            message: 'Your session ended in another tab. Please sign in again.',
            status: 401,
            reason: 'session_ended',
          })
          if (unauthorizedHandler && !config.skipAuthRedirect) {
            unauthorizedHandler(endedError)
          }
          return Promise.reject(endedError)
        }

        const changedError = new ApiError({
          message:
            'Your session changed to a different account in another tab. This action was not submitted.',
          status: 409,
          reason: 'session_user_changed',
        })
        if (sessionChangedHandler) sessionChangedHandler('switched', changedError)
        return Promise.reject(changedError)
      }

      if (entry.token) config.headers.set(CSRF_HEADER, entry.token)
      return apiClient.request(config)
    }

    // Login, registration and the initial `/auth/me` probe expect 401s; they opt out with
    // `skipAuthRedirect` so a wrong password is not mistaken for an expired session.
    if (apiError.isUnauthorized && unauthorizedHandler && !config?.skipAuthRedirect) {
      unauthorizedHandler(apiError)
    }
    return Promise.reject(apiError)
  },
)
