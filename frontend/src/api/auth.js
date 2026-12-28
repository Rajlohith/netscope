import { apiClient } from './client'

// 401 is an expected answer for these calls, not a sign that a session expired.
const expect401 = { skipAuthRedirect: true }

export const authApi = {
  /** The signed-in user, or an ApiError with status 401. */
  me: () => apiClient.get('/auth/me', expect401).then((r) => r.data),
  login: ({ email, password }) =>
    apiClient.post('/auth/login', { email, password }, expect401).then((r) => r.data),
  register: ({ email, password, password_confirm, accept_email_typo = false }) => {
    const payload = { email, password, accept_email_typo }
    if (password_confirm !== undefined) payload.password_confirm = password_confirm
    return apiClient.post('/auth/register', payload, expect401).then((r) => r.data)
  },
  validateEmail: (email) =>
    apiClient.post('/auth/validate-email', { email }, expect401).then((r) => r.data),
  verifyEmail: (token) =>
    apiClient.post('/auth/verify-email', { token }, expect401).then((r) => r.data),
  resendVerification: (email) =>
    apiClient.post('/auth/resend-verification', { email }, expect401).then((r) => r.data),
  logout: () => apiClient.post('/auth/logout', null, expect401).then((r) => r.data),
}
