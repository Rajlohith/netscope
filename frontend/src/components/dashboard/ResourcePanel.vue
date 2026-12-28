<script setup>
import { computed } from 'vue'

import AlertBanner from '@/components/common/AlertBanner.vue'
import AppCard from '@/components/common/AppCard.vue'

const props = defineProps({
  /** Authoritative resource object returned by GET /api/v1/auth/me */
  resources: { type: Object, required: true },
})

const MIB = 1024 * 1024
const GIB = 1024 * 1024 * 1024

function formatBinarySize(numBytes) {
  if (numBytes === null || numBytes === undefined) return '—'
  if (numBytes >= GIB) {
    const val = numBytes / GIB
    return `${Number.isInteger(val) ? val : val.toFixed(2)} GiB`
  }
  const val = numBytes / MIB
  if (val >= 1) return `${Number.isInteger(val) ? val : val.toFixed(1)} MiB`
  return `${Math.round(numBytes / 1024)} KiB`
}

function formatQuotaBytes(numBytes) {
  if (numBytes === null || numBytes === undefined) return '—'
  if (numBytes >= GIB && numBytes % GIB === 0) return `${numBytes / GIB} GB`
  const mb = numBytes / MIB
  if (mb >= 1) return `${Number.isInteger(mb) ? mb : mb.toFixed(1)} MB`
  return `${numBytes} B`
}

const plan = computed(() => props.resources.plan || 'free')
const isPro = computed(() => plan.value === 'pro')
const planLabel = computed(() => (isPro.value ? 'Pro' : 'Free'))

const limits = computed(() => props.resources.limits || {})
const usage = computed(() => props.resources.usage || {})

const storageUsed = computed(() => Number(usage.value.storage_used_bytes ?? 0))
const storageQuota = computed(() => Number(limits.value.storage_quota_bytes ?? 0))
const storagePercent = computed(() => {
  if (!storageQuota.value) return 0
  return Math.min(100, Math.round((storageUsed.value / storageQuota.value) * 100))
})

const storageBarClass = computed(() => {
  if (storagePercent.value >= 95) return 'bg-red-600'
  if (storagePercent.value >= 80) return 'bg-amber-500'
  return isPro.value ? 'bg-indigo-600' : 'bg-blue-600'
})

const activeAnalyses = computed(() => Number(usage.value.active_analyses ?? 0))
const maxConcurrent = computed(() => Number(limits.value.max_concurrent_analyses ?? 0))
const queuedAnalyses = computed(() => usage.value.queued_analyses)
const hasQueued = computed(() => queuedAnalyses.value !== null && queuedAnalyses.value !== undefined)

const cpuLabel = computed(() => {
  const cpu = limits.value.cpu_limit
  if (cpu === null || cpu === undefined) return '—'
  return `${cpu} CPU`
})
const memoryLabel = computed(() => formatBinarySize(limits.value.memory_limit_bytes))
const priorityLabel = computed(() => (limits.value.priority === 'high' ? 'High' : 'Normal'))

const atStorageLimit = computed(() => storageQuota.value > 0 && storageUsed.value >= storageQuota.value)
const atConcurrencyLimit = computed(() => maxConcurrent.value > 0 && activeAnalyses.value >= maxConcurrent.value)

const worker = computed(() => props.resources.worker || null)
const WORKER_STYLES = {
  ready: { label: 'Ready', badge: 'bg-green-50 text-green-700 ring-green-600/20', dot: 'bg-green-500' },
  starting: { label: 'Starting', badge: 'bg-amber-50 text-amber-800 ring-amber-600/20', dot: 'bg-amber-500 animate-pulse' },
  stopping: { label: 'Stopping', badge: 'bg-slate-100 text-slate-700 ring-slate-500/20', dot: 'bg-slate-500' },
  unavailable: { label: 'Unavailable', badge: 'bg-slate-100 text-slate-600 ring-slate-500/20', dot: 'bg-slate-400' },
}
const workerMeta = computed(() => WORKER_STYLES[worker.value?.status] || WORKER_STYLES.unavailable)
</script>

<template>
  <AppCard
    title="Plan & resource limits"
    subtitle="Authoritative quotas and live usage for your account"
    data-testid="resource-panel"
  >
    <template #actions>
      <div class="flex flex-wrap items-center gap-2">
        <span
          v-if="worker"
          data-testid="worker-status-badge"
          class="inline-flex items-center gap-1.5 rounded-full px-2.5 py-0.5 text-xs font-medium ring-1 ring-inset"
          :class="workerMeta.badge"
          :title="worker.error || `Analysis environment: ${workerMeta.label}`"
        >
          <span class="h-1.5 w-1.5 rounded-full" :class="workerMeta.dot" aria-hidden="true" />
          Worker: {{ workerMeta.label }}
        </span>
        <span
          data-testid="plan-badge"
          class="inline-flex items-center rounded-full px-2.5 py-0.5 text-xs font-semibold ring-1 ring-inset"
          :class="
            isPro
              ? 'bg-indigo-50 text-indigo-700 ring-indigo-600/20'
              : 'bg-slate-100 text-slate-700 ring-slate-500/20'
          "
        >
          {{ planLabel }} plan
        </span>
      </div>
    </template>

    <div class="space-y-4">
      <AlertBanner v-if="atStorageLimit" kind="error">
        Storage quota reached ({{ formatQuotaBytes(storageUsed) }} / {{ formatQuotaBytes(storageQuota) }}). Delete existing captures to upload more.
      </AlertBanner>
      <AlertBanner v-else-if="atConcurrencyLimit" kind="warning">
        Concurrent analysis limit reached ({{ activeAnalyses }} / {{ maxConcurrent }} active). New jobs will wait until an active analysis finishes.
      </AlertBanner>

      <div class="grid grid-cols-1 gap-4 md:grid-cols-2 lg:grid-cols-4">
        <div class="rounded-md border border-slate-200 bg-slate-50/70 p-3">
          <div class="flex items-baseline justify-between gap-2">
            <span class="text-xs font-medium text-slate-600">Storage usage</span>
            <span class="text-xs font-semibold text-slate-900" data-testid="storage-percent">
              {{ storagePercent }}%
            </span>
          </div>
          <p class="mt-1 text-sm font-semibold text-slate-900" data-testid="storage-usage">
            {{ formatQuotaBytes(storageUsed) }} / {{ formatQuotaBytes(storageQuota) }}
          </p>
          <div
            class="mt-2 h-2 overflow-hidden rounded-full bg-slate-200"
            role="progressbar"
            aria-label="Storage quota usage"
            aria-valuemin="0"
            aria-valuemax="100"
            :aria-valuenow="storagePercent"
          >
            <div
              class="h-full transition-all"
              :class="storageBarClass"
              :style="{ width: `${storagePercent}%` }"
            />
          </div>
        </div>

        <div class="rounded-md border border-slate-200 bg-slate-50/70 p-3">
          <span class="text-xs font-medium text-slate-600">Active analyses</span>
          <p class="mt-1 text-lg font-semibold text-slate-900" data-testid="active-analyses">
            {{ activeAnalyses }} / {{ maxConcurrent }}
          </p>
          <p v-if="hasQueued" class="mt-1 text-xs text-slate-500" data-testid="queued-analyses">
            {{ queuedAnalyses }} queued in scheduler
          </p>
        </div>

        <div class="rounded-md border border-slate-200 bg-slate-50/70 p-3">
          <span class="text-xs font-medium text-slate-600">Compute limits</span>
          <p class="mt-1 text-sm font-semibold text-slate-900" data-testid="compute-limits">
            {{ cpuLabel }} · {{ memoryLabel }}
          </p>
          <p class="mt-1 text-xs text-slate-500">Per-plan worker allowance</p>
        </div>

        <div class="rounded-md border border-slate-200 bg-slate-50/70 p-3">
          <span class="text-xs font-medium text-slate-600">Scheduling priority</span>
          <p class="mt-1 text-sm font-semibold text-slate-900" data-testid="plan-priority">
            {{ priorityLabel }}
          </p>
          <p class="mt-1 text-xs text-slate-500">
            {{ isPro ? 'Prioritised ahead of Free jobs' : 'Standard queue order' }}
          </p>
        </div>
      </div>
    </div>
  </AppCard>
</template>
