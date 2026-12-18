# PulseOps — Product Requirements

| | |
|---|---|
| Status | MVP built (v0.2) |
| Last updated | 2026-12-18 |
| Repository | github.com/nadillananda/PulseOps |

## 1. Problem

Small teams and solo developers run services on one or a few machines, with no budget or need for
a full observability stack (Prometheus, Grafana, Datadog). They find out about problems when users
complain: the disk filled up overnight, a memory leak took the API down, the database ran out of
connections during a traffic bump.

Most of these incidents are **predictable**. They build up over minutes or hours before they hurt.
A tool that watches the trend can warn before the limit is reached.

## 2. Goal

A self-contained monitoring app that runs on the machine it watches, installs with one command,
and **warns before** these incidents happen:

| Incident | Signal | How it is predicted |
|---|---|---|
| CPU overload | `cpu.percent` | Sustained breach, or trend reaching 90 % |
| Memory exhaustion | `mem.percent` | Trend reaching 95 % within 30 min |
| Disk full | `disk.percent` | Trend reaching 95 % within 24 h |
| API latency spike | `api.latency_p95_ms` | p95 jumps far above its own recent normal (anomaly) |
| API latency SLO | `api.latency_p95_ms` | p95 over 1 000 ms |
| API errors | `api.error_percent` | 5xx share over 5 % |
| DB connection limit | `db.connections_percent` | Trend reaching 90 % of `max_connections` within 30 min |
| DB unreachable | `db.unreachable` | Down for 30 s |

### Non-goals (for now)

- Monitoring many hosts from one dashboard (agent/server split).
- Long-term storage. History is kept for 48 h by default.
- Sending alerts by email, Slack or pager. Incidents show in the dashboard only.
- Log search. Access logs are read for latency and errors, not stored.

## 3. Users

| Persona | Needs |
|---|---|
| **Operator** (admin) | Install, configure sources, manage who can sign in, see everything. |
| **Developer / on-call** (viewer) | See health at a glance, understand an incident and when it will hit, without changing settings. |

## 4. Requirements

### 4.1 Data collection

| ID | Requirement | Status |
|---|---|---|
| C1 | Sample CPU, memory, swap, disk, load and network every 5 s (configurable). | Done |
| C2 | Follow an API access log like `tail -F` (rotation, truncation), auto-detect JSON, logfmt and nginx/Apache lines. | Done |
| C3 | Turn requests into p50/p95/p99 latency, throughput, error rate and per-route p95 over a rolling 30 s window. | Done |
| C4 | Sample PostgreSQL or MySQL connection usage (total, running, idle in transaction, waiting on locks, limit). | Done |
| C5 | The DB sampler must be read-only and never block or fail the app when the database is down. | Done |
| C6 | A `--simulate` mode with realistic demo data (memory leak, latency spike, connection surge). | Done |

### 4.2 Prediction and incidents

| ID | Requirement | Status |
|---|---|---|
| P1 | Fit a least-squares trend to recent data and estimate time until a limit is crossed. | Done |
| P2 | Detect sudden spikes against a robust baseline (median + MAD), not a fixed limit. | Done |
| P3 | Open an incident once, update it while it lasts, resolve it when the condition clears. | Done |
| P4 | Ignore stale data (older than 2 min) instead of guessing from it. | Done |
| P5 | Each incident carries severity, source (system / api / database), message, value and ETA. | Done |

### 4.3 Dashboard

| ID | Requirement | Status |
|---|---|---|
| D1 | Overview: overall status, key numbers with sparklines, main charts and active incidents with ETA. | Done |
| D2 | Pages per source (System, API, Database) with charts that show the alert limit. | Done |
| D3 | Live updates over server-sent events, with pause/resume and a visible stale/offline state. | Done |
| D4 | Time range 15 m / 1 h / 6 h / 24 h, remembered between visits. | Done |
| D5 | Incidents list with search and status, severity and source filters, kept in the URL so it can be shared. | Done |
| D6 | Command palette (⌘K / Ctrl K) to jump to a page, an open incident or an API route. | Done |
| D7 | Light and dark themes, collapsible sidebar, works down to phone width. | Done |
| D8 | Keyboard and screen-reader friendly: labels, focus handling, skip link, chart values readable with arrow keys. | Done |
| D9 | Helpful empty states that say how to enable a source. | Done |

### 4.4 Accounts and security

| ID | Requirement | Status |
|---|---|---|
| S1 | Every page and API (except `/api/health`) requires sign-in. | Done |
| S2 | Two roles: admin (manage users) and viewer (read only). Checked on the server. | Done |
| S3 | First admin is created from the command line, so there is no open sign-up page. | Done |
| S4 | Admins create users, change roles, disable, delete and issue one-time reset links. | Done |
| S5 | Passwords hashed with Argon2id; sessions stored server-side; CSRF and origin checks. | Done |
| S6 | Sign-in throttling, generic error messages, no stack traces in responses. | Done |

The full checklist and how each item is met is in [SECURITY.md](SECURITY.md).

## 5. Success measures

- A memory leak or connection surge is flagged **at least 10 minutes** before it reaches its limit
  (checked in simulate mode: the memory incident opens with an ETA around 10 min).
- Time from `pip install` to first chart is **under 2 minutes**.
- The dashboard stays usable on a 375 px wide screen.
- The app itself uses little: one Python process, one SQLite file.

## 6. Architecture

### 6.1 Runtime

```
                 ┌───────────── one Python process (uvicorn) ─────────────┐
 psutil ───────▶ │ SystemSampler   ┐                                       │
 access.log ───▶ │ AccessLogSampler├─▶ Store ──▶ SQLite (data/pulseops.db) │
 Postgres/MySQL▶ │ DatabaseSampler ┘     ▲            │                    │
                 │                       │            ▼                    │
                 │              IncidentEngine ◀── series                  │
                 │                                                         │
                 │ FastAPI: auth ─ REST ─ SSE stream ─ static files        │
                 └──────────────────────────┬──────────────────────────────┘
                                            ▼
                               Browser (vanilla JS, no build step)
```

Background tasks run in the same process: one collector loop per source, the predictor
(every 15 s) and housekeeping (every 10 min: prune old metrics, purge expired sessions).
Blocking work (psutil, DB queries) runs in worker threads so the web server stays responsive.

### 6.2 Code layout

```
pulseops/
├── cli.py              `pulseops run` and `pulseops users …`
├── config.py           Settings from PULSEOPS_* env vars and .env
├── db.py               SQLite connection, schema, migrations, file permissions
├── store.py            Metrics and incidents queries
├── accounts.py         Users, password hashing, sessions, reset tokens
├── forecast.py         Trend fitting and time-to-threshold
├── predictors.py       Alert rules and the incident engine
├── collectors/
│   ├── system.py       psutil sampler
│   ├── access_log.py   Log tailer, parsers, latency aggregator
│   ├── database.py     PostgreSQL / MySQL connection sampler
│   └── simulated.py    Demo data
├── web/
│   ├── app.py          App factory, background jobs, error handlers
│   ├── security.py     Security headers, body limit, origin check, login throttle
│   ├── deps.py         Session and role dependencies
│   ├── schemas.py      Request bodies (strict validation)
│   └── routes/         auth, users, metrics, incidents, pages
└── static/
    ├── index.html, login.html, reset.html
    ├── css/app.css     Design tokens (dark + light) and all components
    └── js/
        ├── app.js          Shell, router, command palette
        ├── components.js   Shared UI: search box, chips, cards, tiles, table, modal, toast, fields
        ├── chart.js        Canvas line chart and sparkline
        ├── live.js         SSE stream and chart history cache
        ├── api.js, dom.js, icons.js, theme.js, auth.js
        └── views/          One file per page
```

**Rules that keep it tidy**

- Collectors only produce `{metric: value}`; they know nothing about storage or alerts.
- The predictor reads from the store and writes incidents; it knows nothing about the web.
- The web layer only reads; every write goes through `Store` or `Accounts`.
- Every page is built from the same components, so search, filters, cards and empty states look
  and behave the same everywhere.

### 6.3 Data model (SQLite)

| Table | Purpose |
|---|---|
| `metrics(ts, name, value)` | Time series, pruned after `retention_hours` |
| `incidents` | kind, source, severity, title, message, eta, value, created/updated/resolved |
| `users` | username, Argon2 hash, role, active flag, last sign-in |
| `sessions` | sha256 of the session token, CSRF token, created / last seen / expiry |
| `reset_tokens` | sha256 of the token, user, expiry, used flag |

## 7. Future work

- Notifications (webhook, email, Slack) when an incident opens.
- Rule thresholds editable from the dashboard.
- Remote agents reporting to one server.
- Redis and HTTP health-check samplers.
- Export (CSV) of a chart's data.
