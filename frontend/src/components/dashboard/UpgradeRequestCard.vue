<script setup>
import { computed, onBeforeUnmount, onMounted, ref, watch } from 'vue'

import { upgradeRequestsApi } from '@/api/upgradeRequests'
import AlertBanner from '@/components/common/AlertBanner.vue'
import AppCard from '@/components/common/AppCard.vue'
import { useAuthStore } from '@/stores/auth'
import { saveBlob } from '@/utils/download'
import { bytes, dateTime } from '@/utils/format'

const auth = useAuthStore()

const loading = ref(false)
const loadError = ref('')
const requests = ref([])
const paymentInfo = ref(null)
const qrObjectUrl = ref('')
const evidenceObjectUrls = ref({})

const utr = ref('')
const evidenceFile = ref(null)
const fileInput = ref(null)
const submitting = ref(false)
const submitError = ref('')
const submitSuccess = ref('')
const copied = ref(false)

const isPro = computed(() => auth.resources?.plan === 'pro' || auth.user?.plan === 'pro')
const pendingRequest = computed(() => requests.value.find((r) => r.status === 'pending') || null)
const latestRequest = computed(() => requests.value[0] || null)
const canShowForm = computed(() => !isPro.value && !pendingRequest.value)

const maxMb = computed(() => {
  const raw = paymentInfo.value?.max_evidence_bytes
  return raw ? Math.round(raw / (1024 * 1024)) : 5
})

const STATUS_BADGE = {
  pending: 'bg-amber-50 text-amber-800 ring-amber-600/20',
  approved: 'bg-green-50 text-green-700 ring-green-600/20',
  rejected: 'bg-red-50 text-red-700 ring-red-600/20',
}

function revokeObjectUrls() {
  if (typeof URL === 'undefined' || typeof URL.revokeObjectURL !== 'function') {
    qrObjectUrl.value = ''
    evidenceObjectUrls.value = {}
    return
  }
  if (qrObjectUrl.value) {
    URL.revokeObjectURL(qrObjectUrl.value)
    qrObjectUrl.value = ''
  }
  for (const url of Object.values(evidenceObjectUrls.value)) {
    if (url) URL.revokeObjectURL(url)
  }
  evidenceObjectUrls.value = {}
}

async function loadAssets(items, info) {
  if (typeof URL === 'undefined' || typeof URL.createObjectURL !== 'function') return
  const expectedUser = auth.user?.id ?? null

  if (info?.has_qr_image && info?.qr_url) {
    try {
      const blob = await upgradeRequestsApi.fetchAsset(info.qr_url)
      if ((auth.user?.id ?? null) !== expectedUser) return
      if (qrObjectUrl.value) URL.revokeObjectURL(qrObjectUrl.value)
      qrObjectUrl.value = URL.createObjectURL(blob)
    } catch {
      qrObjectUrl.value = ''
    }
  }

  for (const req of items) {
    if (!req?.has_evidence || !req?.evidence_url) continue
    try {
      const blob = await upgradeRequestsApi.fetchAsset(req.evidence_url)
      if ((auth.user?.id ?? null) !== expectedUser) return
      const prev = evidenceObjectUrls.value[req.id]
      if (prev) URL.revokeObjectURL(prev)
      evidenceObjectUrls.value = {
        ...evidenceObjectUrls.value,
        [req.id]: URL.createObjectURL(blob),
      }
    } catch {
      /* preview unavailable */
    }
  }
}

async function downloadEvidence(req) {
  if (!req?.evidence_url) return
  try {
    const blob = await upgradeRequestsApi.fetchAsset(req.evidence_url, { download: true })
    saveBlob(blob, req.evidence_filename || 'payment-evidence')
  } catch (e) {
    submitError.value = e.message || 'Could not download screenshot.'
  }
}

async function load() {
  loading.value = true
  loadError.value = ''
  try {
    const data = await upgradeRequestsApi.list()
    requests.value = Array.isArray(data?.items) ? data.items : []
    paymentInfo.value = data?.payment_info || null
    void loadAssets(requests.value, paymentInfo.value)
  } catch (e) {
    loadError.value = e.message || 'Could not load upgrade request details.'
  } finally {
    loading.value = false
  }
}

function onFileChange(event) {
  submitError.value = ''
  const chosen = event.target.files?.[0] ?? null
  if (!chosen) {
    evidenceFile.value = null
    return
  }
  const lower = chosen.name.toLowerCase()
  if (!lower.endsWith('.png') && !lower.endsWith('.jpg') && !lower.endsWith('.jpeg')) {
    submitError.value = 'Unsupported screenshot format. Upload a PNG, JPG, or JPEG image.'
    evidenceFile.value = null
    if (fileInput.value) fileInput.value.value = ''
    return
  }
  const limit = paymentInfo.value?.max_evidence_bytes || 5 * 1024 * 1024
  if (chosen.size > limit) {
    submitError.value = `Screenshot exceeds the ${maxMb.value} MB size limit.`
    evidenceFile.value = null
    if (fileInput.value) fileInput.value.value = ''
    return
  }
  evidenceFile.value = chosen
}

async function copyUpi() {
  const id = paymentInfo.value?.upi_id
  if (!id || !navigator?.clipboard?.writeText) return
  try {
    await navigator.clipboard.writeText(id)
    copied.value = true
    setTimeout(() => {
      copied.value = false
    }, 2000)
  } catch {
    copied.value = false
  }
}

async function submit() {
  if (submitting.value) return
  submitError.value = ''
  submitSuccess.value = ''
  submitting.value = true
  try {
    const data = await upgradeRequestsApi.create({
      transaction_reference: utr.value,
      evidence: evidenceFile.value,
    })
    if (data?.request) {
      requests.value = [data.request, ...requests.value]
      void loadAssets([data.request], null)
    }
    utr.value = ''
    evidenceFile.value = null
    if (fileInput.value) fileInput.value.value = ''
    submitSuccess.value = 'Upgrade request submitted and is awaiting operator review.'
  } catch (e) {
    submitError.value = e.message || 'Could not submit upgrade request.'
  } finally {
    submitting.value = false
  }
}

function resetLocalState() {
  revokeObjectUrls()
  requests.value = []
  paymentInfo.value = null
  utr.value = ''
  evidenceFile.value = null
  if (fileInput.value) fileInput.value.value = ''
  loadError.value = ''
  submitError.value = ''
  submitSuccess.value = ''
  copied.value = false
}

watch(
  () => auth.user?.id ?? null,
  (nextId, prevId) => {
    if (prevId !== undefined && nextId !== prevId) {
      resetLocalState()
      if (nextId) void load()
    }
  },
)

onMounted(load)
onBeforeUnmount(revokeObjectUrls)
</script>

<template>
  <AppCard
    title="Upgrade to Pro"
    subtitle="Manual UPI payment instructions and upgrade request review status"
    data-testid="upgrade-request-card"
  >
    <p v-if="loading && !paymentInfo && !requests.length" class="text-sm text-slate-500">
      Loading upgrade options…
    </p>
    <AlertBanner v-else-if="loadError" kind="error">{{ loadError }}</AlertBanner>

    <div v-else class="space-y-5">
      <AlertBanner v-if="isPro" kind="success" data-testid="already-pro-banner">
        Your account is on the <strong>Pro plan</strong>. Enjoy 2 GB storage, 2 concurrent analyses, and high scheduling priority.
      </AlertBanner>

      <template v-if="canShowForm && paymentInfo">
        <div
          class="grid grid-cols-1 gap-4 rounded-md border border-slate-200 bg-slate-50 p-4 md:grid-cols-[1fr_auto]"
          data-testid="payment-instructions"
        >
          <div class="space-y-2 text-sm text-slate-700">
            <p class="font-semibold text-slate-900">
              Manual UPI payment
              <span v-if="paymentInfo.price_label" class="ml-2 text-xs font-medium text-indigo-700">
                {{ paymentInfo.price_label }}
              </span>
            </p>
            <p v-if="paymentInfo.instructions">{{ paymentInfo.instructions }}</p>
            <div v-if="paymentInfo.upi_id" class="flex flex-wrap items-center gap-2 pt-1">
              <span class="text-xs font-medium text-slate-500">UPI ID:</span>
              <code
                class="rounded bg-white px-2 py-0.5 font-mono text-xs font-semibold text-slate-900 ring-1 ring-slate-200"
                data-testid="upi-id"
              >
                {{ paymentInfo.upi_id }}
              </code>
              <button
                type="button"
                class="text-xs font-medium text-blue-700 hover:underline"
                @click="copyUpi"
              >
                {{ copied ? 'Copied' : 'Copy' }}
              </button>
            </div>
            <p v-else class="text-xs text-slate-500">
              UPI ID is not configured yet on this server. Contact the operator for payment details.
            </p>
          </div>

          <div
            v-if="paymentInfo.has_qr_image && qrObjectUrl"
            class="flex flex-col items-center justify-center rounded-md border border-slate-200 bg-white p-2"
            data-testid="payment-qr"
          >
            <img
              :src="qrObjectUrl"
              alt="UPI payment QR code"
              class="h-28 w-28 object-contain"
            />
            <span class="mt-1 text-[11px] text-slate-500">Scan to pay</span>
          </div>
        </div>

        <AlertBanner v-if="submitSuccess" kind="success">{{ submitSuccess }}</AlertBanner>
        <AlertBanner v-if="submitError" kind="error">{{ submitError }}</AlertBanner>

        <form class="space-y-4" data-testid="upgrade-request-form" @submit.prevent="submit">
          <div>
            <label for="upgrade-utr" class="block text-sm font-medium text-slate-700">
              Transaction reference / UTR <span class="font-normal text-slate-400">(optional)</span>
            </label>
            <input
              id="upgrade-utr"
              v-model="utr"
              type="text"
              maxlength="128"
              placeholder="e.g. 436212345678"
              class="field mt-1"
            />
          </div>

          <div>
            <label for="upgrade-evidence" class="block text-sm font-medium text-slate-700">
              Payment screenshot <span class="font-normal text-slate-400">(optional · PNG, JPG, JPEG · max {{ maxMb }} MB)</span>
            </label>
            <input
              id="upgrade-evidence"
              ref="fileInput"
              type="file"
              accept=".png,.jpg,.jpeg,image/png,image/jpeg"
              class="mt-1 block w-full text-sm text-slate-600 file:mr-3 file:rounded-md file:border-0 file:bg-slate-100 file:px-3 file:py-1.5 file:text-xs file:font-medium file:text-slate-700 hover:file:bg-slate-200"
              @change="onFileChange"
            />
            <p v-if="evidenceFile" class="mt-1 text-xs text-slate-500">
              Selected: {{ evidenceFile.name }} ({{ bytes(evidenceFile.size) }})
            </p>
          </div>

          <button
            type="submit"
            class="btn btn-primary"
            data-testid="submit-upgrade-btn"
            :disabled="submitting"
          >
            {{ submitting ? 'Submitting request…' : 'Submit upgrade request' }}
          </button>
        </form>
      </template>

      <div v-if="latestRequest" class="space-y-3 border-t border-slate-100 pt-4" data-testid="upgrade-history">
        <h3 class="text-xs font-semibold uppercase tracking-wide text-slate-500">
          Your upgrade requests
        </h3>

        <div
          v-for="req in requests"
          :key="req.id"
          class="rounded-md border border-slate-200 p-3 text-sm"
          :data-request-status="req.status"
        >
          <div class="flex flex-wrap items-center justify-between gap-2">
            <div class="flex items-center gap-2">
              <span
                class="inline-flex items-center rounded-full px-2 py-0.5 text-xs font-semibold capitalize ring-1 ring-inset"
                :class="STATUS_BADGE[req.status] || STATUS_BADGE.pending"
              >
                {{ req.status }}
              </span>
              <span class="font-mono text-xs text-slate-500">#{{ req.id.slice(0, 8) }}</span>
            </div>
            <span class="text-xs text-slate-500">Submitted {{ dateTime(req.created_at) }}</span>
          </div>

          <dl class="mt-2 grid grid-cols-1 gap-1 text-xs text-slate-600 sm:grid-cols-2">
            <div>
              <dt class="inline font-medium text-slate-700">Transaction ref / UTR:</dt>
              <dd class="ml-1 inline font-mono">{{ req.transaction_reference || 'Not provided' }}</dd>
            </div>
            <div v-if="req.reviewed_at">
              <dt class="inline font-medium text-slate-700">Reviewed:</dt>
              <dd class="ml-1 inline">{{ dateTime(req.reviewed_at) }}</dd>
            </div>
          </dl>

          <p
            v-if="req.status === 'rejected' && req.rejection_reason"
            class="mt-2 rounded bg-red-50 px-2.5 py-1.5 text-xs text-red-800"
            data-testid="rejection-reason"
          >
            <strong>Rejection reason:</strong> {{ req.rejection_reason }}
          </p>

          <div v-if="req.has_evidence && req.evidence_url" class="mt-3" data-testid="evidence-preview">
            <p class="mb-1.5 text-xs font-medium text-slate-700">
              Submitted screenshot ({{ req.evidence_filename || 'evidence' }} · {{ bytes(req.evidence_size_bytes) }})
            </p>
            <div class="flex flex-wrap items-start gap-3">
              <img
                v-if="evidenceObjectUrls[req.id]"
                :src="evidenceObjectUrls[req.id]"
                alt="Submitted payment screenshot"
                class="max-h-36 rounded border border-slate-200 bg-slate-50 object-contain"
              />
              <button
                type="button"
                class="link text-xs"
                @click="downloadEvidence(req)"
              >
                Download screenshot
              </button>
            </div>
          </div>
        </div>
      </div>
    </div>
  </AppCard>
</template>

