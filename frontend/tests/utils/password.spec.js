import { describe, expect, it } from 'vitest'

import {
  assessPasswordStrength,
  containsEmailPortion,
  isCommonPassword,
  validatePasswordClient,
} from '@/utils/password'

describe('password validation & strength', () => {
  it('accepts a valid 8-character password with matching confirmation', () => {
    expect(validatePasswordClient('Zx9!mQ2#', 'alice@example.com', 'Zx9!mQ2#')).toEqual({
      password: '',
      confirm: '',
    })
  })

  it('rejects length, complexity, whitespace, common, email-derived, and mismatch errors', () => {
    expect(validatePasswordClient('Ab1!xyz', 'alice@example.com').password).toMatch(/at least 8/i)
    expect(validatePasswordClient('A' + 'b'.repeat(125) + '1!z', 'alice@example.com').password).toMatch(/at most 128/i)
    expect(validatePasswordClient('lowercase1!x', 'alice@example.com').password).toMatch(/uppercase/i)
    expect(validatePasswordClient('UPPERCASE1!X', 'alice@example.com').password).toMatch(/lowercase/i)
    expect(validatePasswordClient('NoDigitsHere!', 'alice@example.com').password).toMatch(/number/i)
    expect(validatePasswordClient('NoSpecial123', 'alice@example.com').password).toMatch(/special/i)
    expect(validatePasswordClient(' Valid1!Pass', 'alice@example.com').password).toMatch(/spaces/i)
    expect(validatePasswordClient('Valid1!Pass ', 'alice@example.com').password).toMatch(/spaces/i)
    expect(validatePasswordClient('Password1!', 'alice@example.com').password).toMatch(/common/i)
    expect(validatePasswordClient('Alice@2026!Strong', 'alice@example.com').password).toMatch(/email/i)
    expect(validatePasswordClient('Zx9!mQ2#', 'alice@example.com', 'Different!1').confirm).toMatch(/match/i)
  })

  it('detects common and email-derived passwords', () => {
    for (const weak of ['password', 'password123', '123456', '12345678', 'qwerty123', 'admin123', 'letmein', 'welcome123', 'iloveyou', 'abc123']) {
      expect(isCommonPassword(weak)).toBe(true)
    }
    expect(containsEmailPortion('Student!Rvce.edu.in1', 'student@rvce.edu.in')).toBe(true)
    expect(containsEmailPortion('T9$mK2!vP7#xL4@qR8', 'student@rvce.edu.in')).toBe(false)
  })

  it('classifies Weak, Fair, Good, and Strong accurately', () => {
    expect(assessPasswordStrength('').label).toBe('Weak')
    expect(assessPasswordStrength('Password1!').label).toBe('Weak')
    expect(assessPasswordStrength('Zx9!mQ2#').label).toBe('Fair')
    expect(assessPasswordStrength('M7!pQ9#rL2@k').label).toBe('Good')
    expect(assessPasswordStrength('T9$mK2!vP7#xL4@qR8').label).toBe('Strong')
  })
})
