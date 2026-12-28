import { apiClient } from './client'

export const upgradeRequestsApi = {
  /** List the signed-in user's upgrade requests plus configured payment instructions. */
  list: () => apiClient.get('/upgrade-requests').then((r) => r.data),

  /** Submit a new Free-to-Pro upgrade request with optional UTR and payment screenshot. */
  create: ({ transaction_reference = '', evidence = null } = {}) => {
    const form = new FormData()
    if (transaction_reference && transaction_reference.trim()) {
      form.append('transaction_reference', transaction_reference.trim())
    }
    if (evidence) {
      form.append('evidence', evidence)
    }
    return apiClient.post('/upgrade-requests', form).then((r) => r.data)
  },
}

