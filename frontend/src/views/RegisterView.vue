<script setup>
import { computed, onBeforeUnmount, reactive, ref, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'

import { authApi } from '@/api/auth'
import AlertBanner from '@/components/common/AlertBanner.vue'
import TextField from '@/components/common/TextField.vue'
import { useCooldown } from '@/composables/useCooldown'
import { useAuthStore } from '@/stores/auth'
import { assessPasswordStrength, validatePasswordClient } from '@/utils/password'
import { safeNext } from '@/utils/safeNext'

const auth = useAuthStore()
const route = useRoute()
const router = useRouter()

const email = ref('')
const password = ref('')
const passwordConfirm = ref('')
const fieldErrors = reactive({ email: '', password: '', password_confirm: '' })
const formError = ref('')
const submitting = ref(false)

// Typo suggestion state from backend validation (never silently auto-corrected).
const typoSuggestion = ref(null)
const acceptedOriginalTypo = ref(false)
const validatingEmail = ref(false)

// Confirmation view state after registration succeeds.
const confirmation = ref(null)
const resending = ref(false)
const resendMessage = ref('')
const resendError = ref('')
const cooldown = useCooldown(60)

let validateTimer = null
let validateSeq = 0

const loginTarget = computed(() => ({
  name: 'login',
  query: safeNext(route.query.next) ? { next: route.query.next } : {},
}))

const strength = computed(() => assessPasswordStrength(password.value, email.value))

const strengthBarColor = computed(() => {
  switch (strength.value.level) {
    case 'strong':
      return 'bg-green-600'
    case 'good':
      return 'bg-blue-600'
    case 'fair':
      return 'bg-amber-500'
    default:
      return 'bg-red-500'
  }
})

const strengthTextColor = computed(() => {
  switch (strength.value.level) {
    case 'strong':
      return 'text-green-700'
    case 'good':
      return 'text-blue-700'
    case 'fair':
      return 'text-amber-700'
    default:
      return 'text-red-700'
  }
})

const confirmMismatchError = computed(() => {
  if (!passwordConfirm.value) return ''
  return passwordConfirm.value === password.value ? '' : 'Passwords do not match.'
})

function clearValidateTimer() {
  if (validateTimer !== null) {
    clearTimeout(validateTimer)
    validateTimer = null
  }
}

onBeforeUnmount(clearValidateTimer)

// Reset typo acceptance and schedule a lightweight backend check (no DNS lookup).
watch(email, (value) => {
  acceptedOriginalTypo.value = false
  typoSuggestion.value = null
  fieldErrors.email = ''
  clearValidateTimer()

  const trimmed = value.trim()
  if (!trimmed || !trimmed.includes('@')) {
    validatingEmail.value = false
    return
  }

  const seq = ++validateSeq
  validateTimer = setTimeout(async () => {
    validatingEmail.value = true
    try {
      const res = await authApi.validateEmail(trimmed)
      if (seq !== validateSeq) return
      if (!res.valid_syntax || res.is_disposable) {
        fieldErrors.email = res.error || 'Enter a valid email address.'
      } else if (res.suggestion) {
        typoSuggestion.value = res.suggestion
      }
    } catch {
      // Ignore transient live-check failures; form submit runs full authoritative validation.
    } finally {
      if (seq === validateSeq) validatingEmail.value = false
    }
  }, 350)
})

watch(password, () => {
  fieldErrors.password = ''
})

watch(passwordConfirm, () => {
  fieldErrors.password_confirm = ''
})

function acceptSuggestion() {
  if (!typoSuggestion.value) return
  const suggested = typoSuggestion.value.suggested_email
  typoSuggestion.value = null
  acceptedOriginalTypo.value = false
  fieldErrors.email = ''
  email.value = suggested
}

function dismissSuggestion() {
  typoSuggestion.value = null
  acceptedOriginalTypo.value = true
}

function quickSyntaxError(value) {
  const trimmed = value.trim()
  if (!trimmed) return 'Enter an email address.'
  if (/\s/.test(trimmed) || trimmed.indexOf('@') <= 0 || trimmed.indexOf('@') !== trimmed.lastIndexOf('@')) {
    return 'Enter a valid email address.'
  }
  const domain = trimmed.split('@')[1]
  if (!domain || !domain.includes('.')) {
    return 'Email domain must include a top-level domain (e.g. .com).'
  }
  return ''
}

async function submit() {
  if (submitting.value) return
  clearValidateTimer()
  fieldErrors.email = fieldErrors.password = fieldErrors.password_confirm = formError.value = ''

  const localEmailError = quickSyntaxError(email.value)
  const localPw = validatePasswordClient(password.value, email.value, passwordConfirm.value)
  if (localEmailError || localPw.password || localPw.confirm) {
    fieldErrors.email = localEmailError
    fieldErrors.password = localPw.password
    fieldErrors.password_confirm = localPw.confirm
    return
  }

  submitting.value = true
  try {
    const res = await auth.register({
      email: email.value,
      password: password.value,
      password_confirm: passwordConfirm.value,
      accept_email_typo: acceptedOriginalTypo.value,
    })
    if (res?.verification_required) {
      confirmation.value = {
        email: res.email || email.value.trim().toLowerCase(),
        message:
          res.message ||
          'If this email address is eligible for registration, we have sent a verification link to your inbox.',
      }
      cooldown.start(60)
    } else {
      await router.replace(safeNext(route.query.next) || { name: 'dashboard' })
    }
  } catch (e) {
    if (e.reason === 'typo_suggestion' && e.suggestion) {
      typoSuggestion.value = e.suggestion
    } else if (e.errors) {
      fieldErrors.email = e.errors.email || ''
      fieldErrors.password = e.errors.password || ''
      fieldErrors.password_confirm = e.errors.password_confirm || ''
    } else if (e.status === 409) {
      fieldErrors.email = e.message
    } else {
      formError.value = e.message
    }
  } finally {
    submitting.value = false
  }
}

async function resend() {
  if (resending.value || cooldown.remaining.value > 0 || !confirmation.value) return
  resending.value = true
  resendMessage.value = ''
  resendError.value = ''
  try {
    const res = await authApi.resendVerification(confirmation.value.email)
    resendMessage.value = res.message || 'Verification email sent. Please check your inbox.'
    cooldown.start(60)
  } catch (e) {
    resendError.value = e.message
    if (e.retryAfter > 0) cooldown.start(e.retryAfter)
  } finally {
    resending.value = false
  }
}
</script>

<template>
  <div v-if="confirmation" data-testid="verification-confirmation">
    <h1 class="mb-3 text-xl font-semibold text-slate-900">Check your email</h1>

    <AlertBanner kind="success" class="mb-4">
      {{ confirmation.message }}
    </AlertBanner>

    <p class="mb-4 text-sm text-slate-600">
      We sent a verification link to
      <span class="font-medium text-slate-900">{{ confirmation.email }}</span>.
      Open the link in that email to activate your account before signing in.
    </p>

    <AlertBanner v-if="resendMessage" kind="info" class="mb-3">{{ resendMessage }}</AlertBanner>
    <AlertBanner v-if="resendError" kind="error" class="mb-3">{{ resendError }}</AlertBanner>

    <button
      type="button"
      class="btn w-full py-2"
      data-testid="resend-verification-btn"
      :disabled="resending || cooldown.remaining.value > 0"
      @click="resend"
    >
      <template v-if="resending">Sending verification email…</template>
      <template v-else-if="cooldown.remaining.value > 0">
        Resend available in {{ cooldown.remaining.value }}s
      </template>
      <template v-else>Resend verification email</template>
    </button>

    <p class="mt-4 text-sm">
      Already verified? <RouterLink class="link" :to="loginTarget">Sign in</RouterLink>
    </p>
  </div>

  <div v-else>
    <h1 class="mb-4 text-xl font-semibold text-slate-900">Create an account</h1>

    <AlertBanner v-if="formError" kind="error" class="mb-4">{{ formError }}</AlertBanner>

    <form class="space-y-4" novalidate @submit.prevent="submit">
      <div>
        <TextField
          id="email"
          v-model="email"
          label="Email"
          type="email"
          autocomplete="email"
          :error="fieldErrors.email"
        />

        <div
          v-if="typoSuggestion && !fieldErrors.email"
          data-testid="email-typo-suggestion"
          role="status"
          class="mt-2 rounded-md border border-amber-300 bg-amber-50 px-3 py-2 text-sm text-amber-900"
        >
          <p>
            Did you mean
            <span class="font-semibold">{{ typoSuggestion.suggested_email }}</span>?
          </p>
          <div class="mt-2 flex gap-2">
            <button
              type="button"
              data-testid="accept-typo-btn"
              class="rounded bg-amber-600 px-2.5 py-1 text-xs font-medium text-white hover:bg-amber-700"
              @click="acceptSuggestion"
            >
              Use {{ typoSuggestion.suggested_domain }}
            </button>
            <button
              type="button"
              data-testid="dismiss-typo-btn"
              class="rounded border border-amber-400 bg-white px-2.5 py-1 text-xs font-medium text-amber-900 hover:bg-amber-100"
              @click="dismissSuggestion"
            >
              Keep mine
            </button>
          </div>
        </div>

        <p v-if="validatingEmail" class="mt-1 text-xs text-slate-400">Checking email…</p>
      </div>

      <div>
        <TextField
          id="password"
          v-model="password"
          label="Password"
          type="password"
          autocomplete="new-password"
          password-toggle
          :error="fieldErrors.password"
        />

        <div
          v-if="password"
          class="mt-2 space-y-2 rounded-md border border-slate-200 bg-slate-50 p-3"
          data-testid="password-strength"
          role="status"
          aria-live="polite"
        >
          <div class="flex items-center justify-between text-xs">
            <span class="font-medium text-slate-700">Password strength</span>
            <span
              class="font-semibold"
              :class="strengthTextColor"
              data-testid="password-strength-label"
            >
              {{ strength.label }}
            </span>
          </div>
          <div class="flex gap-1" aria-hidden="true">
            <div
              v-for="n in 4"
              :key="n"
              class="h-1.5 flex-1 rounded-full transition-colors"
              :class="n <= Math.max(1, strength.score) ? strengthBarColor : 'bg-slate-200'"
            />
          </div>
          <ul class="space-y-1 text-xs" data-testid="password-requirements">
            <li
              v-for="req in strength.requirements"
              :key="req.id"
              :data-req="req.id"
              :data-met="req.met ? 'true' : 'false'"
              :class="req.met ? 'text-green-700' : 'text-slate-600'"
            >
              <span aria-hidden="true" class="mr-1.5 font-semibold">{{ req.met ? '✓' : '○' }}</span>
              <span>{{ req.label }}</span>
            </li>
          </ul>
          <p
            v-if="strength.suggestions.length"
            class="text-xs text-slate-500"
            data-testid="password-suggestions"
          >
            {{ strength.suggestions[0] }}
          </p>
        </div>
      </div>

      <TextField
        id="password-confirm"
        v-model="passwordConfirm"
        label="Confirm password"
        type="password"
        autocomplete="new-password"
        password-toggle
        :error="fieldErrors.password_confirm || confirmMismatchError"
      />

      <button type="submit" class="btn btn-primary w-full py-2" :disabled="submitting">
        {{ submitting ? 'Creating account…' : 'Create account' }}
      </button>
    </form>

    <p class="mt-4 text-sm">
      Already registered? <RouterLink class="link" :to="loginTarget">Sign in</RouterLink>
    </p>
  </div>
</template>
