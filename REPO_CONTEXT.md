# NetScope — Repository Context (`REPO_CONTEXT.md`)

## 1. Project Overview

NetScope is a multi-user web platform for offline analysis of uploaded packet capture files (`.pcap`, `.pcapng`, `.cap`). Authenticated users upload captures through a Vue 3 SPA; a Celery worker validates and dissects packets in a single Scapy streaming pass, reconstructs bidirectional flows, computes traditional traffic statistics, and executes Phase 4 rule-based network intelligence (TCP connection outcomes, DNS transaction matching, reset attribution, top talkers, direction classification, loss indicators, receive-window scaling, and heuristic anomaly rules). All outputs are persisted in PostgreSQL so browsing, filtering, comparison, CSV export, and PDF reporting operate as database reads rather than recomputing from disk. Target users are network engineers, SREs, and security analysts who need repeatable, isolated, queryable packet-capture analysis without desktop-only tooling. Live interface sniffing is explicitly unsupported.

| Layer | Technologies & Constraints |
|---|---|
| Backend runtime | Python `>=3.12.16` (`.python-version`: `3.12.16`), managed with `uv` (`uv_build`) |
| Web & Auth | Flask `>=3.1`, Flask-Login `>=0.6`, Flask-WTF `>=1.2` (CSRF), Gunicorn `>=22.0` |
| Data & ORM | PostgreSQL (`postgres:16-alpine` in Docker/K8s; SQLite in tests), SQLAlchemy `>=2.0`, Flask-SQLAlchemy `>=3.1`, `psycopg[binary]>=3.2`, Alembic via Flask-Migrate `>=4.0` |
| Async Queue | Celery `>=5.4`, `redis>=5.0` client targeting Valkey (`valkey/valkey:8-alpine`) |
| Analysis & Export | Scapy `>=2.8.0`, Pandas `>=2.2`, Pydantic `>=2.7`, ReportLab `>=4.2` |
| Frontend | Vue `^3.5.13`, Vue Router `^4.5.0`, Pinia `^3.0.1`, Vite `^7.0.0`, Tailwind CSS `3.4.17`, Chart.js `4.4.7`, Axios `^1.7.9`, Node `^20.19.0 \|\| >=22.12.0` |
| Testing | `pytest>=9.2.0`, `playwright>=1.45` (optional e2e), Vitest `^5.1.1` + `@vue/test-utils` + `jsdom`, Python `unittest` (`demo/tests/`) |
| Infra & Ops | Multi-stage `Dockerfile`, `compose.yaml`, Kubernetes (`k8s/`), Ansible (`ansible/`), Helm `kube-prometheus-stack` `96.2.1` (`monitoring/`), Locust (`load-testing/`), GitHub Actions (`.github/workflows/ci-cd.yml`) |

---

## 2. Directory & File Map

```text
netscope/
├── pyproject.toml                   # Python deps, uv_build config (module-root=backend), pytest config
├── .python-version                  # Pins Python 3.12.16
├── .env.example                     # Environment variable template (not auto-loaded by Python)
├── Dockerfile                       # 3-stage build: frontend-build -> python-build -> non-root runtime
├── compose.yaml                     # Local stack: db, redis (valkey), migrate, web, worker
├── demo.sh                          # One-command Minikube autoscaling demo orchestrator
├── .github/workflows/ci-cd.yml      # CI/CD: backend, frontend, docker image, minikube deploy-test, GHCR publish
├── backend/
│   ├── wsgi.py                      # Exports Flask `app` and Celery `celery_app`
│   ├── app/
│   │   ├── __init__.py              # create_app() factory, startup validation, SQLite FK pragma, security headers
│   │   ├── config.py                # Config, DevelopmentConfig, TestingConfig, ProductionConfig
│   │   ├── extensions.py            # Singleton db, migrate, login_manager, csrf
│   │   ├── celery_app.py            # Binds Celery FlaskTask subclass to Flask app context
│   │   ├── api/                     # REST blueprints mounted under /api/v1
│   │   │   ├── __init__.py          # register_api(), api_error() JSON envelope, 401/HTTP error handlers
│   │   │   ├── health.py            # GET /health
│   │   │   ├── auth.py              # CSRF, register, login, logout, me
│   │   │   ├── captures.py          # Upload, list, detail, status, analyze, delete
│   │   │   ├── analysis.py          # Summary, protocols, performance, packets, flows
│   │   │   ├── advanced.py          # Phase 4 TCP, DNS, traffic, anomalies endpoints
│   │   │   ├── dashboard.py         # Cross-capture dashboard & capture comparison
│   │   │   └── reports.py           # On-demand CSV (15 kinds) and PDF streaming exports
│   │   ├── models/                  # Pydantic domain models (Capture, CaptureFormat, CaptureStatus, Packet)
│   │   ├── schemas/packet.py        # Minimal unused PacketFilter stub
│   │   ├── orm/                     # SQLAlchemy 2.0 tables (users, captures, analysis, advanced)
│   │   ├── services/
│   │   │   ├── auth_service.py      # Registration, Werkzeug hashing, timing-safe auth, user loader
│   │   │   ├── capture_reader.py    # Magic-byte detection, seek-based framing validation, Scapy iterator
│   │   │   ├── capture_storage.py   # Streaming 1 MiB chunk upload, SHA-256, safe path resolution/deletion
│   │   │   ├── capture_service.py   # Lifecycle orchestration, owner scoping, atomic job queueing
│   │   │   ├── packet_extractor.py  # Scapy frame -> ExtractedPacket (handles IPv6 ext hdrs, malformed tagging)
│   │   │   ├── protocol_detector.py # Pure-bytes signature/port app detection (TLS SNI, SSH, QUIC, etc.)
│   │   │   ├── flow_tracker.py      # Bidirectional 5-tuple flows, exact retx detection, SYN RTT, jitter
│   │   │   ├── traffic_stats.py     # Protocol/size/throughput/time-series aggregation (Pandas)
│   │   │   ├── analysis_pipeline.py # Single-pass loop wiring reader -> extractor -> trackers -> DB
│   │   │   ├── analysis_queries.py  # PacketFilters/FlowFilters parsing and SQLAlchemy query builders
│   │   │   ├── advanced_persistence.py # Batched persistence for Phase 4 tables & document
│   │   │   ├── advanced_queries.py  # Phase 4 filter parsing, SQL queries, dynamic talkers/direction
│   │   │   ├── dashboard_service.py # Pooled cross-capture KPIs and side-by-side capture comparison
│   │   │   ├── export_service.py    # Keyset-paginated CSV (formula-safe) and ReportLab PDF generation
│   │   │   └── analytics/           # Phase 4 pure-Python trackers
│   │   │       ├── engine.py        # AdvancedAnalyzer orchestrator, SCHEMA_VERSION=1, DEFINITIONS, LIMITATIONS
│   │   │       ├── common.py        # PacketView, seq_diff, percentile, distribution, histogram, SEVERITY_ORDER
│   │   │       ├── tcp_connections.py # Handshake state machine, timing, termination, RST tracking
│   │   │       ├── tcp_diagnostics.py # Loss indicators (retx, dupack, gap, OOO, overlap) & window analysis
│   │   │       ├── dns_analytics.py # Query/response matching, retries, RCODEs, inferred timeouts
│   │   │       ├── traffic_intel.py # Per-IP / per-pair totals, top talkers, CIDR direction classification
│   │   │       └── anomalies.py     # 16 threshold rules, AnomalyThresholds, ProtocolPortObserver
│   │   ├── web/spa.py               # Serves frontend/dist with history fallback, immutable /assets, strict CSP
│   │   └── workers/tasks.py         # Celery task `netscope.analyze_capture`
│   ├── migrations/                  # Alembic config, env.py, 3 sequential schema revisions
│   └── tests/                       # pytest unit & API tests (SQLite, eager Celery, CSRF disabled)
├── frontend/
│   ├── package.json                 # Vue/Vite/Vitest scripts and dependencies
│   ├── vite.config.js               # Dev/preview /api proxy (changeOrigin: false), build outDir=dist, Vitest config
│   ├── tailwind.config.js           # Tailwind CSS config
│   ├── .env.example                 # Optional VITE_DEV_PROXY_TARGET, VITE_API_BASE_URL
│   └── src/
│       ├── main.js                  # Bootstraps Vue, Pinia, Router, and global 401 handler
│       ├── router/index.js          # History-mode routes, UUID constraint, auth/guest navigation guards
│       ├── api/                     # Axios singleton (CSRF cache/retry, ApiError) + per-domain modules
│       ├── stores/                  # Pinia stores: auth, captures, dashboard, captureDetail, analytics, session
│       ├── composables/             # useAsyncData, useBackendStatus, useCaptureUpload, useComparison, etc.
│       ├── layouts/                 # AppLayout.vue, AuthLayout.vue
│       ├── views/                   # 15 route views (auth, dashboard, captures, 8 capture tabs, compare, 404)
│       ├── components/              # common, dashboard, captures, packets, flows, analytics, charts
│       └── utils/                   # analytics.js, charts.js, download.js, format.js, safeNext.js
├── k8s/                             # Minikube manifests: ns, configmap, pvc, postgres, valkey, migration, web, worker, hpa
├── ansible/                         # Playbooks requiring localhost inventory + minikube kubectl context
├── monitoring/                      # kube-prometheus-stack values, Grafana autoscaling dashboard, lifecycle scripts
├── demo/                            # Localhost-only stdlib HTTP control panel (127.0.0.1:8765) + static UI + tests
├── load-testing/locustfile.py       # Locust HttpUser hitting GET /api/v1/health with optional JSON progress file
└── tests/e2e/test_browser.py        # Playwright browser E2E suite (skips without Chromium or frontend/dist)
```

---

## 3. System Architecture & Data Flow

### High-Level Architecture

Single-origin client-server web app paired with an asynchronous worker sharing a database, broker, and POSIX upload filesystem. No CORS headers exist on Flask; in production Gunicorn/Flask serves both `/api/v1/*` and the compiled SPA (`frontend/dist`), while in development Vite proxies `/api` to Flask (`changeOrigin: false`).

```text
+------------------+       same-origin HTTP        +------------------------+
|  Vue 3 SPA       | <---------------------------> |  Flask / Gunicorn      |
|  (Browser)       |   HttpOnly cookie +           |  web: spa.py (CSP)     |
+------------------+   X-CSRFToken header          |  api: /api/v1/*        |
                                                   +----+-------+------+----+
                                                        |       |      |
                          +-----------------------------+       |      +-----------------------+
                          v                                     v                              v
                +------------------+                  +-------------------+          +------------------+
                |   PostgreSQL     |                  |  Shared Uploads   |          |  Valkey (Redis)  |
                |  (Job state &    |                  |  <root>/<uid>/    |          |  Celery broker   |
                |   all results)   |                  |  <cid>.<fmt>      |          |  (no results)    |
                +--------^---------+                  +---------^---------+          +--------+---------+
                         |                                      |                             |
                         |        +-----------------------------+                             |
                         |        |                                                           |
                         |   +----+-------------------+                                       |
                         +---|   Celery Worker        | <-------------------------------------+
                             | netscope.analyze_capture
                             | Single-pass Scapy      |
                             +------------------------+
```

### Primary End-to-End Execution Flow (Upload -> Analyze -> Query)

1. **Auth & CSRF**: SPA probes `GET /api/v1/auth/me`. Before any `POST`/`PUT`/`PATCH`/`DELETE`, `frontend/src/api/client.js` fetches and caches `csrf_token` from `GET /api/v1/auth/csrf` and attaches `X-CSRFToken`. On CSRF rejection it resets and retries once; on session-changing auth routes it resets the token.
2. **Upload & Validation**: `POST /api/v1/captures` -> `capture_service.create_capture()` checks extension (`.pcap`, `.pcapng`, `.cap`), streams 1 MiB chunks to `<UPLOAD_FOLDER>/<owner_id>/.incoming-<hex>` in `capture_storage.save_upload()` enforcing `MAX_UPLOAD_BYTES` (`413` on overflow), computes SHA-256, validates magic bytes + seek-based record/block framing via `capture_reader.validate_capture()`, and atomically `os.replace()`s into `<owner_id>/<capture_id>.<pcap|pcapng>`. Inserts `CaptureRecord(status=UPLOADED)`.
3. **Enqueue**: If `analyze` form flag is truthy (default), `capture_service.queue_analysis()` atomically executes `UPDATE captures SET status='pending', celery_task_id=... WHERE id=... AND status IN ('uploaded','failed')` and calls `analyze_capture.apply_async(args=[str(id)], task_id=..., retry=True, retry_policy={max_retries:2})`. If the broker fails, status flips to `FAILED` and `POST /<id>/analyze` returns `503`.
4. **Worker Claim**: `workers/tasks.py:analyze_capture` atomically updates `status='processing'` only if currently `'pending'` (making duplicate/redelivered tasks safe no-ops) and resolves `storage_path` safely inside `UPLOAD_FOLDER`.
5. **Single-Pass Pipeline** (`services/analysis_pipeline.py:analyze_file`):
   - Calls `clear_results(capture_id)` to wipe any prior rows.
   - Iterates `capture_reader.iter_capture_packets(path)` (raises `AnalysisError` if count > `MAX_PACKETS_PER_CAPTURE`).
   - Per packet: `extract_packet()` -> `FlowTracker.observe()` -> `StatsAccumulator.observe()` -> `AdvancedAnalyzer.observe()` (reusing `flow_id` and `is_retransmission`).
   - Every `PACKET_BATCH_SIZE` packets (default `5000`), bulk-inserts `PacketRecord` rows and updates `captures.packet_count` for live polling progress.
   - Finalizes `FlowRecord` rows (batched), `AnalysisResult` (summary JSON + SQL scalar columns), and calls `persist_advanced()` for all 7 Phase 4 tables.
6. **Completion / Rollback**: `_finish()` updates `status='completed'` (guarded on `status='processing'`). Any exception triggers `_fail()`, which deletes all partial rows via `clear_results(cid)` and records `status='failed'` with path-redacted `error_message` (`public_error_message()`).
7. **Read / Export**: UI polls `GET /captures/<id>/status`, then fetches persisted data via `/summary`, `/protocols`, `/performance`, `/packets`, `/flows`, `/tcp/*`, `/dns/*`, `/traffic/*`, `/anomalies`, `/export/<kind>.csv`, or `/report.pdf`. `traffic/talkers` and `traffic/direction` stream `ip_traffic`/`ip_pairs` (`yield_per=5000`) to rank/classify dynamically per query parameters.

### External Integrations & Internal Boundaries

- **External third-party APIs**: None. No external threat intel, GeoIP, SMTP, OAuth, or cloud storage SDKs exist.
- **Internal boundaries**:
  - `app.services.packet_extractor`, `protocol_detector`, `flow_tracker`, `traffic_stats`, and `app.services.analytics.*` are pure-Python modules free of Flask/SQLAlchemy imports.
  - Ownership isolation is enforced exclusively at the service/API boundary via `capture_service.get_owned_capture(current_user, capture_id)`; non-owned captures always return `404` (never `403`).
  - `demo/` is an isolated local control-panel process that invokes `kubectl`, `locust`, and queries Prometheus HTTP API (`NETSCOPE_PROMETHEUS_URL`) to drive and visualize HPA scaling on Minikube.

---

## 4. Core Domain Models & Data Layer

### Capture Lifecycle State Machine

```text
[*] -> uploaded -> pending -> processing -> completed
          ^           |            |
          |           v            v
          +-------- failed <-------+  (broker failure / analysis error; partial rows wiped)
  (retry from uploaded or failed via POST /captures/<id>/analyze)
```

### Pydantic Domain Models (`backend/app/models/`)

- `capture.py`: `CaptureFormat` (`pcap`, `pcapng`), `CaptureStatus` (`uploaded`, `pending`, `processing`, `completed`, `failed`), `Capture` (UUID `id`, `owner_user_id`, validated non-empty `original_filename`, positive `file_size_bytes`, status, UTC timestamps, `error_message`).
- `packet.py`: `TransportProtocol` (cross-validates IP protocol number vs `_RECOGNIZED_TRANSPORT_PROTOCOLS` name), `Packet` (MAC regex, tz-aware timestamp, `captured_length <= original_length`, `ip_version` consistency against `IPvAnyAddress`).
- `schemas/packet.py`: Unused minimal `PacketFilter` stub (real filter dataclasses live in `analysis_queries.py` and `advanced_queries.py`).

### SQLAlchemy ORM Schema (`backend/app/orm/`)

Every child table references `captures.id` with `ON DELETE CASCADE`; SQLite gets `PRAGMA foreign_keys=ON` via connection event listener in `app/__init__.py`. Enums use `native_enum=False, length=16, create_constraint=False`.

| Table (ORM Class, File) | Primary Key | Key Columns & Purpose | Indexes |
|---|---|---|---|
| `users` (`User`, `orm/user.py`) | `id` (UUID) | `email` (320, unique), `password_hash` (256), `created_at` | `ix_users_email` (unique) |
| `captures` (`CaptureRecord`, `orm/capture.py`) | `id` (UUID) | `owner_id` (FK `users.id`), `original_filename`, `file_format`, `file_size_bytes`, `sha256`, `storage_path` (relative), `status`, timestamps, `error_message`, `celery_task_id`, `packet_count` | `ix_captures_owner_id`, `ix_captures_status` |
| `packets` (`PacketRecord`, `orm/analysis.py`) | `(capture_id, packet_number)` | L2–L4 fields, `tcp_window`, `tcp_window_scale` (added in rev `a4f1c2d9b7e3`), `payload_length`, `flow_id`, `is_retransmission`, `malformed_reason`, `application_metadata` (JSON) | `(capture_id, timestamp\|source_ip\|destination_ip\|protocol\|flow_id)` |
| `flows` (`FlowRecord`, `orm/analysis.py`) | `(capture_id, flow_id)` | Bidirectional 5-tuple endpoints (`a`/`b`), timing, per-dir pkt/byte counts, `retransmissions`, `handshake_rtt_ms`, `jitter_ms` | `(capture_id, bytes_total\|packets_total)` |
| `analysis_results` (`AnalysisResult`, `orm/analysis.py`) | `capture_id` | SQL scalars (`total_packets`, `total_bytes`, `unique_ips`, `flow_count`, `malformed_packets`, `first/last_timestamp`, `duration_seconds`) + `summary` JSON (`protocols`, `performance`, `tcp`, `latency`) | PK only |
| `advanced_analyses` (`AdvancedAnalysis`, `orm/advanced.py`) | `capture_id` | `schema_version` (`1`), `document` JSON (KPIs, distributions, `thresholds`, `definitions`, `limitations`) | PK only |
| `tcp_connections` (`TcpConnectionRecord`, `orm/advanced.py`) | `(capture_id, connection_id)` | `flow_id`, `state` (`established\|incomplete\|refused\|unclassified`), `incomplete_reason`, handshake timings, `termination`, `capture_truncated`, RST counts/evidence JSON, `retransmissions`, `duplicate_acks`, `zero_window_events`, `window` JSON | `(capture_id, state\|duration_seconds\|zero_window_events\|flow_id)` |
| `tcp_indicators` (`TcpIndicatorRecord`, `orm/advanced.py`) | `(capture_id, indicator_id)` | `connection_id`, `flow_id`, `type` (`retransmission\|duplicate_ack\|sequence_gap\|out_of_order\|partial_overlap`), `side` (`a\|b`), `count`, `severity`, `severity_rank`, `confidence`, `evidence` JSON, `detail` JSON | `(capture_id, type\|severity_rank\|connection_id)` |
| `dns_transactions` (`DnsTransactionRecord`, `orm/advanced.py`) | `(capture_id, transaction_id)` | `transport`, client/server IP+port, `dns_id`, `qname`, `qtype`, `questions` JSON (<=8), `query_count`, `latency_ms`, `latency_from_last_query_ms`, `rcode`/`rcode_name`, `truncated`, `status` | `(capture_id, latency_ms\|status\|rcode\|server_ip\|client_ip)` |
| `ip_traffic` (`IpTrafficRecord`, `orm/advanced.py`) | `(capture_id, ip)` | `ip_version`, `sent_packets`, `sent_bytes`, `received_packets`, `received_bytes` | `(capture_id, sent_bytes\|received_bytes)` |
| `ip_pairs` (`IpPairRecord`, `orm/advanced.py`) | `(capture_id, source_ip, destination_ip)` | Directional `packets`, `bytes` (enables re-evaluating direction for any `?local=` CIDR list) | PK only |
| `anomaly_findings` (`AnomalyFindingRecord`, `orm/advanced.py`) | `(capture_id, finding_id)` | `rule`, `name`, `severity`, `severity_rank`, `description`, `reason`, `evidence` JSON, `affected_ips` JSON, `affected_flows` JSON, `packet_refs` JSON, `thresholds` JSON, `note` | `(capture_id, severity_rank\|rule)` |

**Migrations** (`backend/migrations/versions/`): `3ad16f3f764b_users_and_captures.py` -> `6384d2549255_packets_flows_analysis_results.py` -> `a4f1c2d9b7e3_phase4_network_intelligence.py`.

**Caching**: No server-side data cache (Redis/Valkey is strictly the Celery broker). On the frontend, `api/csrf.js` caches the session CSRF token in memory (deduplicating concurrent fetches with a generation counter); Pinia stores hold view state in memory only (`localStorage`/`sessionStorage` are never used for auth or user data).

---

## 5. Key Interfaces, APIs & Entry Points

### Flask REST API (`/api/v1`)

All non-public endpoints require `@login_required` (Flask-Login session cookie); all state-changing routes require `X-CSRFToken`. Every capture route enforces owner scoping (`404` on missing or unowned capture; `409` if capture is not `completed` on analysis/advanced/report routes, or `409` with `reason: "analytics_unavailable"` if Phase 4 rows are absent). Errors use envelope `{"error": {"code", "name", "message", ...}}`.

| Method & Path | Blueprint | Auth / CSRF | Inputs / Query Params | Response / Notes |
|---|---|---|---|---|
| `GET /health` | `health.py` | Public | — | `200 {"status": "healthy"}` (used by K8s probes & Locust) |
| `GET /auth/csrf` | `auth.py` | Public | — | `200 {"csrf_token": "..."}` |
| `POST /auth/register` | `auth.py` | Public / CSRF | JSON `{email, password}` (8–128 chars) | `201 {"user"}`, clears session & logs in; `400`/`409` |
| `POST /auth/login` | `auth.py` | Public / CSRF | JSON `{email, password}` | `200 {"user"}`, clears session; `401` (timing-equalized) |
| `POST /auth/logout` | `auth.py` | Public / CSRF | — | `200 {"status": "logged_out"}` |
| `GET /auth/me` | `auth.py` | Session | — | `200 {"user"}` |
| `POST /captures` | `captures.py` | Session / CSRF | Multipart `file`, optional form `analyze` (`true`) | `201 {"capture"}`; `400`/`413` |
| `GET /captures` | `captures.py` | Session | `page`, `per_page` (<=100, def 20), `status` | `200 {items, page, per_page, total}` |
| `GET /captures/<uuid>` | `captures.py` | Session | — | `200 {"capture"}` |
| `GET /captures/<uuid>/status` | `captures.py` | Session | — | Lightweight polling payload (`id, status, packet_count, processing_*_at, error_message`) |
| `POST /captures/<uuid>/analyze` | `captures.py` | Session / CSRF | — | `202 {"capture"}` from `uploaded\|failed`; `409` conflict; `503` broker down |
| `DELETE /captures/<uuid>` | `captures.py` | Session / CSRF | — | `204` (deletes disk file first, then DB row w/ cascade) |
| `GET /dashboard` | `dashboard.py` | Session | — | Pooled totals, `status_counts`, `in_progress`, `recent_sessions` (8), `recent_traffic` (10), `network_intelligence`, merged `protocols` (last 100 captures) |
| `GET /compare` | `dashboard.py` | Session | `a=<uuid>&b=<uuid>` (distinct) | `200` metrics deltas, protocol comparison, shared/exclusive IP counts & 25-IP sample |
| `GET /captures/<uuid>/summary` | `analysis.py` | Session | — | `{capture, totals, protocols}` |
| `GET /captures/<uuid>/protocols` | `analysis.py` | Session | — | `{protocols: {transport, application}}` |
| `GET /captures/<uuid>/performance` | `analysis.py` | Session | Optional `link_mbps` (>0) | `{performance, utilization, tcp, latency}` |
| `GET /captures/<uuid>/packets` | `analysis.py` | Session | `page`, `per_page` (<=200, def 50), `protocol`, `src_ip`, `dst_ip`, `ip`, `src_port`, `dst_port`, `port`, `flow_id`, `min_length`, `max_length`, `tcp_flags` (`FSRPAUEC`), `malformed`, `retransmission`, `q`, `sort` (`number\|time\|length`), `order` | Paged `PacketRecord` list |
| `GET /captures/<uuid>/packets/<int>` | `analysis.py` | Session | — | `200 {"packet"}` |
| `GET /captures/<uuid>/flows` | `analysis.py` | Session | `page`, `per_page` (<=200, def 25), `protocol`, `application`, `ip`, `port`, `sort` (`bytes\|packets\|duration\|start`), `order` | Paged `FlowRecord` list |
| `GET /captures/<uuid>/flows/<int>` | `analysis.py` | Session | — | `200 {"flow"}` |
| `GET /captures/<uuid>/analytics` | `advanced.py` | Session | — | Full Phase 4 `document` |
| `GET /captures/<uuid>/tcp/summary` | `advanced.py` | Session | — | `{tcp, definitions, limitations}` |
| `GET /captures/<uuid>/tcp/connections` | `advanced.py` | Session | `page`, `per_page` (def 25), `state`, `ip`, `port`, `flow_id`, `termination`, `truncated`, `has_reset`, `zero_window`, `retransmissions`, `sort`, `order` | Paged `TcpConnectionRecord` list |
| `GET /captures/<uuid>/tcp/connections/<int>` | `advanced.py` | Session | — | `{connection (detail=True), indicators}` |
| `GET /captures/<uuid>/tcp/resets` | `advanced.py` | Session | — | `{resets, definitions}` |
| `GET /captures/<uuid>/tcp/indicators` | `advanced.py` | Session | `page`, `per_page`, `type`, `severity`, `connection_id`, `flow_id`, `sort`, `order` | Paged indicators + `summary` + `definitions` |
| `GET /captures/<uuid>/tcp/windows` | `advanced.py` | Session | — | `windows` summary + up to 50 `zero_window_connections` |
| `GET /captures/<uuid>/dns/summary` | `advanced.py` | Session | — | `{dns, definitions}` |
| `GET /captures/<uuid>/dns/transactions` | `advanced.py` | Session | `page`, `per_page`, `status` (incl. `unanswered`), `rcode`, `transport`, `client_ip`, `server_ip`, `q`, `min_latency_ms`, `sort`, `order` | Paged DNS transactions |
| `GET /captures/<uuid>/dns/transactions/<int>` | `advanced.py` | Session | — | `200 {"transaction"}` |
| `GET /captures/<uuid>/traffic/talkers` | `advanced.py` | Session | `by` (`bytes\|packets`), `role` (`source\|destination\|bidirectional`), `limit` (1–100, def 10), `ip_version` (`4\|6`) | Ranked IP talkers (shares sum ~200% for bidirectional) |
| `GET /captures/<uuid>/traffic/direction` | `advanced.py` | Session | `local` (comma-separated CIDRs/IPs, max 64) | `{inbound, outbound, internal, unknown}` |
| `GET /captures/<uuid>/anomalies` | `advanced.py` | Session | `page`, `per_page`, `severity`, `rule`, `ip`, `order` | Paged findings + `summary`, `thresholds`, `definitions` |
| `GET /captures/<uuid>/anomalies/<int>` | `advanced.py` | Session | — | `200 {"finding"}` |
| `GET /captures/<uuid>/export/<kind>.csv` | `reports.py` | Session | Filters matching `<kind>`; `kind` in `BASE_KINDS` (`packets`, `flows`, `protocols`, `performance`, `timeseries`) or `ADVANCED_KINDS` (`tcp-connections`, `tcp-windows`, `tcp-indicators`, `tcp-summary`, `dns-transactions`, `dns-summary`, `top-talkers`, `traffic-direction`, `anomalies`, `analytics-summary`) | Streamed CSV (`Cache-Control: no-store`, formula-injection prefixed `'`) |
| `GET /captures/<uuid>/report.pdf` | `reports.py` | Session | Optional `local` (CIDRs for direction table) | On-demand ReportLab PDF (`Cache-Control: no-store`), top 15 flows & top 15 findings |

### Background Worker, SPA Shell & Demo Control Panel

- **Celery Task** (`backend/app/workers/tasks.py`): `netscope.analyze_capture(capture_id: str) -> None` (entry: `celery -A wsgi:celery_app worker --loglevel=info`).
- **SPA Shell** (`backend/app/web/spa.py`): `GET /` and `GET /<path:path>` serve `frontend/dist` with strict CSP (`script-src 'self'`, `frame-ancestors 'none'`). Missing `/api/*` or asset paths with extensions return `404`; missing `index.html` returns `503`.
- **Demo Control Panel** (`demo/control_panel.py`, `demo/netscope_demo/server.py`, `127.0.0.1:8765` only): `GET /`, `/data`, `/api/state`, `/api/metrics`, `/api/config`; `POST /api/start`, `/api/stop` (enforces `Host`, `Origin`, `Content-Type: application/json`, `MAX_BODY=4096`). CLI flags: `--app-url`, `--port`, `--runtime-dir`, `--locust`, `--locustfile`, `--recover`.

### Frontend Routes (`frontend/src/router/index.js`)

`/login`, `/register` (guest-only); `/` -> `/dashboard`, `/captures`, `/captures/:id(UUID)` with child tabs `""` (overview), `protocols`, `flows`, `packets`, `performance`, `tcp`, `dns`, `traffic`, plus `/compare` (`?a=<id>&b=<id>`), and catch-all `not-found`.

---

## 6. Configuration & Environment

> NetScope reads **real OS environment variables only** (no `python-dotenv`). In Docker Compose, `compose.yaml` injects `.env` via `env_file`.

### Backend Environment Variables (`backend/app/config.py`)

| Variable | Required | Default | Read Location / Purpose |
|---|---|---|---|
| `NETSCOPE_ENV` | No | `development` | `config.py:get_config()` — selects `development\|testing\|production` |
| `NETSCOPE_SECRET_KEY` | Yes (prod) | `dev-only-insecure-key` (dev) / `testing-key` (test) | `config.py`, `app/__init__.py` — startup fails if empty outside dev/test |
| `NETSCOPE_DATABASE_URL` | No | `postgresql+psycopg://netscope:netscope@localhost:5432/netscope` | `config.py` — `SQLALCHEMY_DATABASE_URI` (`sqlite:///:memory:` in test) |
| `NETSCOPE_REDIS_URL` | No | `redis://localhost:6379/0` | `config.py` — `CELERY_BROKER_URL` and `CELERY_RESULT_BACKEND` |
| `NETSCOPE_UPLOAD_FOLDER` | No | `backend/instance/uploads` (`/data/uploads` in Docker) | `config.py` — root for `<owner_id>/<capture_id>.<fmt>` |
| `NETSCOPE_MAX_UPLOAD_BYTES` | No | `209715200` (200 MiB) | `config.py` — `MAX_UPLOAD_BYTES` & Flask `MAX_CONTENT_LENGTH` |
| `NETSCOPE_MAX_PACKETS` | No | `2000000` | `config.py` — `MAX_PACKETS_PER_CAPTURE` enforced in `analyze_file()` |
| `NETSCOPE_PACKET_BATCH_SIZE` | No | `5000` | `config.py` — DB bulk-insert batch & progress-update cadence |
| `NETSCOPE_ANOMALY_THRESHOLDS` | No | `None` (dataclass defaults) | `config.py`, `app/__init__.py` — JSON object overriding `AnomalyThresholds` fields; validated at startup |
| `NETSCOPE_DNS_TIMEOUT_SECONDS` | No | `5.0` | `config.py` — positive float threshold for `unanswered_inferred_timeout` |
| `NETSCOPE_FRONTEND_DIST` | No | `frontend/dist` (`/app/frontend/dist` in Docker) | `config.py` — SPA build directory served by `web/spa.py` |
| `NETSCOPE_COOKIE_SECURE` | No | `true` (`false` in dev/test; **not in `.env.example`**) | `config.py` — set `"false"` only over plain HTTP (e.g. `k8s/configmap.yaml`) |

### Frontend, Demo & Monitoring Variables

| Variable | Default | Read Location / Purpose |
|---|---|---|
| `VITE_DEV_PROXY_TARGET` | `http://127.0.0.1:5000` | `frontend/vite.config.js` — proxy target for `/api` |
| `VITE_API_BASE_URL` | `/api/v1` | `frontend/src/api/config.js` — Axios base URL |
| `NETSCOPE_DEMO_PORT` | `8765` | `demo/control_panel.py`, `demo.sh` |
| `NETSCOPE_DEMO_RUNTIME` | `.demo-runtime` | `demo/control_panel.py`, `demo.sh` — PID & HPA backup dir |
| `NETSCOPE_DEMO_EXIT_GRACE` | `300` | `demo/control_panel.py`, `demo.sh` |
| `NETSCOPE_DEMO_NO_BROWSER` | unset | `demo.sh` — skip opening browser tabs when `1` |
| `NETSCOPE_LOCUST` | `.venv-locust/bin/locust` / `PATH` | `demo/control_panel.py` — Locust binary path |
| `NETSCOPE_LOCUST_PROGRESS_FILE` | unset | `load-testing/locustfile.py`, `demo/netscope_demo/runner.py` |
| `NETSCOPE_KUBECTL` | `kubectl` | `demo/netscope_demo/kube.py` |
| `NETSCOPE_KUBE_CONTEXT` | `minikube` | `demo/netscope_demo/kube.py`, `monitoring/versions.env` |
| `NETSCOPE_PROMETHEUS_URL` | `http://127.0.0.1:9090` | `demo/netscope_demo/metrics.py` |
| `NETSCOPE_MONITORING_SECRETS_DIR` | `${XDG_CONFIG_HOME:-$HOME/.config}/netscope-monitoring` | `monitoring/scripts/common.sh` |

### Build, Test, Run & Deploy Commands

- **Install**: `uv sync` | `npm --prefix frontend ci`
- **Migrate**: `uv run python -m flask --app backend/wsgi db upgrade`
- **Run local**: `uv run python -m flask --app backend/wsgi run` | `uv run python -m celery --workdir backend -A wsgi:celery_app worker --loglevel=info` | `npm --prefix frontend run dev`
- **Build frontend**: `npm --prefix frontend run build` (`preview` serves on `:4173`)
- **Tests**: `uv run pytest -q` (backend + e2e; skips e2e without Chromium/build) | `uv run python -m unittest discover -s demo/tests` | `npm --prefix frontend test` (`test:watch` for watch mode)
- **Lint / Format**: `Unknown / Not found in repo` (no ruff/eslint/prettier config or CI lint step present)
- **Docker**: `docker build -t netscope:local .` | `docker compose up -d` (requires `.env`)
- **K8s / Ansible**: `ansible-playbook ansible/playbooks/prerequisites.yml`, `deploy.yml`, `verify.yml` (from `ansible/`)
- **Monitoring**: `monitoring/scripts/{install,verify,upgrade,grafana-access,remove}.sh`
- **Demo**: `./demo.sh` (or `python3 demo/control_panel.py --app-url <url>` / `--recover`)
- **CI/CD (`.github/workflows/ci-cd.yml`)**: `backend` -> `frontend` -> `image` (`netscope:local` artifact) -> `deploy-test` (Minikube + metrics-server + Ansible + `curl /api/v1/health`) -> `publish` (main push only, pushes `ghcr.io/<repo>:<sha>` and `:latest`).

---

## 7. Conventions, Gotchas & Tech Debt

### Conventions & Testing Setup

- **Error handling**: Backend APIs return `api_error(code, message, name=None, **extra)`. User-safe domain exceptions (`UploadRejected`, `AnalysisError`, `FilterError`, `ValidationError`, `AnalysisConflict`) separate safe public messages from internal logs; `public_error_message()` strips filesystem paths.
- **CSV/PDF hardening**: `export_service.safe_cell()` prefixes `=`, `+`, `-`, `@`, `\t`, `\r` with `'`; PDF escapes user strings with `xml.sax.saxutils.escape`.
- **Single-pass honesty**: Phase 4 never fabricates loss percentages (`packet_loss_percent: None`) and ships `DEFINITIONS` + `LIMITATIONS` inside every `advanced_analyses.document`.
- **Test isolation**: `backend/tests/conftest.py` uses per-test SQLite files (`tmp_path / 'test.db'`), clears `g._login_user` before each request (so multi-client fixtures don't leak cached Flask-Login users), sets `CELERY_ALWAYS_EAGER=True`, and disables CSRF (`WTF_CSRF_ENABLED=False`). Note: CI runs unit/API tests only on SQLite, never PostgreSQL (except the Minikube health smoke test).
- **Frontend patterns**: Filters & pagination persist in URL query params via `useRouteQuery`; no `v-html` usage; 401 triggers `redirectOnUnauthorized()` except on requests opting out with `skipAuthRedirect`.

### Gotchas, Implicit Coupling & Known Gaps

- **`.env.example` footgun**: Contains `NETSCOPE_SECRET_KEY=` (empty). Exporting it unchanged in production overrides the missing-key check with `""` and crashes startup (`RuntimeError: NETSCOPE_SECRET_KEY must be set outside development and testing`).
- **Missing doc referenced by README**: `README.md` lists `docs/phase4-network-intelligence.md`, which does not exist in the repo.
- **PostgreSQL version drift**: `README.md` describes PostgreSQL 18 for local dev, while `compose.yaml` and `k8s/postgres.yaml` pin `postgres:16-alpine`.
- **Vite proxy coupling**: `frontend/vite.config.js` deliberately sets `changeOrigin: false` so Flask-WTF `Host` vs `Referer` checks stay consistent.
- **Unused Celery result backend config**: `config.py` configures `CELERY_RESULT_BACKEND = NETSCOPE_REDIS_URL` even though `task_ignore_result=True` and job state lives exclusively in PostgreSQL.
- **Memory & evidence caps (by design)**:
  - `FlowTracker`: `_SEEN_WINDOW = 1024` segments/direction (re-segmented retransmissions are missed -> lower bound).
  - `tcp_diagnostics.py`: `MAX_GAPS = 32`, `EVIDENCE_CAP = 10`, `MAX_WSCALE = 14`; effective window is `null` unless both SYN and SYN-ACK carried window-scale.
  - `tcp_connections.py`: `RST_EVIDENCE_CAP = 10`.
  - `dns_analytics.py`: `MAX_QUESTIONS = 8`, `_RECENT_DONE = 4096`; DNS over TCP is parsed only if the full message fits in one segment.
  - `anomalies.py`: `SAMPLE = 10` packet refs, 20 affected IPs/flows per finding; `traffic_intel.py`: `MAX_LOCAL_NETWORKS = 64`.
- **Double validation on analysis**: `capture_reader.iter_capture_packets()` re-runs `validate_capture()` (full framing seek pass) even when `save_upload()` already validated the file at upload time.
- **JSON text-matching filter**: `advanced_queries.anomaly_query()` filters `affected_ips` via `A.affected_ips.cast(db.Text).contains(f'"{f.ip}"', autoescape=True)` rather than dialect-specific JSON containment operators (for SQLite/PostgreSQL portability).
- **Frontend Phase 4 UI gap**: No dedicated Vue pages exist for anomaly findings, aggregate loss-indicator lists, or window summaries (accessible via API, CSV, and PDF only; per-connection loss/window details appear inside the TCP connection detail panel).
- **K8s single-node coupling**: `k8s/storage.yaml` requests `ReadWriteOnce` for `uploads-pvc`, shared by both `netscope-web` and `netscope-worker`, preventing multi-node pod scheduling. `k8s/hpa.yaml` scales only `netscope-web` (`1–5` pods, 50% CPU); `netscope-worker` stays at 1 replica with `--concurrency=1`.
- **Ansible live-state guard**: `ansible/playbooks/deploy.yml` enforces `kubectl` context `minikube` (`tasks/check_context.yml`) and dynamically preserves live `netscope-web` replicas (>1) and `NodePort` Service type so re-deploys do not clobber HPA or `demo.sh`.
- **Load test scope**: `load-testing/locustfile.py` only exercises `GET /api/v1/health`, not authenticated upload/analysis paths.
- **Minor dead code / unused imports**: `backend/app/schemas/packet.py` (`PacketFilter` stub), unused `_aware` import in `orm/analysis.py`, unused `AnomalyFindingRecord`/`FlowRecord` imports in `api/reports.py`, and zero `TODO`/`FIXME`/`HACK`/`XXX` comments across `backend/app`, `frontend/src`, `demo/netscope_demo`, and `load-testing/`.
- **Database migrations / live cluster validation**: `monitoring/README.md` notes the Prometheus/Grafana stack was checked statically and against stubbed CLI commands rather than validated live; see `VALIDATION.md` for details.
