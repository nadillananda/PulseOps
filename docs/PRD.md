# PulseOps — Product Requirements

| | |
|---|---|
| Status | v0.5 built: app attribution (5), cleanup (5b), CSV export (5c), health checks and Redis (5d), notifications (5e), alert rules (5f), disk folders (5g), remote agents (5h) |
| Last updated | 2026-12-23 |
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
**warns before** these incidents happen, and **names the app that is causing them**:

| Incident | Signal | How it is predicted |
|---|---|---|
| CPU overload | `cpu.percent` | Sustained breach, or trend reaching 90 % |
| Memory exhaustion | `mem.percent` (macOS: `mem.pressure`) | Trend reaching 95 % within 30 min. macOS keeps memory ~80 % used on purpose and compresses instead, so there it follows the kernel's memory pressure: critical level = incident; warning level with free memory trending to ~10 % within 30 min = prediction |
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
- Acting on processes (kill, restart, limit). PulseOps never touches processes.
- Deleting files. The one thing PulseOps changes is moving files an admin picks into the Trash
  (section 5b); it never deletes anything itself.

## 3. Users

| Persona | Needs |
|---|---|
| **Operator** (admin) | Install, configure sources, manage who can sign in, see everything. |
| **Developer / on-call** (viewer) | See health at a glance, understand an incident, when it will hit and **which app is behind it**, without changing settings. |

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

## 5. Feature: which app is causing it (v0.3)

### 5.1 Why

Today a memory incident says *"memory will reach 95 % in ~10 min"*, but not **why**. The first thing
anyone does next is open Activity Monitor or `top` to find the culprit, and by then the leak may have
crashed something. PulseOps already watches the machine, so it should answer the next question too:
**which apps are using the memory, and which one is growing**.

### 5.2 User stories

- *As on-call*, when a memory exhaustion incident opens, I see the app most likely behind it and how
  much of the rise it caused, without leaving the incident.
- *As on-call*, I can open a list of **all apps** using memory, sorted by size or by how fast they grow,
  and search it.
- *As an operator*, I can tell a real leak (steady growth) from an app that is just big (Chrome, Docker).
- *As an operator*, after the leaking process has exited or restarted, the incident still shows who it was.

### 5.3 Requirements

Priority: **Must** for v0.3, **Should** if time allows, **Could** later.

| ID | Requirement | Priority |
|---|---|---|
| A1 | Sample every running process every 15 s (`PULSEOPS_PROCESS_INTERVAL`): name, executable, resident memory (RSS), CPU %, process count, start time. | Must · Done |
| A2 | Group processes into **apps** (rules in 5.4), so "Google Chrome" is one row, not 40 helper processes. | Must · Done |
| A3 | For each app, compute memory (MB and % of RAM), CPU %, and **growth** (MB/min over the last 15 min). | Must · Done |
| A4 | Mark an app **Growing** when it keeps rising (rules in 5.5). This is the leak signal. | Must · Done |
| A5 | When a *memory exhaustion* incident opens or updates, attach its **likely causes**: the top 5 apps by share of the memory rise, saved with the incident. | Must · Done |
| A6 | New **Apps** page listing all apps (5.6), with search, sort and filter chips. | Must · Done |
| A7 | The incident card shows the top cause in one line; the expanded incident lists all 5 with their share. | Must · Done |
| A8 | Memory not explained by any visible app is shown as one **System & other** row, never hidden. | Must · Done |
| A9 | Works without root/admin rights. Processes that can't be read are counted and the page says so. | Must · Done |
| A10 | Simulate mode includes fake apps, one of them leaking, so the feature can be demoed and tested. | Must · Done |
| A11 | The same attribution for *CPU overload* (top apps by CPU over the last 5 min). | Should · Done |
| A12 | The same for *DB connection limit*: connections grouped by `application_name`, user and client host (PostgreSQL `pg_stat_activity`, MySQL `processlist`). | Should · Done |
| A13 | Per-app history chart and the list of its processes (pid, name, memory) when a row is opened. | Should · Done |
| A14 | Overview banner names the cause: *"Memory exhaustion in ~10 min — mostly node api-server"*. | Should · Done |
| A15 | Apps are searchable in the ⌘K command palette. | Could · Done |
| A16 | A separate *app leak* incident when one app grows fast even though total memory is still far from the limit. | Could · Done |

### 5.4 Grouping processes into apps

Applied in this order; the first rule that matches wins.

1. **macOS app bundle**: if the executable path contains `/<Name>.app/`, the app is the *outermost*
   bundle name. `Google Chrome Helper (Renderer)` inside `Google Chrome.app` becomes **Google Chrome**.
   Exception: when the executable is itself an interpreter, rule 3 applies instead. macOS ships Python
   inside `Python.app` (and inside `Xcode.app`), so otherwise every Python script would be "Xcode".
2. **Linux service**: if the process belongs to a systemd unit (`/proc/<pid>/cgroup`), use the unit,
   e.g. **nginx.service**.
3. **Interpreters** (`python`, `node`, `java`, `ruby`, `php`, `dotnet`): name plus the script or
   jar file name, e.g. **node api-server.js**, **python worker.py**. Only the *file name* of the first
   non-option argument is used; the rest of the command line is never read into storage (it can
   contain passwords and tokens).
4. **Otherwise** the process name, e.g. **postgres**, **Docker**.

Names are cleaned (control characters removed, cut to 80 characters) because any program can choose
its own name.

### 5.5 How growth and causes are measured

- **Memory per app** = sum of RSS of its processes. RSS counts shared memory once per process, so
  totals can exceed real usage; the page says so in a hint. (USS is more exact but slow and needs
  extra permissions.) On macOS the physical footprint is used instead (`proc_pid_rusage`, no root
  needed): under memory pressure macOS compresses pages and RSS leaves them out, so a leaking app
  measured 38 MB of RSS while holding 380 MB. The footprint is Activity Monitor's "Memory" figure.
- **Growth** = slope of the app's memory over the last 15 min (the existing `forecast.linear_fit`),
  in MB/min. Shown once there are 5 min of history; shorter spans give misleading slopes.
- **Growing** when all are true for 10 min or more: growth ≥ 5 MB/min, at least 70 % of
  intervals went up, and the app didn't restart (if its oldest process is newer than the window,
  the trend starts again). A fast leak (≥ 50 MB/min) needs only 3 min, otherwise acceptance
  criterion 2 (2 GB in 5 min) could never be met.
- **Share of the rise** for an incident = the app's memory increase over the incident's window
  (30 min) ÷ the increase in total used memory. The increase is measured from the window's lowest
  point, so a window that starts during an earlier surge or before a restart doesn't hide the rise. Apps that shrank count as 0. If the visible apps
  explain under 50 % of the rise, the card says *"cause unclear: most of the rise is System & other"*
  rather than blaming the biggest app.
- **CPU per app** = sum of its processes' CPU %, scaled to the whole machine (0–100 %).
- **App leak incident** (A16): an app is Growing and adds at least 10 % of RAM per hour, while no
  memory exhaustion incident is open (that one already names the app). One warning per app,
  titled *"Memory leak in <app>"*, with the time until that app alone would take memory to 95 %.
  It resolves when the app stops growing.

### 5.6 Apps page (design)

Built only from existing shared components (search box, chips, stat tiles, data table, card, badge,
empty state), same look as the other pages. Added to the sidebar under **Monitor**, after System.

```
Apps                                                     Memory | CPU | Growing   [Search apps…]
Which apps use this machine's memory and CPU, and which ones are growing.

┌ Memory used ┐ ┌ Biggest app   ┐ ┌ Fastest growing     ┐ ┌ System & other ┐
│ 12.4 GB 78% │ │ Google Chrome │ │ node api-server.js  │ │ 2.1 GB         │
│ ~~~~~~~~~~  │ │ 2.3 GB        │ │ +38 MB/min  ▲       │ │ not per app    │
└─────────────┘ └───────────────┘ └─────────────────────┘ └────────────────┘

 App                     Procs   Memory ▼            Growth (15 min)      CPU    Last 30 min
 node api-server.js        1     3.1 GB  ████▌  19%  +38 MB/min  GROWING  4.0%   ▁▂▃▄▅▆▇
 Google Chrome            41     2.3 GB  ███    14%  +0.4 MB/min          6.2%   ▅▅▅▆▅▅▅
 Docker                    6     1.9 GB  ██▌    12%  –                    1.1%   ▄▄▄▄▄▄▄
 postgres                 12     0.8 GB  █       5%  +0.1 MB/min          0.7%   ▂▂▂▂▂▂▂
 …
 System & other            –     2.1 GB  ██▊    13%
```

- Sorting: Memory (default), CPU, Growth; chips mirror the sort, and **Growing** filters to growing
  apps only. Search, sort and filter are kept in the URL like the Incidents page.
- A row opens its details (A13): memory chart for the selected time range and the process list.
- Growing badge uses the warning colour plus the word *Growing*, never colour alone.
- If some processes couldn't be read: an info alert *"18 processes belong to other users and aren't
  included."*
- With `--no-collect`, the page shows the same empty state as System.

Incident card for memory exhaustion (A7):

```
CRITICAL  Memory exhaustion                                      Opened 4 min ago
mem.percent is 79 % and rising 1.8 %/min; projected to reach 95 % in ~9 min.
Likely cause: node api-server.js  +1.1 GB in 30 min · 86 % of the rise
[System] [Predicted in ~9 min] [#12]
```

Expanded, it adds a **Likely causes** list (top 5: app, increase, share bar) and a *View all apps*
link to `#/apps?sort=growth`.

### 5.7 API

| Endpoint | Returns |
|---|---|
| `GET /api/apps?sort=memory\|cpu\|growth&growing=1&q=&limit=` | `{ts, total_mb, used_mb, other_mb, unreadable, items: [{app, processes, rss_mb, mem_percent, cpu_percent, growth_mb_per_min, growing, started_ts}]}`; `limit` 1–200, `q` up to 100 characters |
| `GET /api/apps/series?app=&minutes=` | Memory and CPU history of one app |
| `GET /api/apps/processes?app=` | `[{pid, name, rss_mb, cpu_percent, started_ts}]` for one app (no command lines) |
| `GET /api/incidents/{id}` | The incident plus `causes: [{app, metric, increase, share}]` |
| SSE `/api/stream` | Adds `apps_top`: top 5 apps by memory and any growing app, every sample |

All behind sign-in, same validation rules as today. Process owner (OS user) is included only for
admins.

### 5.8 Storage

| Table | Purpose |
|---|---|
| `app_samples(ts, app, processes, rss_mb, cpu_percent, started_ts)` | Per-app history. Per sample only the top 25 by memory, top 10 by CPU and any growing app are stored, to keep the file small. Kept 24 h. |
| `incident_causes(incident_id, rank, app, metric, increase, share, captured_ts)` | Snapshot of likely causes, kept as long as the incident, so the answer survives the process exiting. |

### 5.9 Performance and privacy

- A full process scan must take under 200 ms with 500 processes and keep PulseOps under 2 % CPU on
  average. If a scan is still running when the next is due, the next one is skipped.
- Stored per process: name, executable file name, numbers. **Never** stored or shown: full command
  lines, environment variables, open files, network connections.
- Read-only: no kill, signal or priority change, in the UI or the API.

### 5.10 Acceptance criteria

1. In `--simulate` mode, the memory incident's likely cause is the leaking fake app with a share of
   at least 80 %, and the Apps page marks it Growing.
2. On a real Mac or Linux machine, running a test script that allocates 2 GB over 5 minutes makes it
   appear as Growing within 5 minutes and as the top likely cause of the resulting memory incident.
3. Chrome (or any multi-process app) appears as one row with the right process count.
4. After the leaking process is stopped, the resolved incident still lists it as the cause.
5. Running as a normal user works; unreadable processes are counted, not silently dropped.
6. A process named `<script>alert(1)</script>` is displayed as plain text.
7. The Apps page works at 375 px width, in light and dark themes, and with the keyboard only.
8. Tests cover grouping rules, growth/Growing rules, share calculation, the "cause unclear" case and
   the API validation.

**Results (checked 2026-12-22 on an 8 GB Apple-silicon Mac, macOS, normal user account)**

| # | Result | What was seen |
|---|---|---|
| 1 | Pass | Demo: memory incident's likely cause `node api-server.js`, 90 % of the rise; Apps marks it Growing. |
| 2 | Pass | `scripts/leak.py` (2 GB over 5 min) marked Growing after 200 s. The "Memory leak in python leak.py" incident opened at 200–220 s naming it as likely cause (95 % of the rise). Memory exhaustion itself did not open: macOS compressed other apps and pressure stayed at warning (~35 % free), so on this Mac the leak warning (A16) is the incident that fires. |
| 3 | Pass | Google Chrome: one row, 34 processes, same as `ps`. |
| 4 | Pass | After the leak was stopped and the incident resolved, it still lists `python leak.py` as its cause. |
| 5 | Pass | 238 processes reported as unreadable = the 238 processes owned by other users. |
| 6 | Pass | A running `python "<img src=x onerror=alert(1)>.py"` shows as plain text: no element created, no dialog. |
| 7 | Pass | Headless Chrome: no sideways scrolling at 375 px in light and dark; Tab reaches search, chips, sort headers and each app; Enter opens its details with focus inside; Escape closes them and returns focus. |
| 8 | Pass | Covered by `tests/test_processes.py`, `tests/test_attribution.py` and `tests/test_web.py`. |

Fixed while checking: leak warnings now carry likely causes, led by the app they are about (another
app growing at the same time, a real VM here, no longer takes the top spot); and when apps together
grew more than the machine did (macOS compression, shared memory), their shares are split so they add
up to 100 % instead of each showing ~100 %. Seen but left as is: an app stays marked Growing for
about 2.5 minutes after it stops growing, because growth is measured over 15 minutes.

## 5b. Feature: cleanup (v0.4)

### Why

The disk-full prediction says *when* the disk fills up, not *what* to remove. On the machine this
was built on, the disk was 94 % full with ~34 GB of developer caches nobody needed.

### Requirements

| ID | Requirement | Status |
|---|---|---|
| K1 | An admin starts a **scan** from the Cleanup page. Scanning only reads, and only these folders of the home of the user PulseOps runs as: app & browser caches (`~/Library/Caches`, `~/.cache`; macOS's own `com.apple.*` caches are left alone), developer caches (Xcode DerivedData, Homebrew, pip, npm, Yarn, CocoaPods, Go, Gradle), logs unchanged for 30 days (`~/Library/Logs`, `~/.local/state`), Downloads entries not opened or changed for 90 days, and screenshots (macOS screenshot folder, `~/Pictures/Screenshots`). | Done |
| K2 | Results per category with sizes; screenshots as a **gallery** of thumbnails. | Done |
| K3 | The admin ticks items (select all per category, except old downloads: one by one) and confirms. Items are **moved to the Trash** (macOS `~/.Trash`; Linux freedesktop Trash with restore info), never deleted. | Done |
| K4 | Before each move the server re-checks the item: still inside its folder, no symlink anywhere on the way, inside an allowed folder, and (for files) unchanged since the scan. The browser sends scan ids only, never paths. Moves across disks are refused (no copy-and-delete). | Done |
| K5 | Viewers see totals per category only: no paths, no screenshots, no actions. | Done |
| K6 | Every move is logged (who, what, size) and listed as "Recently moved to the Trash". | Done |
| K7 | `--simulate` cleans a generated fake home folder (`demo-home/` next to the data file), never real files. | Done |
| K8 | `PULSEOPS_CLEANUP=0` turns the feature off. | Done |

## 5c. Feature: CSV export (v0.5)

Charts and the Apps list are often wanted in a spreadsheet or a ticket.

| ID | Requirement | Status |
|---|---|---|
| E1 | Every chart card has a download button: the raw samples behind it for the selected time range, one row per sample time, one column per series. | Done |
| E2 | The Apps page exports the list as shown (same search, sort and Growing filter), with System & other as the last row. | Done |
| E3 | Cells that a spreadsheet would run as a formula (starting with `=`, `+`, `-`, `@`, tab or CR) get a leading `'`, because app and route names come from other programs. | Done |
| E4 | Same sign-in and validation as the rest of the API (at most 24 series, 48 h). | Done |

## 5d. Feature: HTTP health checks and Redis (v0.5)

Most outages users notice first are a site that stopped answering or a cache that ran out of room.

| ID | Requirement | Status |
|---|---|---|
| H1 | `PULSEOPS_HTTP_CHECKS` lists URLs (`name=url,...`, up to 20). Each is fetched every 30 s (5–60 s) in parallel, 5 s timeout, TLS verified: up/down, response time, HTTP status. | Done |
| H2 | "<name> is down" (critical) after **two failed checks in a row** (no answer or a 4xx/5xx), so one blip is not an outage. "<name> is slow" when the response time averages over `PULSEOPS_HTTP_SLOW_MS` (2 000 ms) for 2 minutes. | Done |
| H3 | Check URLs can't contain a user name or password (they are shown in the dashboard). | Done |
| R1 | `PULSEOPS_REDIS_URL` (secret, environment only, optional extra `pulseops[redis]`): memory against `maxmemory`, clients against `maxclients`, commands/s and evicted keys/s, from `INFO` only. | Done |
| R2 | Incidents: Redis memory near `maxmemory` and clients near `maxclients` (90 %, predicted 30 min ahead), Redis unreachable for 30 s. Outages are logged once, with the password masked. | Done |
| S1 | New **Services** page: one row per check (status, response time, HTTP status, uptime over the selected range, response-time trend), Redis tiles and charts, setup help when nothing is configured. New incident source "Services" with its own filter chip. | Done |
| S2 | The demo has two checks (one fails for 2 minutes every 30) and a Redis whose memory creeps to its limit. | Done |

Checked: tests probe a real local HTTP server (up, 503, no answer, slow, parallel); the Redis client
was run against a closed port (unreachable reported, logged once, password masked). Not checked
against a real Redis server: none is installed here.

## 5e. Feature: notifications (v0.5)

Incidents only helped someone looking at the dashboard.

| ID | Requirement | Status |
|---|---|---|
| N1 | Destinations, from the environment only (they are secrets): a webhook (JSON, optionally signed with HMAC-SHA256 in `X-PulseOps-Signature`), a Slack incoming webhook, and email over SMTP (STARTTLS or SMTPS). | Done |
| N2 | Sent when an incident opens, becomes critical, or resolves (`PULSEOPS_NOTIFY_ON`), for warnings and up or critical only (`PULSEOPS_NOTIFY_SEVERITY`). | Done |
| N3 | Each message has the severity and title, the incident's message, the likely cause and its share, the time left, and a link to the incident when `PULSEOPS_PUBLIC_URL` is set (the Incidents search finds `#<id>`). | Done |
| N4 | Sent in the background with 3 retries (after 2, 10 and 30 s), so a slow mail server never holds up predictions. The outcome of each send is logged: channel, event, incident, sent or the error's type. | Done |
| N5 | Settings page (admins only): which channels are on, with URLs cut to scheme and host; when messages are sent; a "Send test message" button; the last 50 sends. | Done |
| N6 | A hostile app or route name can't ping a Slack channel or add mail headers; a password is never sent to a mail server without TLS; logs keep only the error type, so tokens in URLs don't leak. | Done |

Checked: a demo server with a local webhook receiver and a local debug mail server delivered both
incidents it opened as signed webhooks and as emails (likely cause, time left, link), and the test
button worked from the browser with the secret part of the URL hidden on the page. Not checked
against real Slack or a real mail provider: that needs your webhook URL or mail account.

## 5f. Feature: alert rules from the dashboard (v0.5)

The right limit depends on the machine: 90 % CPU is normal for a build server.

| ID | Requirement | Status |
|---|---|---|
| L1 | The Settings page lists every rule as it applies on this machine (on macOS, memory exhaustion is the memory-pressure rule), with search. | Done |
| L2 | Admins can change a rule's limit, how far ahead it warns (5 min to 7 days, for rules that forecast) and switch it off. Changes save at once, are kept in the database across restarts, and apply from the next prediction run. | Done |
| L3 | Limits are checked on the server: 1–100 for percentages, 50–60 000 ms for response times, 1–10 failed checks in a row; fixed rules (unreachable) and spike rules can only be switched on or off. | Done |
| L4 | A switched-off rule raises nothing new, and its open incident resolves after the usual quiet minute. | Done |
| L5 | Each changed rule shows who changed it, the default, and a Reset button; every change is logged with the admin's name. Viewers can read the rules (charts draw the limits) but not change them. | Done |
| L6 | The "Memory leak in an app" warning has its own setting (% of RAM per hour, default 10). | Done |

Checked in headless Chrome with an Indonesian-locale browser: limits show as plain numbers (a
locale-formatted "1.000" would have been read as 1), saving and resetting work, and out-of-range
values are refused with a message.

## 5g. Feature: which folders fill the disk (v0.5)

"Disk filling up" said when, Cleanup said what could go; neither said what was actually growing.

| ID | Requirement | Status |
|---|---|---|
| F1 | Every 30 minutes (`PULSEOPS_FOLDER_SCAN_INTERVAL`) the folders in the home folder and the temp folder are measured. Subfolders of `~/Library`, `~/Library/Application Support`, `~/.cache` and `~/.local` are measured one by one, so the answer is "~/Library/Developer", not "~/Library". | Done |
| F2 | The walk is safe and bounded: one-second slices with pauses, never follows links, never crosses onto another disk, counts hard-linked files once and the space a file really takes (sparse VM disks count what they use). | Done |
| F3 | On macOS, folders behind privacy prompts (Desktop, Documents, Downloads, other apps' data, iCloud, Mail…) are skipped and listed, so nothing pops up on the screen; `PULSEOPS_DISK_FOLDERS` adds any of them on purpose. | Done |
| F4 | System page card: folders by size with their change over 24 h, searchable, the 20 biggest first; how much of the used disk they explain; a link to Cleanup for admins. Folder names only, never file names. | Done |
| F5 | "Disk filling up" incidents get likely causes: each folder's share of the disk's rise over the last 6 hours, compared over the same span the folder measurements cover. | Done |
| F6 | The demo disk fills by ~4 GB an hour, mostly `~/Library/Developer`, so the incident and its cause show up. `PULSEOPS_FOLDER_SCAN=0` turns the scan off. | Done |

Checked on this Mac: a full scan of the home folder (~91 GB, 770 000 files, 275 folders) takes about
27 one-second slices and 14 s of CPU; folder sizes match `du` within 0.03 %. Only 2 entries could
not be read, and no privacy prompt is triggered by the default list (protected folders are never
opened).

## 5h. Feature: other machines (agents) (v0.5)

One dashboard for a few machines, without installing a separate monitoring server.

| ID | Requirement | Status |
|---|---|---|
| G1 | `pulseops agent --server https://…` sends a machine's CPU, memory (memory pressure on macOS), swap, disk, load and network every 5 s, in batches every 15 s. Its token comes from `PULSEOPS_AGENT_TOKEN` (environment or `.env`), never the command line. | Done |
| G2 | While the server can't be reached the agent keeps up to an hour of samples and sends them when it is back, backing off from 15 s to 5 minutes; a refused token is reported once, not every few seconds. | Done |
| G3 | The agent only sends over HTTPS (plain HTTP only to this machine), so the token can't be read on the way. | Done |
| G4 | Admins add a host on the Hosts page and get its token once (only a hash is stored); they can switch a host off, make a new token (the old one stops working) or remove it. Every change is logged. | Done |
| G5 | The server accepts only the agent's own system metrics (a fixed list), with sane times (no more than an hour old, a minute ahead) and finite values, at most once a second per host, within the 64 KB body limit. | Done |
| G6 | Each host gets its own CPU, memory (memory pressure for macOS hosts) and disk rules, changeable under Settings, plus "<host> stopped reporting" after 90 s of silence. A host that is switched off or removed has its open incidents closed. | Done |
| G7 | New **Hosts** page: every host (this machine included) with status, CPU, memory, disk and last data; each host opens to its own charts. The demo has three hosts, one of which goes silent for 3 minutes every 30. | Done |

Checked on this Mac with a real server and a real `pulseops agent`: the host was online with its
numbers and its four rules within 25 s; stopping the agent opened "stopped reporting" after ~95 s and
starting it again closed it; across a 60-second server outage the agent kept its samples and sent
them afterwards (no gap in the chart, one warning and one "sending again" in its log); switching the
host off made the agent log one clear 403 message. The token never appeared in the agent's log.

Not covered yet: the Apps page, API, database and folder data stay per machine; an agent sends
system metrics only.

## 6. Success measures

| Measure | Result (2026-12-22) |
|---|---|
| A memory leak or connection surge is flagged **at least 10 minutes** before it reaches its limit. | Met in demo mode (memory incident opens with an ETA of ~10 min). On the real Mac a 2 GB leak was flagged 200 s in, with ~5 min to go. |
| In a memory incident, the app behind it is named correctly in the incident itself. | Met (acceptance criteria 1, 2 and 4). |
| Time from `pip install` to first chart is **under 2 minutes**. | Met: 26 s (fresh virtualenv, nothing cached, Python 3.9: 20 s to install, 6 s to the first chart data). |
| The dashboard stays usable on a 375 px wide screen. | Met (criterion 7). |
| The app itself uses little: one Python process, one SQLite file. | Met by design. |

### Checked against real services (2026-12-22)

| Area | Result |
|---|---|
| PostgreSQL 17 (C4, C5, A12) | Pass. Monitoring user with only `pg_monitor`: its session reports `transaction_read_only = on`, `CREATE TABLE` is refused (read-only transaction) and reading an app table is refused (no privilege). Counts matched what the test opened: 26 of 27 usable connections, 6 idle in transaction, 1 waiting on a lock. "Database connections near limit" opened naming `checkout-worker` with 88 % of the rise. Stopping the server opened "Database unreachable" within a minute while PulseOps kept running; it resolved after the restart. The password never reached the log (only `pulseops_monitor:***@…`). |
| MySQL | Not checked: there is no MySQL server on this machine. Only the fake-connection tests cover it. |

## 7. Architecture

### 7.1 Runtime

```
                 ┌───────────── one Python process (uvicorn) ─────────────┐
 psutil ───────▶ │ SystemSampler   ┐                                       │
 processes ────▶ │ ProcessSampler* ┤                                       │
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

\* added in v0.3 (section 5). It runs every 15 s, keeps 30 min of per-app history in memory
(`AppTracker`) and writes the top apps to `app_samples`; the incident engine asks `attribution.py`
for likely causes, which reads that history.

Background tasks run in the same process: one collector loop per source, the predictor
(every 15 s) and housekeeping (every 10 min: prune old metrics, purge expired sessions).
Blocking work (psutil, DB queries) runs in worker threads so the web server stays responsive.

### 7.2 Code layout

```
pulseops/
├── cli.py              `pulseops run` and `pulseops users …`
├── config.py           Settings from PULSEOPS_* env vars and .env
├── db.py               SQLite connection, schema, migrations, file permissions
├── store.py            Metrics and incidents queries
├── accounts.py         Users, password hashing, sessions, reset tokens
├── forecast.py         Trend fitting and time-to-threshold
├── attribution.py      Likely causes: each app's share of the rise (v0.3)
├── predictors.py       Alert rules and the incident engine
├── agents.py           Remote hosts: tokens, allowed metrics, per-host rules (v0.5)
├── agent.py            `pulseops agent`: sends this machine's metrics to a server (v0.5)
├── notify.py           Webhook, Slack and email notifications (v0.5)
├── cleanup.py          Cleanup scan and moves to the Trash (v0.4)
├── collectors/
│   ├── system.py       psutil sampler
│   ├── processes.py    per-app memory/CPU, grouping, growth (v0.3)
│   ├── access_log.py   Log tailer, parsers, latency aggregator
│   ├── database.py     PostgreSQL / MySQL connection sampler
│   ├── http_check.py   HTTP health checks (v0.5)
│   ├── folders.py      Folder sizes, in small time slices (v0.5)
│   ├── redis_server.py Redis memory and clients (v0.5)
│   └── simulated.py    Demo data
├── web/
│   ├── app.py          App factory, background jobs, error handlers
│   ├── security.py     Security headers, body limit, origin check, login throttle
│   ├── deps.py         Session and role dependencies
│   ├── schemas.py      Request bodies (strict validation)
│   └── routes/         auth, users, metrics, rules, incidents, apps, services, disk, agents, notifications, cleanup, pages
└── static/
    ├── index.html, login.html, reset.html
    ├── css/app.css     Design tokens (dark + light) and all components
    └── js/
        ├── app.js          Shell, router, command palette
        ├── components.js   Shared UI: search box, chips, cards, tiles, table, modal, toast, fields
        ├── chart.js        Canvas line chart and sparkline
        ├── live.js         SSE stream and chart history cache
        ├── api.js, dom.js, icons.js, theme.js, auth.js
        └── views/          One file per page (apps.js added in v0.3)
```

**Rules that keep it tidy**

- Collectors only produce `{metric: value}`; they know nothing about storage or alerts.
- The predictor reads from the store and writes incidents; it knows nothing about the web.
- The web layer only reads; every write goes through `Store` or `Accounts`.
- Every page is built from the same components, so search, filters, cards and empty states look
  and behave the same everywhere.

### 7.3 Data model (SQLite)

| Table | Purpose |
|---|---|
| `metrics(ts, name, value)` | Time series, pruned after `retention_hours` |
| `incidents` | kind, source, severity, title, message, eta, value, created/updated/resolved |
| `users` | username, Argon2 hash, role, active flag, last sign-in |
| `sessions` | sha256 of the session token, CSRF token, created / last seen / expiry |
| `reset_tokens` | sha256 of the token, user, expiry, used flag |
| `app_samples` (v0.3) | Per-app memory and CPU history, kept 24 h |
| `incident_causes` (v0.3) | Likely causes saved with each incident |
| `cleanup_actions` (v0.4) | What was moved to the Trash, by whom, and its size |
| `notification_log` (v0.5) | Each notification sent or failed: channel, event, incident, error type (last 500) |
| `agents` (v0.5) | Remote hosts: name, sha256 of the token, platform, last data and address, on/off |
| `folder_sizes` (v0.5) | Size and file count of each measured folder per scan, kept 48 h |
| `rule_settings` (v0.5) | Alert rules changed from the dashboard: limit, warn-ahead time, on/off, who and when |

## 8. Future work

- Apps, folders and services for remote hosts (agents send system metrics only for now).
- Choosing who gets which notification (per host, per severity).
- Checking the MySQL, Redis, Slack and mail paths against real services (see "Not checked" notes).
