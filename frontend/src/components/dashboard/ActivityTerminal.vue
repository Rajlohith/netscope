<script setup>
import { nextTick, ref, watch } from 'vue'

import { clock } from '@/utils/format'

const props = defineProps({
  events: { type: Array, default: () => [] },
  loading: { type: Boolean, default: false },
  error: { type: [Object, Error, null], default: null },
  live: { type: Boolean, default: true },
})

const emit = defineEmits(['clear'])

const scrollEl = ref(null)

const LEVEL_STYLES = {
  success: { label: 'OK', class: 'text-emerald-400' },
  warning: { label: 'WARN', class: 'text-amber-400' },
  error: { label: 'ERR', class: 'text-rose-400' },
  info: { label: 'INFO', class: 'text-sky-400' },
}

const badgeFor = (level) => LEVEL_STYLES[level] || LEVEL_STYLES.info

function formatTime(iso) {
  const t = clock(iso)
  return t.length > 12 ? t.slice(0, 12) : t
}

watch(
  () => props.events.length,
  async () => {
    await nextTick()
    const el = scrollEl.value
    if (!el) return
    // Auto-scroll only when the user is already near the bottom of the terminal.
    const nearBottom = el.scrollHeight - el.scrollTop - el.clientHeight < 96
    if (nearBottom || el.scrollTop === 0) {
      el.scrollTop = el.scrollHeight
    }
  },
)
</script>

<template>
  <section
    class="overflow-hidden rounded-lg bg-slate-950 text-slate-100 shadow-sm ring-1 ring-slate-800"
    data-testid="activity-terminal"
    aria-label="Live activity terminal"
  >
    <header class="flex items-center justify-between gap-4 border-b border-slate-800 bg-slate-900 px-4 py-2.5">
      <div class="flex min-w-0 items-center gap-3">
        <div class="flex items-center gap-1.5" aria-hidden="true">
          <span class="h-2.5 w-2.5 rounded-full bg-rose-500/80" />
          <span class="h-2.5 w-2.5 rounded-full bg-amber-400/80" />
          <span class="h-2.5 w-2.5 rounded-full bg-emerald-400/80" />
        </div>
        <span class="truncate font-mono text-xs font-medium text-slate-200">
          netscope@activity — live console
        </span>
        <span
          class="inline-flex items-center gap-1.5 rounded bg-slate-800 px-2 py-0.5 font-mono text-[10px] uppercase tracking-wider text-slate-300"
          data-testid="terminal-status"
        >
          <span
            class="h-1.5 w-1.5 rounded-full"
            :class="error ? 'bg-amber-400' : live ? 'bg-emerald-400 animate-pulse' : 'bg-slate-500'"
            aria-hidden="true"
          />
          {{ error ? 'reconnecting' : live ? 'live' : 'idle' }}
        </span>
      </div>

      <div class="flex items-center gap-3">
        <span class="font-mono text-[11px] text-slate-400" data-testid="terminal-count">
          {{ events.length }} {{ events.length === 1 ? 'event' : 'events' }}
        </span>
        <button
          type="button"
          data-testid="terminal-clear-btn"
          class="rounded border border-slate-700 bg-slate-800 px-2.5 py-1 font-mono text-[11px] font-medium text-slate-200 transition hover:bg-slate-700 hover:text-white focus:outline-none focus:ring-2 focus:ring-sky-500"
          @click="emit('clear')"
        >
          Clear Display
        </button>
      </div>
    </header>

    <div
      ref="scrollEl"
      class="max-h-72 min-h-[11rem] overflow-y-auto px-4 py-3 font-mono text-xs leading-6"
      role="log"
      aria-live="polite"
      aria-relevant="additions"
    >
      <p v-if="loading && !events.length" class="text-slate-500">
        Connecting to activity stream…
      </p>
      <p v-else-if="!events.length" class="text-slate-500" data-testid="terminal-empty">
        No events to display. Upload a capture or run an analysis to see live activity.
      </p>
      <ul v-else class="space-y-0.5" data-testid="terminal-lines">
        <li
          v-for="event in events"
          :key="event.id"
          class="flex items-baseline gap-2.5 break-words"
          :data-event-type="event.event_type"
        >
          <span class="shrink-0 tabular-nums text-slate-500">{{ formatTime(event.created_at) }}</span>
          <span
            class="w-10 shrink-0 font-semibold"
            :class="badgeFor(event.level).class"
          >
            [{{ badgeFor(event.level).label }}]
          </span>
          <span class="shrink-0 text-slate-400">{{ event.event_type }}</span>
          <span class="min-w-0 text-slate-100">{{ event.message }}</span>
        </li>
      </ul>
    </div>
  </section>
</template>
