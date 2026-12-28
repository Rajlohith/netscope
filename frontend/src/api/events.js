import { apiClient } from './client'

export const eventsApi = {
  /** Recent activity events strictly scoped to the signed-in user. */
  list: ({ limit = 50 } = {}) =>
    apiClient.get('/events', { params: { limit } }).then((r) => r.data),
}
