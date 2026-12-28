<script setup>
import { computed, ref } from 'vue'
import { useRoute, useRouter } from 'vue-router'

import { authApi } from '@/api/auth'
import AlertBanner from '@/components/common/AlertBanner.vue'
import TextField from '@/components/common/TextField.vue'
import { useCooldown } from '@/composables/useCooldown'
import { useAuthStore } from '@/stores/auth'
import { safeNext } from '@/utils/safeNext'

const auth = useAuthStore()
const route = useRoute()
const router = useRouter()

const email = ref('')
const password = ref('')
const error = ref('')
const submitting = ref(false)

const needsVerification = ref(false)
const unverifiedEmail = ref('')
const resending = ref(false)
const resendMessage = ref('')
const cooldown = useCooldown(60)

const expired = computed(() => route.query.reason === 'expired')
const registerTarget = computed(() => ({
  name: 'register',
  query: safeNext(route.query.next) ? { next: route.query.next } : {},
}))

async function submit() {
  if (submitting.value) return
  submitting.value = true
  error.value = ''
  needsVerification.value = false
  resendMessage.value = ''
  try {
    await auth.login({ email: email.value, password: password.value })
    await router.replace(safeNext(route.query.next) || { name: 'dashboard' })
  } catch (e) {
    error.value = e.message
    password.value = ''
    if (e.status === 403 && e.reason === 'email_not_verified') {
      needsVerification.value = true
      unverifiedEmail.value = e.email || email.value.trim().toLowerCase()
    }
  } finally {
    submitting.value = false
  }
}

async function resendVerification() {
  if (resending.value || cooldown.remaining.value > 0 || !unverifiedEmail.value) return
  resending.value = true
  resendMessage.value = ''
  try {
    const res = await authApi.resendVerification(unverifiedEmail.value)
    resendMessage.value =
      res.message || 'If an unverified account exists for this email, a new link has been sent.'
    cooldown.start(60)
  } catch (e) {
    error.value = e.message
    if (e.retryAfter > 0) cooldown.start(e.retryAfter)
  } finally {
    resending.value = false
  }
}
</script>

<template>
  <div>
    <h1 class="mb-4 text-xl font-semibold text-slate-900">Sign in</h1>

    <AlertBanner v-if="expired && !error" kind="info" class="mb-4">
      Your session has expired. Please sign in again.
    </AlertBanner>
    <AlertBanner v-if="error" :kind="needsVerification ? 'warning' : 'error'" class="mb-4">
      {{ error }}
      <div v-if="needsVerification" class="mt-2">
        <button
          type="button"
          class="font-medium underline"
          data-testid="login-resend-btn"
          :disabled="resending || cooldown.remaining.value > 0"
          @click="resendVerification"
        >
          <template v-if="resending">Sending verification email…</template>
          <template v-else-if="cooldown.remaining.value > 0">
            Resend available in {{ cooldown.remaining.value }}s
          </template>
          <template v-else>Resend verification email</template>
        </button>
      </div>
    </AlertBanner>
    <AlertBanner v-if="resendMessage" kind="info" class="mb-4">{{ resendMessage }}</AlertBanner>

    <form class="space-y-4" novalidate @submit.prevent="submit">
      <TextField id="email" v-model="email" label="Email" type="email" autocomplete="email" />
      <TextField
        id="password"
        v-model="password"
        label="Password"
        type="password"
        autocomplete="current-password"
        password-toggle
      />
      <button type="submit" class="btn btn-primary w-full py-2" :disabled="submitting">
        {{ submitting ? 'Signing in…' : 'Sign in' }}
      </button>
    </form>

    <p class="mt-4 text-sm">
      No account? <RouterLink class="link" :to="registerTarget">Create one</RouterLink>
    </p>
  </div>
</template>
