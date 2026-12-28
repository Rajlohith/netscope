<script setup>
import { onMounted, ref } from 'vue'
import { useRoute } from 'vue-router'

import { authApi } from '@/api/auth'
import AlertBanner from '@/components/common/AlertBanner.vue'
import TextField from '@/components/common/TextField.vue'
import { useCooldown } from '@/composables/useCooldown'

const route = useRoute()

// 'loading' | 'verified' | 'expired' | 'used' | 'invalid' | 'missing' | 'error'
const state = ref('loading')
const message = ref('')

const resendEmail = ref('')
const resending = ref(false)
const resendMessage = ref('')
const resendError = ref('')
const cooldown = useCooldown(60)

async function verifyToken(token) {
  if (!token) {
    state.value = 'missing'
    message.value = 'No verification token was provided in this link.'
    return
  }

  state.value = 'loading'
  try {
    const res = await authApi.verifyEmail(token)
    state.value = 'verified'
    message.value = res.message || 'Your email address has been verified. You can now sign in.'
  } catch (e) {
    if (e.reason === 'expired') {
      state.value = 'expired'
    } else if (e.reason === 'used') {
      state.value = 'used'
    } else if (e.reason === 'invalid') {
      state.value = 'invalid'
    } else {
      state.value = 'error'
    }
    message.value = e.message || 'Unable to verify this email address.'
  }
}

async function resend() {
  if (resending.value || cooldown.remaining.value > 0) return
  resendError.value = ''
  resendMessage.value = ''
  const trimmed = resendEmail.value.trim()
  if (!trimmed) {
    resendError.value = 'Enter your email address to resend the verification link.'
    return
  }
  resending.value = true
  try {
    const res = await authApi.resendVerification(trimmed)
    resendMessage.value =
      res.message || 'If an unverified account exists for this email, a new link has been sent.'
    cooldown.start(60)
  } catch (e) {
    resendError.value = e.errors?.email || e.message
    if (e.retryAfter > 0) cooldown.start(e.retryAfter)
  } finally {
    resending.value = false
  }
}

onMounted(() => {
  const token = typeof route.query.token === 'string' ? route.query.token : ''
  verifyToken(token)
})
</script>

<template>
  <div>
    <h1 class="mb-4 text-xl font-semibold text-slate-900">Email verification</h1>

    <div v-if="state === 'loading'" class="py-4 text-sm text-slate-600" data-testid="verify-loading">
      Verifying your email address…
    </div>

    <div v-else-if="state === 'verified'" data-testid="verify-success">
      <AlertBanner kind="success" class="mb-4">{{ message }}</AlertBanner>
      <RouterLink to="/login" class="btn btn-primary block w-full py-2 text-center">
        Continue to sign in
      </RouterLink>
    </div>

    <div v-else data-testid="verify-failure">
      <AlertBanner :kind="state === 'used' ? 'info' : 'error'" class="mb-4">
        {{ message }}
      </AlertBanner>

      <div v-if="state !== 'used'" class="mt-4 border-t border-slate-200 pt-4">
        <p class="mb-3 text-sm text-slate-600">
          Need a fresh verification link? Enter your email address below.
        </p>

        <AlertBanner v-if="resendMessage" kind="info" class="mb-3">{{ resendMessage }}</AlertBanner>
        <AlertBanner v-if="resendError" kind="error" class="mb-3">{{ resendError }}</AlertBanner>

        <form class="space-y-3" novalidate @submit.prevent="resend">
          <TextField
            id="resend-email"
            v-model="resendEmail"
            label="Email"
            type="email"
            autocomplete="email"
          />
          <button
            type="submit"
            class="btn w-full py-2"
            data-testid="verify-resend-btn"
            :disabled="resending || cooldown.remaining.value > 0"
          >
            <template v-if="resending">Sending…</template>
            <template v-else-if="cooldown.remaining.value > 0">
              Resend available in {{ cooldown.remaining.value }}s
            </template>
            <template v-else>Resend verification email</template>
          </button>
        </form>
      </div>

      <p class="mt-4 text-sm">
        <RouterLink class="link" to="/login">Back to sign in</RouterLink>
      </p>
    </div>
  </div>
</template>
