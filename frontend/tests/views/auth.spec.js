import { beforeEach, describe, expect, it, vi } from 'vitest'

import { ApiError } from '@/api/errors'
import LoginView from '@/views/LoginView.vue'
import RegisterView from '@/views/RegisterView.vue'
import { useAuthStore } from '@/stores/auth'

import { mountAt, settle, text } from '../helpers'

vi.mock('@/api/auth', () => ({
  authApi: {
    me: vi.fn(),
    login: vi.fn(),
    register: vi.fn(),
    validateEmail: vi.fn(),
    logout: vi.fn(),
  },
}))
vi.mock('@/api/client', () => ({
  resetCsrfToken: vi.fn(),
  setExpectedUserId: vi.fn(),
  setSessionToken: vi.fn(),
  clearSessionToken: vi.fn(),
  getSessionToken: vi.fn(() => null),
}))
const { authApi } = await import('@/api/auth')

const STRONG_PW = 'Tr0ub4dor&Horse!'
const user = { id: '1', email: 'alice@example.com' }
beforeEach(() => {
  vi.clearAllMocks()
  authApi.validateEmail.mockResolvedValue({
    valid_syntax: true,
    is_disposable: false,
    suggestion: null,
    error: null,
  })
})

async function fillLogin(wrapper, email, password) {
  await wrapper.find('#email').setValue(email)
  await wrapper.find('#password').setValue(password)
  await wrapper.find('form').trigger('submit')
  await settle()
}

async function fillRegister(wrapper, email, password, confirm = password) {
  await wrapper.find('#email').setValue(email)
  await wrapper.find('#password').setValue(password)
  await wrapper.find('#password-confirm').setValue(confirm)
  await wrapper.find('form').trigger('submit')
  await settle()
}

describe('LoginView', () => {
  it('signs in and goes to the dashboard', async () => {
    authApi.login.mockResolvedValue({ user })
    const { wrapper, router } = await mountAt(LoginView, '/login')
    await fillLogin(wrapper, 'alice@example.com', STRONG_PW)
    expect(authApi.login).toHaveBeenCalledWith({ email: 'alice@example.com', password: STRONG_PW })
    expect(useAuthStore().isAuthenticated).toBe(true)
    await vi.waitFor(() => expect(router.currentRoute.value.name).toBe('dashboard'))
  })

  it('returns to the page the user was trying to reach', async () => {
    authApi.login.mockResolvedValue({ user })
    const { wrapper, router } = await mountAt(LoginView, '/login?next=/captures%3Fstatus%3Dfailed')
    await fillLogin(wrapper, 'a@example.com', 'pw')
    await vi.waitFor(() => expect(router.currentRoute.value.fullPath).toBe('/captures?status=failed'))
  })

  it('ignores an off-site next parameter', async () => {
    authApi.login.mockResolvedValue({ user })
    const { wrapper, router } = await mountAt(LoginView, '/login?next=//evil.example')
    await fillLogin(wrapper, 'a@example.com', 'pw')
    await vi.waitFor(() => expect(router.currentRoute.value.name).toBe('dashboard'))
  })

  it('shows the server message for bad credentials and clears the password', async () => {
    authApi.login.mockRejectedValue(new ApiError({ message: 'Invalid email or password.', status: 401 }))
    const { wrapper, router } = await mountAt(LoginView, '/login')
    await fillLogin(wrapper, 'alice@example.com', 'wrong')
    expect(wrapper.get('[data-alert="error"]').text()).toBe('Invalid email or password.')
    expect(wrapper.get('#password').element.value).toBe('')
    expect(wrapper.get('#email').element.value).toBe('alice@example.com')
    expect(router.currentRoute.value.name).toBe('login')
  })

  it('explains an unreachable server', async () => {
    authApi.login.mockRejectedValue(new ApiError({ message: 'Unable to reach the NetScope server.', kind: 'network' }))
    const { wrapper } = await mountAt(LoginView, '/login')
    await fillLogin(wrapper, 'a@example.com', 'pw')
    expect(text(wrapper)).toContain('Unable to reach the NetScope server.')
  })

  it('says when the session has expired, but not alongside a login error', async () => {
    authApi.login.mockRejectedValue(new ApiError({ message: 'Invalid email or password.', status: 401 }))
    const { wrapper } = await mountAt(LoginView, '/login?reason=expired')
    expect(wrapper.get('[data-alert="info"]').text()).toContain('session has expired')
    await fillLogin(wrapper, 'a@example.com', 'x')
    expect(wrapper.find('[data-alert="info"]').exists()).toBe(false)
  })

  it('explains when another tab switched accounts or signed out', async () => {
    const switched = await mountAt(LoginView, '/login?reason=session_changed')
    expect(switched.wrapper.get('[data-testid="session-changed-banner"]').text()).toContain('different account')

    const signedOut = await mountAt(LoginView, '/login?reason=signed_out')
    expect(signedOut.wrapper.get('[data-testid="signed-out-banner"]').text()).toContain('signed out in another tab')
  })

  it('disables the button while signing in, so it cannot be double-submitted', async () => {
    let finish
    authApi.login.mockReturnValue(new Promise((resolve) => (finish = resolve)))
    const { wrapper } = await mountAt(LoginView, '/login')
    await wrapper.find('#email').setValue('a@example.com')
    await wrapper.find('#password').setValue('pw')
    await wrapper.find('form').trigger('submit')
    await wrapper.find('form').trigger('submit')
    expect(authApi.login).toHaveBeenCalledTimes(1)
    expect(wrapper.get('button[type="submit"]').attributes('disabled')).toBeDefined()
    finish({ user })
    await settle()
  })

  it('labels its fields, uses password-manager autocomplete, and toggles visibility', async () => {
    const { wrapper } = await mountAt(LoginView, '/login')
    expect(wrapper.get('label[for="email"]').text()).toBe('Email')
    expect(wrapper.get('#email').attributes('autocomplete')).toBe('email')
    expect(wrapper.get('#password').attributes('autocomplete')).toBe('current-password')
    expect(wrapper.get('#password').attributes('type')).toBe('password')

    await wrapper.get('[data-testid="password-toggle"]').trigger('click')
    expect(wrapper.get('#password').attributes('type')).toBe('text')
    expect(wrapper.get('[data-testid="password-toggle"]').attributes('aria-pressed')).toBe('true')
  })
})

describe('RegisterView', () => {
  it('creates the account, logs in immediately, and goes to the dashboard', async () => {
    authApi.register.mockResolvedValue({ user })
    const { wrapper, router } = await mountAt(RegisterView, '/register')
    await fillRegister(wrapper, 'alice@example.com', STRONG_PW)
    expect(authApi.register).toHaveBeenCalledWith({
      email: 'alice@example.com',
      password: STRONG_PW,
      password_confirm: STRONG_PW,
      accept_email_typo: false,
    })
    expect(useAuthStore().isAuthenticated).toBe(true)
    await vi.waitFor(() => expect(router.currentRoute.value.name).toBe('dashboard'))
  })

  it('updates password strength indicator and requirements live', async () => {
    const { wrapper } = await mountAt(RegisterView, '/register')
    await wrapper.find('#email').setValue('alice@example.com')

    await wrapper.find('#password').setValue('weak')
    expect(wrapper.get('[data-testid="password-strength-label"]').text()).toBe('Weak')
    expect(wrapper.get('[data-req="uppercase"]').attributes('data-met')).toBe('false')

    await wrapper.find('#password').setValue('Zx9!mQ2#')
    expect(wrapper.get('[data-testid="password-strength-label"]').text()).toBe('Fair')
    expect(wrapper.get('[data-req="length"]').attributes('data-met')).toBe('true')
    expect(wrapper.get('[data-req="special"]').attributes('data-met')).toBe('true')

    await wrapper.find('#password').setValue('M7!pQ9#rL2@k')
    expect(wrapper.get('[data-testid="password-strength-label"]').text()).toBe('Good')

    await wrapper.find('#password').setValue('T9$mK2!vP7#xL4@qR8')
    expect(wrapper.get('[data-testid="password-strength-label"]').text()).toBe('Strong')
  })

  it('toggles password and confirmation visibility', async () => {
    const { wrapper } = await mountAt(RegisterView, '/register')
    expect(wrapper.get('#password').attributes('type')).toBe('password')
    await wrapper.get('[data-testid="password-toggle"]').trigger('click')
    expect(wrapper.get('#password').attributes('type')).toBe('text')

    expect(wrapper.get('#password-confirm').attributes('type')).toBe('password')
    await wrapper.get('[data-testid="password-confirm-toggle"]').trigger('click')
    expect(wrapper.get('#password-confirm').attributes('type')).toBe('text')
  })

  it('blocks submit on password confirmation mismatch', async () => {
    const { wrapper } = await mountAt(RegisterView, '/register')
    await fillRegister(wrapper, 'alice@example.com', STRONG_PW, 'Different!Pass99')
    expect(authApi.register).not.toHaveBeenCalled()
    expect(wrapper.get('#password-confirm-error').text()).toBe('Passwords do not match.')
  })

  it('shows domain typo suggestion and lets the user accept it', async () => {
    authApi.register.mockRejectedValueOnce(
      new ApiError({
        message: 'Did you mean alice@gmail.com?',
        status: 422,
        reason: 'typo_suggestion',
        suggestion: {
          original_email: 'alice@gmial.com',
          suggested_email: 'alice@gmail.com',
          original_domain: 'gmial.com',
          suggested_domain: 'gmail.com',
        },
      }),
    )
    authApi.register.mockResolvedValueOnce({ user: { id: '1', email: 'alice@gmail.com' } })
    const { wrapper, router } = await mountAt(RegisterView, '/register')
    await fillRegister(wrapper, 'alice@gmial.com', STRONG_PW)
    expect(wrapper.get('[data-testid="email-typo-suggestion"]').text()).toContain('alice@gmail.com')

    await wrapper.get('[data-testid="accept-typo-btn"]').trigger('click')
    expect(wrapper.get('#email').element.value).toBe('alice@gmail.com')

    await wrapper.find('form').trigger('submit')
    await settle()
    expect(authApi.register).toHaveBeenLastCalledWith({
      email: 'alice@gmail.com',
      password: STRONG_PW,
      password_confirm: STRONG_PW,
      accept_email_typo: false,
    })
    await vi.waitFor(() => expect(router.currentRoute.value.name).toBe('dashboard'))
  })

  it('lets the user dismiss a typo suggestion and keep their email', async () => {
    authApi.register.mockRejectedValueOnce(
      new ApiError({
        message: 'Did you mean alice@gmail.com?',
        status: 422,
        reason: 'typo_suggestion',
        suggestion: {
          original_email: 'alice@gmial.com',
          suggested_email: 'alice@gmail.com',
          original_domain: 'gmial.com',
          suggested_domain: 'gmail.com',
        },
      }),
    )
    authApi.register.mockResolvedValueOnce({ user: { id: '1', email: 'alice@gmial.com' } })
    const { wrapper } = await mountAt(RegisterView, '/register')
    await fillRegister(wrapper, 'alice@gmial.com', STRONG_PW)
    await wrapper.get('[data-testid="dismiss-typo-btn"]').trigger('click')
    await wrapper.find('form').trigger('submit')
    await settle()
    expect(authApi.register).toHaveBeenLastCalledWith({
      email: 'alice@gmial.com',
      password: STRONG_PW,
      password_confirm: STRONG_PW,
      accept_email_typo: true,
    })
  })

  it('shows immediate syntax error for malformed email without calling API', async () => {
    const { wrapper } = await mountAt(RegisterView, '/register')
    await fillRegister(wrapper, 'nope', STRONG_PW)
    expect(authApi.register).not.toHaveBeenCalled()
    expect(wrapper.get('#email-error').text()).toContain('valid email')
  })

  it('reports a duplicate email on the email field', async () => {
    authApi.register.mockRejectedValue(
      new ApiError({ message: 'An account with this email already exists.', status: 409 }),
    )
    const { wrapper } = await mountAt(RegisterView, '/register')
    await fillRegister(wrapper, 'alice@example.com', STRONG_PW)
    expect(wrapper.get('#email-error').text()).toBe('An account with this email already exists.')
  })

  it('shows server validation errors next to the fields they belong to', async () => {
    authApi.register.mockRejectedValue(
      new ApiError({
        message: 'Validation failed.',
        status: 400,
        errors: {
          email: 'Disposable or temporary email addresses are not allowed.',
          password: 'Password is too weak.',
        },
      }),
    )
    const { wrapper } = await mountAt(RegisterView, '/register')
    await fillRegister(wrapper, 'bot@mailinator.com', STRONG_PW)
    expect(wrapper.get('#email-error').text()).toContain('Disposable')
    expect(wrapper.get('#password-error').text()).toContain('too weak')
    expect(wrapper.get('#email').attributes('aria-invalid')).toBe('true')
  })

  it('shows other failures as a banner', async () => {
    authApi.register.mockRejectedValue(
      new ApiError({ message: 'The server ran into a problem. Please try again.', status: 500 }),
    )
    const { wrapper } = await mountAt(RegisterView, '/register')
    await fillRegister(wrapper, 'a@example.com', STRONG_PW)
    expect(wrapper.get('[data-alert="error"]').text()).toContain('ran into a problem')
  })
})
