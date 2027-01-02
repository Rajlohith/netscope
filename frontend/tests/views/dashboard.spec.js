import { Chart } from 'chart.js'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

import { ApiError } from '@/api/errors'
import DashboardView from '@/views/DashboardView.vue'
import { useAuthStore } from '@/stores/auth'

import { dashboard } from '../fixtures'
import { ID, mountAt, settle, text } from '../helpers'

vi.mock('@/api/dashboard', () => ({ dashboardApi: { overview: vi.fn(), compare: vi.fn() } }))
vi.mock('@/api/events', () => ({ eventsApi: { list: vi.fn() } }))
vi.mock('@/api/upgradeRequests', () => ({
  upgradeRequestsApi: { list: vi.fn(), create: vi.fn(), fetchAsset: vi.fn() },
}))
vi.mock('@/api/auth', () => ({ authApi: { me: vi.fn(), login: vi.fn(), register: vi.fn(), validateEmail: vi.fn(), logout: vi.fn() } }))
const { dashboardApi } = await import('@/api/dashboard')
const { eventsApi } = await import('@/api/events')
const { upgradeRequestsApi } = await import('@/api/upgradeRequests')
const { authApi } = await import('@/api/auth')

const stat = (wrapper, label) => wrapper.get(`[data-stat="${label}"]`).text()

const sampleResources = {
  plan: 'free',
  limits: {
    plan: 'free',
    storage_quota_bytes: 500 * 1024 * 1024,
    max_concurrent_analyses: 1,
    memory_limit_bytes: 512 * 1024 * 1024,
    cpu_limit: 0.5,
    priority: 'normal',
  },
  usage: {
    storage_used_bytes: 100 * 1024 * 1024,
    storage_remaining_bytes: 400 * 1024 * 1024,
    active_analyses: 0,
    queued_analyses: 0,
    processing_analyses: 0,
  },
}

beforeEach(() => {
  vi.clearAllMocks()
  eventsApi.list.mockResolvedValue({ items: [], limit: 50, total: 0 })
  upgradeRequestsApi.fetchAsset.mockResolvedValue(new Blob(['img'], { type: 'image/png' }))
  URL.createObjectURL = vi.fn((blob) => `blob:netscope-${blob.type}`)
  URL.revokeObjectURL = vi.fn()
  upgradeRequestsApi.list.mockResolvedValue({
    items: [],
    payment_info: {
      upi_id: 'netscope-demo@upi',
      price_label: 'INR 299 / month',
      instructions: 'Pay via UPI and upload your receipt.',
      has_qr_image: true,
      qr_url: '/api/v1/upgrade-requests/payment-info/qr',
      max_evidence_bytes: 5 * 1024 * 1024,
      allowed_extensions: ['.png', '.jpg', '.jpeg'],
      allowed_mime_types: ['image/png', 'image/jpeg'],
    },
  })
  authApi.me.mockResolvedValue({ user: { id: '1', email: 'alice@example.com' }, resources: sampleResources })
})
afterEach(() => vi.useRealTimers())

describe('DashboardView', () => {
  it('shows a loading state, then the KPI cards', async () => {
    let finish
    dashboardApi.overview.mockReturnValue(new Promise((resolve) => (finish = resolve)))
    const { wrapper } = await mountAt(DashboardView, '/dashboard')
    expect(wrapper.find('[data-state="loading"]').exists()).toBe(true)
    finish(dashboard())
    await settle()
    expect(wrapper.find('[data-state="loading"]').exists()).toBe(false)
    expect(stat(wrapper, 'Total captures')).toBe('2')
    expect(stat(wrapper, 'Packets analysed')).toBe('18')
    expect(stat(wrapper, 'Data processed')).toBe('1.23 KB')
    expect(stat(wrapper, 'Unique IPs')).toBe('6')
    expect(stat(wrapper, 'Flows')).toBe('5')
  })

  it('shows status counts and recent sessions that link to the capture', async () => {
    dashboardApi.overview.mockResolvedValue(dashboard({ status_counts: { completed: 2, processing: 0, pending: 0, uploaded: 1, failed: 3 } }))
    const { wrapper } = await mountAt(DashboardView, '/dashboard')
    expect(wrapper.get('[data-status-count="failed"]').text()).toContain('3')
    expect(wrapper.get('[data-status-count="uploaded"]').text()).toContain('1')
    const rows = wrapper.findAll('tbody tr')
    expect(rows).toHaveLength(2)
    const link = rows[0].get('a')
    expect(link.text()).toBe('full.pcap')
    expect(link.attributes('href')).toBe(`/captures/${ID}`)
    expect(rows[0].text()).toContain('1.07 KB')
  })

  it('draws a bar chart of bytes per capture and a protocol doughnut', async () => {
    dashboardApi.overview.mockResolvedValue(dashboard())
    const { wrapper } = await mountAt(DashboardView, '/dashboard')
    expect(Chart.instances.map((c) => c.config.type).sort()).toEqual(['bar', 'doughnut'])
    const bar = Chart.instances.find((c) => c.config.type === 'bar')
    expect(bar.config.data.labels).toEqual(['full.pcap', 'head.pcap'])
    expect(bar.config.data.datasets[0].data).toEqual([1070, 162])
    const doughnut = Chart.instances.find((c) => c.config.type === 'doughnut')
    expect(doughnut.config.data.labels).toEqual(['TCP', 'UDP'])
    expect(doughnut.config.data.datasets[0].data).toEqual([9, 2])
    // charts are exposed to assistive technology
    expect(wrapper.findAll('canvas[role="img"]').every((c) => c.attributes('aria-label'))).toBe(true)
    wrapper.unmount()
    expect(Chart.instances.every((c) => c.destroyed)).toBe(true) // no leaked charts
  })

  it('invites the user to upload when there are no captures', async () => {
    dashboardApi.overview.mockResolvedValue(
      dashboard({ totals: { captures: 0, packets: 0, bytes: 0, unique_ips: 0, flows: 0 }, recent_sessions: [], recent_traffic: [] }),
    )
    const { wrapper } = await mountAt(DashboardView, '/dashboard')
    expect(wrapper.get('[data-state="empty"]').text()).toContain('No captures yet')
    expect(wrapper.get('a.btn').attributes('href')).toBe('/captures')
    expect(Chart.instances).toHaveLength(0)
  })

  it('explains when captures exist but none is analysed yet', async () => {
    dashboardApi.overview.mockResolvedValue(
      dashboard({
        totals: { captures: 1, packets: 0, bytes: 0, unique_ips: 0, flows: 0 },
        status_counts: { completed: 0, processing: 0, pending: 0, uploaded: 1, failed: 0 },
        recent_traffic: [], protocols: { transport: [], application: [] },
      }),
    )
    const { wrapper } = await mountAt(DashboardView, '/dashboard')
    expect(text(wrapper)).toContain('None of your captures has been analysed yet')
    expect(text(wrapper)).toContain('No completed analyses yet.')
    expect(text(wrapper)).toContain('No protocol data yet.')
  })

  it('shows an error with a working retry', async () => {
    dashboardApi.overview.mockRejectedValueOnce(new ApiError({ message: 'The server ran into a problem. Please try again.', status: 500 }))
    dashboardApi.overview.mockResolvedValueOnce(dashboard())
    const { wrapper } = await mountAt(DashboardView, '/dashboard')
    expect(wrapper.get('[role="alert"]').text()).toContain('ran into a problem')
    await wrapper.get('[data-state="error"] button').trigger('click')
    await settle()
    expect(stat(wrapper, 'Total captures')).toBe('2')
  })

  it('refreshes by itself while analyses are running, and stops when they finish', async () => {
    vi.useFakeTimers()
    const running = dashboard({ in_progress: 1, status_counts: { completed: 1, processing: 1, pending: 0, uploaded: 0, failed: 0 } })
    dashboardApi.overview.mockResolvedValueOnce(running).mockResolvedValue(dashboard())
    const { wrapper } = await mountAt(DashboardView, '/dashboard')
    expect(text(wrapper)).toContain('1 analysis job in progress')
    expect(dashboardApi.overview).toHaveBeenCalledTimes(1)

    await vi.advanceTimersByTimeAsync(2600)
    expect(dashboardApi.overview).toHaveBeenCalledTimes(2)
    expect(text(wrapper)).not.toContain('analysis job')

    await vi.advanceTimersByTimeAsync(10_000)
    expect(dashboardApi.overview).toHaveBeenCalledTimes(2) // idle: no more polling
  })

  it('keeps the numbers on screen if a background refresh fails', async () => {
    vi.useFakeTimers()
    dashboardApi.overview.mockResolvedValueOnce(dashboard({ in_progress: 1 })).mockRejectedValue(new ApiError({ message: 'down', kind: 'network' }))
    const { wrapper } = await mountAt(DashboardView, '/dashboard')
    await vi.advanceTimersByTimeAsync(2600)
    expect(stat(wrapper, 'Total captures')).toBe('2')
    expect(wrapper.find('[data-state="error"]').exists()).toBe(false)
  })

  it('displays the resource panel and live activity terminal with Clear Display', async () => {
    dashboardApi.overview.mockResolvedValue(dashboard())
    eventsApi.list.mockResolvedValue({
      items: [
        {
          id: 'evt-1',
          event_type: 'auth.login',
          level: 'info',
          message: 'User logged in (plan: free)',
          created_at: '2026-12-28T17:00:00.123000+00:00',
        },
        {
          id: 'evt-2',
          event_type: 'analysis.completed',
          level: 'success',
          message: 'Analysis completed (abcd1234, 42 packets)',
          created_at: '2026-12-28T17:00:02.456000+00:00',
        },
      ],
      limit: 50,
      total: 2,
    })

    const { wrapper } = await mountAt(DashboardView, '/dashboard')
    await settle()

    expect(useAuthStore().resources.plan).toBe('free')
    expect(wrapper.get('[data-testid="plan-badge"]').text()).toBe('Free plan')
    expect(wrapper.get('[data-testid="storage-usage"]').text()).toContain('100 MB / 500 MB')
    expect(wrapper.get('[data-testid="active-analyses"]').text()).toBe('0 / 1')
    expect(wrapper.get('[data-testid="queued-analyses"]').text()).toContain('0 queued')
    expect(wrapper.get('[data-testid="compute-limits"]').text()).toContain('0.5 CPU')
    expect(wrapper.get('[data-testid="compute-limits"]').text()).toContain('512 MiB')

    expect(wrapper.get('[data-testid="activity-terminal"]').text()).toContain('User logged in')
    expect(wrapper.get('[data-testid="activity-terminal"]').text()).toContain('Analysis completed')
    expect(wrapper.get('[data-testid="terminal-count"]').text()).toBe('2 events')

    await wrapper.get('[data-testid="terminal-clear-btn"]').trigger('click')
    expect(wrapper.find('[data-testid="terminal-empty"]').exists()).toBe(true)
    expect(wrapper.get('[data-testid="terminal-count"]').text()).toBe('0 events')
  })

  it('displays UPI payment instructions, submits upgrade request, and shows pending status', async () => {
    dashboardApi.overview.mockResolvedValue(dashboard())
    upgradeRequestsApi.create.mockResolvedValue({
      request: {
        id: '11111111-2222-3333-4444-555555555555',
        requested_plan: 'pro',
        status: 'pending',
        transaction_reference: 'UTR123456',
        has_evidence: true,
        evidence_filename: 'receipt.png',
        evidence_content_type: 'image/png',
        evidence_size_bytes: 2048,
        evidence_url: '/api/v1/upgrade-requests/11111111-2222-3333-4444-555555555555/evidence',
        rejection_reason: null,
        created_at: '2026-12-28T17:10:00+00:00',
        reviewed_at: null,
      },
    })

    const { wrapper } = await mountAt(DashboardView, '/dashboard')
    await settle()

    expect(wrapper.get('[data-testid="upi-id"]').text()).toBe('netscope-demo@upi')
    expect(upgradeRequestsApi.fetchAsset).toHaveBeenCalledWith('/api/v1/upgrade-requests/payment-info/qr')
    expect(wrapper.get('[data-testid="payment-qr"] img').attributes('src')).toBe('blob:netscope-image/png')

    await wrapper.get('#upgrade-utr').setValue('UTR123456')
    await wrapper.get('[data-testid="upgrade-request-form"]').trigger('submit')
    await settle()

    expect(upgradeRequestsApi.create).toHaveBeenCalledTimes(1)
    expect(wrapper.find('[data-testid="upgrade-request-form"]').exists()).toBe(false)
    expect(wrapper.get('[data-request-status="pending"]').text()).toContain('UTR123456')
    expect(upgradeRequestsApi.fetchAsset).toHaveBeenCalledWith(
      '/api/v1/upgrade-requests/11111111-2222-3333-4444-555555555555/evidence',
    )
    expect(wrapper.get('[data-testid="evidence-preview"] img').attributes('src')).toBe(
      'blob:netscope-image/png',
    )
  })
})
