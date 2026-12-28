import { defineStore } from 'pinia'
import { computed, ref } from 'vue'

import { eventsApi } from '@/api/events'

export const useActivityStore = defineStore('activity', () => {
  const items = ref([])
  const loading = ref(false)
  const error = ref(null)
  // Client-side display filter only: clearing never deletes persisted backend history.
  const hiddenIds = ref(new Set())

  const visibleItems = computed(() => items.value.filter((event) => !hiddenIds.value.has(event.id)))

  /** @param {{silent?: boolean, limit?: number}} [options] */
  async function fetch({ silent = false, limit = 50 } = {}) {
    if (!silent) {
      loading.value = true
      error.value = null
    }
    try {
      const data = await eventsApi.list({ limit })
      items.value = Array.isArray(data?.items) ? data.items : []
      error.value = null
    } catch (e) {
      if (!silent) error.value = e
      else error.value = e
    } finally {
      if (!silent) loading.value = false
    }
  }

  /** Clear currently visible lines in the terminal UI without removing server audit history. */
  function clearDisplay() {
    const next = new Set(hiddenIds.value)
    for (const item of items.value) {
      if (item?.id) next.add(item.id)
    }
    hiddenIds.value = next
  }

  /** Restore hidden lines (e.g. when mounting fresh after navigating/refreshing). */
  function resetDisplayFilter() {
    hiddenIds.value = new Set()
  }

  function reset() {
    items.value = []
    loading.value = false
    error.value = null
    hiddenIds.value = new Set()
  }

  return {
    items,
    visibleItems,
    loading,
    error,
    fetch,
    clearDisplay,
    resetDisplayFilter,
    reset,
  }
})
