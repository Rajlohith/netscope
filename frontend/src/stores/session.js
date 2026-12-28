import { useActivityStore } from './activity'
import { useCaptureDetailStore } from './captureDetail'
import { useCapturesStore } from './captures'
import { useDashboardStore } from './dashboard'

/** Forget every user-specific piece of data held in memory (on sign-out or session expiry). */
export function resetSessionData() {
  useActivityStore().reset()
  useCapturesStore().reset()
  useDashboardStore().reset()
  useCaptureDetailStore().reset()
}
