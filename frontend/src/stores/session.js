import { useActivityStore } from './activity'
import { useAnalyticsStore } from './analytics'
import { useCaptureDetailStore } from './captureDetail'
import { useCapturesStore } from './captures'
import { useDashboardStore } from './dashboard'

/** Forget every user-specific piece of data held in memory (on sign-out, expiry, or account switch). */
export function resetSessionData() {
  useActivityStore().reset()
  useAnalyticsStore().reset()
  useCapturesStore().reset()
  useDashboardStore().reset()
  useCaptureDetailStore().reset()
}
