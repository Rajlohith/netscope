/**
 * Client-side password policy checks and 4-level strength assessment.
 *
 * Mirrors backend/app/services/password_validation.py so users get immediate
 * feedback without transmitting passwords to any external service. The backend
 * remains the authoritative enforcement layer.
 */

export const MIN_PASSWORD_LENGTH = 8
export const MAX_PASSWORD_LENGTH = 128

const UPPER_RE = /[A-Z]/
const LOWER_RE = /[a-z]/
const DIGIT_RE = /[0-9]/
const SPECIAL_RE = /[^A-Za-z0-9\s]/
const REPEATED_RE = /(.)\1{2,}/

const COMMON_PASSWORDS = new Set([
  'password',
  'password123',
  '123456',
  '12345678',
  'qwerty123',
  'admin123',
  'letmein',
  'welcome123',
  'iloveyou',
  'abc123',
  '1234567',
  '123456789',
  '1234567890',
  '0123456789',
  '000000',
  '00000000',
  '111111',
  '11111111',
  '22222222',
  '654321',
  '987654321',
  '123123',
  '123123123',
  '12341234',
  '1q2w3e4r',
  '1q2w3e4r5t',
  '1qaz2wsx',
  '1qaz@wsx',
  'q1w2e3r4',
  'qwerty',
  'qwertyuiop',
  'qwerty1234',
  'asdfgh',
  'asdfghjkl',
  'zxcvbnm',
  'abc12345',
  'abcd1234',
  'password1',
  'password12',
  'password1234',
  'password!',
  'password1!',
  'passw0rd',
  'passw0rd!',
  'p@ssword',
  'p@ssword1',
  'p@ssw0rd',
  'p@ssw0rd!',
  'p@ssw0rd1',
  'p@ssw0rd123',
  'pass1234',
  'admin',
  'admin1',
  'admin1234',
  'admin@123',
  'administrator',
  'root',
  'root1234',
  'toor',
  'guest',
  'guest123',
  'test',
  'test1234',
  'testing123',
  'demo',
  'demo1234',
  'user',
  'user1234',
  'login',
  'access',
  'secret',
  'secret123',
  'changeme',
  'changeme1',
  'default',
  'welcome',
  'welcome1',
  'welcome1!',
  'welcome@123',
  'letmein1',
  'letmein1!',
  'monkey',
  'monkey123',
  'dragon',
  'dragon123',
  'master',
  'master123',
  'princess',
  'sunshine',
  'football',
  'baseball',
  'shadow',
  'superman',
  'batman',
  'trustno1',
  'starwars',
  'killer',
  'ashley',
  'michael',
  'jennifer',
  'jessica',
  'mustang',
  'pepper',
  'hunter',
  'hunter2',
  'silver',
  'summer',
  'winter',
  'spring',
  'autumn',
  'flower',
  'charlie',
  'daniel',
  'andrew',
  'thomas',
  'matthew',
  'robert',
  'george',
  'nicole',
  'freedom',
  'whatever',
  'nothing',
  'loveme',
  'iloveyou1',
  'iloveyou!',
  'football1',
  'super123',
  'ninja123',
  'matrix123',
  'netscope',
  'netscope1',
  'netscope123',
  'netscope!1',
])

const SEQUENCES = [
  '0123', '1234', '2345', '3456', '4567', '5678', '6789', '7890',
  '9876', '8765', '7654', '6543', '5432', '4321', '3210',
  'abcd', 'bcde', 'cdef', 'defg', 'efgh', 'fghi', 'ghij', 'hijk',
  'qwer', 'wert', 'erty', 'rtyu', 'tyui', 'yuio', 'uiop',
  'asdf', 'sdfg', 'dfgh', 'fghj', 'ghjk', 'hjkl',
  'zxcv', 'xcvb', 'cvbn', 'vbnm',
]

const LEET_MAP = {
  '@': 'a',
  4: 'a',
  8: 'b',
  3: 'e',
  1: 'i',
  '!': 'i',
  0: 'o',
  $: 's',
  5: 's',
  7: 't',
}

function deleet(value) {
  return [...value].map((ch) => LEET_MAP[ch] ?? ch).join('')
}

export function isCommonPassword(password) {
  if (!password) return false
  const lowered = password.toLowerCase()
  if (COMMON_PASSWORDS.has(lowered)) return true

  const base = lowered.replace(/[0-9!@#$%^&*._-]+$/, '')
  if (base && COMMON_PASSWORDS.has(base)) return true

  if (base && COMMON_PASSWORDS.has(deleet(base))) return true
  if (COMMON_PASSWORDS.has(deleet(lowered))) return true

  return false
}

function emailPortions(email) {
  if (typeof email !== 'string') return []
  const cleaned = email.trim().toLowerCase()
  if (!cleaned || !cleaned.includes('@')) return []

  const portions = new Set([cleaned])
  const [local, domain = ''] = cleaned.split('@', 2)
  if (local.length >= 3) portions.add(local)
  for (const token of local.split(/[._+-]+/)) {
    if (token.length >= 3) portions.add(token)
  }
  const cleanDomain = domain.replace(/\.+$/, '')
  if (cleanDomain.length >= 4) portions.add(cleanDomain)
  return [...portions]
}

export function containsEmailPortion(password, email) {
  if (!password || !email) return false
  const lowered = password.toLowerCase()
  return emailPortions(email).some((part) => lowered.includes(part))
}

function hasSequence(password) {
  const lowered = password.toLowerCase()
  return SEQUENCES.some((seq) => lowered.includes(seq))
}

export function evaluatePasswordRequirements(password, email = '') {
  const pwd = typeof password === 'string' ? password : ''
  return [
    {
      id: 'length',
      label: `${MIN_PASSWORD_LENGTH}–${MAX_PASSWORD_LENGTH} characters`,
      met: pwd.length >= MIN_PASSWORD_LENGTH && pwd.length <= MAX_PASSWORD_LENGTH,
    },
    { id: 'uppercase', label: 'At least one uppercase letter (A–Z)', met: UPPER_RE.test(pwd) },
    { id: 'lowercase', label: 'At least one lowercase letter (a–z)', met: LOWER_RE.test(pwd) },
    { id: 'digit', label: 'At least one number (0–9)', met: DIGIT_RE.test(pwd) },
    { id: 'special', label: 'At least one special character', met: SPECIAL_RE.test(pwd) },
    { id: 'whitespace', label: 'No leading or trailing spaces', met: pwd.length > 0 && pwd === pwd.trim() },
    { id: 'not_common', label: 'Not a common or compromised password', met: pwd.length > 0 && !isCommonPassword(pwd) },
    { id: 'not_email', label: 'Does not contain your email address', met: pwd.length > 0 && !containsEmailPortion(pwd, email) },
  ]
}

export function assessPasswordStrength(password, email = '') {
  const pwd = typeof password === 'string' ? password : ''
  const requirements = evaluatePasswordRequirements(pwd, email)
  if (!pwd) {
    return {
      score: 0,
      level: 'weak',
      label: 'Weak',
      requirements,
      suggestions: ['Enter a password with at least 12 characters for better protection.'],
    }
  }

  const allMet = requirements.every((r) => r.met)
  const hasRep = REPEATED_RE.test(pwd)
  const hasSeq = hasSequence(pwd)
  const uniqueChars = new Set(pwd).size
  const length = pwd.length

  const suggestions = []
  if (length < 12) suggestions.push('Use at least 12–16 characters or a passphrase.')
  if (hasRep) suggestions.push('Avoid repeating the same character three or more times.')
  if (hasSeq) suggestions.push('Avoid predictable keyboard or character sequences.')
  for (const req of requirements) {
    if (!req.met) suggestions.push(`${req.label}.`)
  }

  if (!allMet) {
    return {
      score: length >= MIN_PASSWORD_LENGTH ? 1 : 0,
      level: 'weak',
      label: 'Weak',
      requirements,
      suggestions: suggestions.slice(0, 4),
    }
  }

  let points = 0
  if (length >= 12) points += 1
  if (length >= 16) points += 2
  else if (length >= 14 && uniqueChars >= 10) points += 1
  if (uniqueChars >= 10) points += 1
  if (hasRep) points -= 1
  if (hasSeq) points -= 1

  if (points >= 3) {
    return { score: 4, level: 'strong', label: 'Strong', requirements, suggestions: [] }
  }
  if (points >= 1) {
    return {
      score: 3,
      level: 'good',
      label: 'Good',
      requirements,
      suggestions: suggestions.slice(0, 2).length
        ? suggestions.slice(0, 2)
        : ['Add a few more characters to make it Strong.'],
    }
  }
  return {
    score: 2,
    level: 'fair',
    label: 'Fair',
    requirements,
    suggestions: suggestions.slice(0, 3).length
      ? suggestions.slice(0, 3)
      : ['Use a longer passphrase with more unique characters.'],
  }
}

export function validatePasswordClient(password, email = '', confirmPassword = undefined) {
  const pwd = typeof password === 'string' ? password : ''
  if (!pwd) return { password: 'Password is required.', confirm: '' }
  if (pwd !== pwd.trim()) return { password: 'Password must not start or end with spaces.', confirm: '' }
  if (pwd.length < MIN_PASSWORD_LENGTH) {
    return { password: `Password must be at least ${MIN_PASSWORD_LENGTH} characters.`, confirm: '' }
  }
  if (pwd.length > MAX_PASSWORD_LENGTH) {
    return { password: `Password must be at most ${MAX_PASSWORD_LENGTH} characters.`, confirm: '' }
  }
  if (!UPPER_RE.test(pwd)) return { password: 'Password must include at least one uppercase letter (A–Z).', confirm: '' }
  if (!LOWER_RE.test(pwd)) return { password: 'Password must include at least one lowercase letter (a–z).', confirm: '' }
  if (!DIGIT_RE.test(pwd)) return { password: 'Password must include at least one number (0–9).', confirm: '' }
  if (!SPECIAL_RE.test(pwd)) return { password: 'Password must include at least one special character.', confirm: '' }
  if (isCommonPassword(pwd)) {
    return { password: 'This password is too common or has appeared in data breaches. Choose a stronger password.', confirm: '' }
  }
  if (containsEmailPortion(pwd, email)) {
    return { password: 'Password must not contain your email address or parts of it.', confirm: '' }
  }
  if (confirmPassword !== undefined && confirmPassword !== pwd) {
    return { password: '', confirm: 'Passwords do not match.' }
  }
  return { password: '', confirm: '' }
}
