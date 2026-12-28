import { onBeforeUnmount, ref } from 'vue'

/**
 * Tracks a countdown in seconds (e.g. cooldown before allowing another resend request).
 */
export function useCooldown(defaultSeconds = 60) {
  const remaining = ref(0)
  let timer = null

  function stop() {
    if (timer !== null) {
      clearInterval(timer)
      timer = null
    }
  }

  function start(seconds = defaultSeconds) {
    stop()
    remaining.value = Math.max(1, Math.ceil(seconds))
    timer = setInterval(() => {
      remaining.value -= 1
      if (remaining.value <= 0) {
        remaining.value = 0
        stop()
      }
    }, 1000)
  }

  onBeforeUnmount(stop)

  return { remaining, start, stop }
}
