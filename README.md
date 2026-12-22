# PulseOps

A monitoring platform that collects system metrics from a local server, processes logs and
performance data in real time, and **predicts incidents before they happen**: CPU overload,
memory exhaustion, API latency spikes and database connection limits.

One Python process, one SQLite file, no external services.

- **System**: CPU, memory, swap, disk, load and network via psutil.
- **API**: latency percentiles, throughput, errors and slowest routes, read from your access log.
- **Database**: PostgreSQL or MySQL connection usage, through a read-only monitoring user.
- **Services**: HTTP health checks of your sites and APIs, and Redis memory and clients.
- **Hosts**: other machines send their CPU, memory and disk here with `pulseops agent`.
- **Apps**: memory and CPU per app (Chrome's 40 helpers are one row), growth, and a *Growing* flag
  for leaks. Memory, CPU and DB-connection incidents name the app most likely behind them.
- **Cleanup**: find caches, old logs, old downloads and screenshots, and move the ones you pick to
  the Trash.
- **Predictions**: trend forecasting (time until a limit is hit) and spike detection.
- **Notifications**: webhook, Slack or email when an incident opens, gets worse or resolves.
- **Dashboard**: live charts, incidents with search and filters, ⌘K command palette, light and
  dark themes, admin and viewer accounts, CSV download of any chart and of the Apps list.

## Quick start

Needs Python 3.9 or newer.

```bash
python3 -m venv .venv && source .venv/bin/activate
pip install -e .

pulseops users add admin --role admin     # asks for a password (12+ characters)
pulseops run                              # http://127.0.0.1:8000
```

Try it with demo data first. The demo machine has a recurring problem for every feature: a
memory leak in `node api-server.js` (and an early *Memory leak in …* warning after each restart),
API latency spikes, a CPU burst from `python report.py` every 20 min, and `checkout-api` filling the
database connection pool every 15 min. Each incident names its likely cause.

```bash
pulseops users add admin --role admin --data-file data/demo.db
pulseops run --simulate --data-file data/demo.db
```

### Watching your own machine

`pulseops run` (without `--simulate`) samples the machine it runs on. What to expect:

- **System** and **Apps** fill in straight away. Growth shows after 5 minutes of history; an app is
  marked *Growing* after 10 minutes of steady climbing (3 minutes for a fast leak).
- **API** and **Database** stay empty until you point PulseOps at an access log or a database
  (see below).
- Run it as your normal user. Other users' and the system's processes are counted but not read;
  the Apps page says how many.
- To see the leak detection work, run `python scripts/leak.py` in another terminal and watch the
  Apps page: `python leak.py` is marked Growing within a few minutes.
- Everything stays on your machine: one SQLite file in `data/` (git-ignored), served only on
  `127.0.0.1`.

## Data sources

### API access log

```bash
pulseops run --access-log /var/log/myapi/access.log                      # JSON or logfmt, ms
pulseops run --access-log /var/log/nginx/access.log --latency-unit s     # nginx $request_time
```

The file is followed like `tail -F` (rotation and truncation are handled). Each line's format is
detected automatically:

| Format | Example |
|---|---|
| JSON | `{"method":"GET","path":"/users/7","status":200,"duration_ms":41}` |
| logfmt | `method=GET path=/users/7 status=200 duration=41ms` |
| nginx/Apache | `... "GET /users/7 HTTP/1.1" 200 512 "-" "curl/8" 0.041` |

For nginx, add `$request_time` as the last field of `log_format`. For Apache, add `%D` and use
`--latency-unit us`. IDs in paths are collapsed, so `/users/42?x=1` becomes `GET /users/:id`.

No API handy? Generate a fake log with a slow period:

```bash
python scripts/gen_access_log.py data/access.log --slow-after 60 --slow-for 40
pulseops run --access-log data/access.log
```

### Database connections

Create a read-only monitoring user (see [docs/SECURITY.md](docs/SECURITY.md#read-only-database-user)),
install the driver and put the URL in `.env`:

```bash
pip install -e ".[postgres]"     # or ".[mysql]"
cp .env.example .env && chmod 600 .env
# then set PULSEOPS_DB_URL=postgresql://pulseops_monitor:<password>@localhost:5432/app
```

The URL is read from the environment or `.env` only, never from a command-line flag, so the
password doesn't show up in `ps` or shell history.

### Health checks and Redis

```bash
# in .env
PULSEOPS_HTTP_CHECKS=shop=https://shop.example.com/health,api=http://localhost:3000/healthz
PULSEOPS_REDIS_URL=redis://pulseops:<password>@localhost:6379/0    # needs: pip install -e ".[redis]"
```

Each URL is fetched every 30 s. A check is *down* after two failures in a row and *slow* when it
averages over 2 s for two minutes. For Redis, give PulseOps a user that may only run `INFO` and
`PING` (see [docs/SECURITY.md](docs/SECURITY.md#read-only-redis-user)). Both show on the **Services** page.

### Notifications

```bash
# in .env: any of these
PULSEOPS_NOTIFY_SLACK=https://hooks.slack.com/services/...
PULSEOPS_NOTIFY_WEBHOOK=https://example.com/hooks/pulseops    # JSON; set PULSEOPS_NOTIFY_WEBHOOK_SECRET to sign it
PULSEOPS_SMTP_URL=smtps://user:<password>@smtp.example.com:465
PULSEOPS_NOTIFY_EMAIL=oncall@example.com
PULSEOPS_NOTIFY_EMAIL_FROM=pulseops@example.com
PULSEOPS_PUBLIC_URL=https://ops.example.com                    # adds a link to the incident
```

Messages name the likely cause and the time left. Admins can send a test message and see what was
sent on the **Settings** page.

### Apps

Every process is scanned every 15 s and grouped into apps: macOS app bundles, systemd services,
interpreters by script (`node api-server.js`, `python worker.py`), otherwise the process name. The
**Apps** page shows each app's memory, CPU and growth; an app that keeps rising is marked
**Growing**. When a memory, CPU or database-connection incident opens, its likely causes are saved
with it, so the answer is still there after the process has exited.

PulseOps runs as a normal user. Processes it can't read (other users', root's) are counted and the
page says how many. Only process names, the script's file name and numbers are kept: never full
command lines or environment variables. To try it:

```bash
python scripts/leak.py          # allocates 2 GB over 5 minutes; shows up as "python leak.py"
```

### Which folders fill the disk

Every 30 minutes PulseOps measures the folders in your home folder (apps' folders in `~/Library`
one by one) and shows them on the **System** page with how much each grew in the last 24 hours.
When the disk is filling up, the incident names the folders behind it. The scan runs in short
slices, never follows links and never leaves the disk. On macOS it skips folders that would make
macOS ask for permission (Desktop, Documents, Downloads, other apps' data); add any of them with
`PULSEOPS_DISK_FOLDERS=~/Downloads,~/Documents`.

### Cleanup

Admins can free disk space from the **Cleanup** page: Scan finds app and browser caches, developer
caches (Xcode, Homebrew, pip, npm…), logs unchanged for 30 days, downloads not opened for 90 days
and screenshots (shown as a gallery). Tick what to remove and it is **moved to the Trash**, never
deleted, so it can be put back until you empty the Trash. Each item is checked again just before it
moves, and every move is logged. In `--simulate` mode it cleans a generated fake home folder.
Set `PULSEOPS_CLEANUP=0` to turn it off.

## Other machines

Watch a few machines from one dashboard. On the **Hosts** page an admin adds a host and copies its
token (shown once). On that machine, install PulseOps the same way, then:

```bash
echo 'PULSEOPS_AGENT_TOKEN=<token>' >> .env && chmod 600 .env
pulseops agent --server https://ops.example.com
```

The agent sends CPU, memory, disk, load and network every 5 s, keeps up to an hour of samples if
the server is unreachable, and only talks HTTPS (plain HTTP only to `localhost`). Each host gets
its own CPU, memory and disk incidents, and "stopped reporting" after 90 s of silence. Admins can
switch a host off, give it a new token or remove it.

## Accounts

| Command | |
|---|---|
| `pulseops users add NAME [--role admin\|viewer]` | Create a user (asks for the password) |
| `pulseops users list` | List users |
| `pulseops users reset NAME` | Print a one-time reset link (valid 30 minutes) |
| `pulseops users remove NAME` | Delete a user |

Admins can do the same from the **Users** page. Viewers can see everything but change nothing.

## Configuration

Set in the environment or in `.env` (see [.env.example](.env.example)). Command-line flags of
`pulseops run` override them.

| Variable | Default | |
|---|---|---|
| `PULSEOPS_HOST` / `PULSEOPS_PORT` | `127.0.0.1` / `8000` | Where the dashboard listens |
| `PULSEOPS_DATA_FILE` | `data/pulseops.db` | PulseOps' own SQLite file |
| `PULSEOPS_SAMPLE_INTERVAL` | `5` | Seconds between samples |
| `PULSEOPS_PREDICT_INTERVAL` | `15` | Seconds between prediction runs |
| `PULSEOPS_PROCESS_INTERVAL` | `15` | Seconds between scans of every process (Apps page) |
| `PULSEOPS_CLEANUP` | `1` | Set to `0` to turn off the Cleanup page |
| `PULSEOPS_FOLDER_SCAN` / `_INTERVAL` | `1` / `1800` | Measure home folders (0 = off) / seconds between scans (300–86400) |
| `PULSEOPS_DISK_FOLDERS` | – | Extra folders to measure, comma-separated, e.g. `~/Downloads` |
| `PULSEOPS_DISK_PATH` | main disk | Folder whose disk is watched. Defaults to `/`, or the data volume `/System/Volumes/Data` on macOS (`/` there is a small read-only system volume) |
| `PULSEOPS_RETENTION_HOURS` | `48` | How long metrics are kept |
| `PULSEOPS_ACCESS_LOG` | – | API access log to follow |
| `PULSEOPS_LOG_FORMAT` | `auto` | `auto`, `json`, `logfmt`, `access` |
| `PULSEOPS_LATENCY_UNIT` | `ms` | Unit for latency values without a suffix |
| `PULSEOPS_DB_URL` | – | Database to monitor (secret) |
| `PULSEOPS_HTTP_CHECKS` | – | Health checks, `name=url,...` (up to 20) |
| `PULSEOPS_HTTP_CHECK_INTERVAL` | `30` | Seconds between checks (5–60) |
| `PULSEOPS_HTTP_SLOW_MS` | `2000` | A check slower than this for 2 minutes is an incident |
| `PULSEOPS_REDIS_URL` | – | Redis to monitor (secret) |
| `PULSEOPS_NOTIFY_SLACK` | – | Slack incoming webhook URL (secret) |
| `PULSEOPS_NOTIFY_WEBHOOK` / `_SECRET` | – | Webhook URL (secret) and the key that signs its messages |
| `PULSEOPS_SMTP_URL` | – | `smtp://` (STARTTLS) or `smtps://` mail server with login (secret) |
| `PULSEOPS_NOTIFY_EMAIL` / `_EMAIL_FROM` | – | Who gets the email (comma-separated) / sender address |
| `PULSEOPS_NOTIFY_SEVERITY` | `warning` | `critical` to send only critical incidents |
| `PULSEOPS_NOTIFY_ON` | `opened,escalated,resolved` | Which changes send a message |
| `PULSEOPS_AGENT_TOKEN` | – | On a host running `pulseops agent`: its token from the Hosts page (secret) |
| `PULSEOPS_SECURE_COOKIES` | `0` | Set to `1` when served over HTTPS |
| `PULSEOPS_PUBLIC_URL` | – | Base URL used in reset links, e.g. `https://ops.example.com` |
| `PULSEOPS_API_DOCS` | `0` | Set to `1` to expose `/docs` |

## Alert rules

Defaults below. Admins can change a rule's limit, how far ahead it warns, or switch it off on the
**Settings** page; changes are kept across restarts.

| Rule | Fires when |
|---|---|
| CPU overload | CPU over 90 %, or trending there |
| Memory exhaustion | Memory predicted to reach 95 % within 30 min. On macOS: macOS reports critical memory pressure, or is under pressure with free memory heading to ~10 % within 30 min |
| Memory leak in an app | One app keeps growing by 10 %+ of RAM per hour, before memory is near its limit |
| Disk full | Disk predicted to reach 95 % within 24 h (names the folders that grew) |
| API latency spike | p95 latency jumps far above its recent normal |
| API latency SLO | p95 latency over 1 000 ms |
| API errors | More than 5 % of requests return 5xx |
| DB connections | Connections predicted to reach 90 % of the limit within 30 min |
| DB unreachable | The database doesn't answer for 30 s |
| Health check down / slow | Two failed checks in a row / slower than 2 s for 2 minutes |
| Redis memory / clients | Predicted to reach 90 % of `maxmemory` / `maxclients` within 30 min |
| Redis unreachable | Redis doesn't answer for 30 s |

## Project layout

```
pulseops/
├── collectors/   system, processes, folders, access_log, database, http_check, redis_server, simulated
├── agent.py      `pulseops agent` (the sending side); agents.py is the receiving side
├── web/          FastAPI app, security middleware, routes
├── static/       dashboard (vanilla JS modules, one CSS file, no build step)
├── predictors.py alert rules and incident engine
├── forecast.py   trend fitting
├── attribution.py which apps are behind an incident
├── accounts.py   users, sessions, password resets
├── store.py      metric and incident queries
└── db.py         SQLite schema and connection
docs/             PRD and security notes
tests/            pytest suite
```

More detail is in [docs/PRD.md](docs/PRD.md). Security notes and the deployment checklist are in
[docs/SECURITY.md](docs/SECURITY.md).

## Development

```bash
pip install -e ".[dev]"
pytest
```
