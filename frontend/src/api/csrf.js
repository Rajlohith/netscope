/**
 * Caches the CSRF token (and associated session user ID, when provided) for the current session.
 *
 * Concurrent callers share one in-flight request. `reset()` drops the cached entry (and ignores
 * any fetch still in flight) after the session changes, e.g. on login or logout.
 *
 * @param {() => Promise<string | {token: string, userId?: string | null}>} fetchToken
 */
export function createCsrfTokenStore(fetchToken) {
  let entry = null
  let pending = null
  let generation = 0

  function normalize(value) {
    if (typeof value === 'string' && value !== '') {
      return { token: value, userId: undefined }
    }
    if (value && typeof value === 'object' && typeof value.token === 'string' && value.token !== '') {
      return { token: value.token, userId: value.userId === undefined ? undefined : value.userId }
    }
    throw new Error('The server returned an empty CSRF token.')
  }

  async function getEntry() {
    if (entry) return entry
    if (!pending) {
      const startedIn = generation
      const request = fetchToken()
        .then((value) => {
          const normalized = normalize(value)
          if (startedIn === generation) entry = normalized
          return normalized
        })
        .finally(() => {
          if (pending === request) pending = null
        })
      pending = request
    }
    return pending
  }

  async function get() {
    return (await getEntry()).token
  }

  function setEntry(value) {
    entry = normalize(value)
    pending = null
    generation += 1
  }

  function reset() {
    entry = null
    pending = null
    generation += 1
  }

  return { get, getEntry, setEntry, reset }
}
