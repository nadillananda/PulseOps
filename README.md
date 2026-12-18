# PulseOps

A monitoring platform that collects system metrics from a local server, processes logs and
performance data in real time, and **predicts incidents before they happen**: CPU overload,
memory exhaustion, API latency spikes and database connection limits.

One Python process, one SQLite file, no external services.

- **System**: CPU, memory, swap, disk, load and network via psutil.
- **API**: latency percentiles, throughput, errors and slowest routes, read from your access log.
- **Database**: PostgreSQL or MySQL connection usage, through a read-only monitoring user.
- **Apps**: memory and CPU per app (Chrome's 40 helpers are one row), growth, and a *Growing* flag
  for leaks. Memory, CPU and DB-connection incidents name the app most likely behind them.
- **Predictions**: trend forecasting (time until a limit is hit) and spike detection.
- **Dashboard**: live charts, incidents with search and filters, ⌘K command palette, light and
  dark themes, admin and viewer accounts.

## Quick start

Needs Python 3.9 or newer.

```bash
python3 -m venv .venv && source .venv/bin/activate
pip install -e .

pulseops users add admin --role admin     # asks for a password (12+ characters)
pulseops run                              # http://127.0.0.1:8000
```

Try it with demo data (a memory leak, latency spikes and a connection surge):

```bash
pulseops users add admin --role admin --data-file data/demo.db
pulseops run --simulate --data-file data/demo.db
```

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
| `PULSEOPS_RETENTION_HOURS` | `48` | How long metrics are kept |
| `PULSEOPS_ACCESS_LOG` | – | API access log to follow |
| `PULSEOPS_LOG_FORMAT` | `auto` | `auto`, `json`, `logfmt`, `access` |
| `PULSEOPS_LATENCY_UNIT` | `ms` | Unit for latency values without a suffix |
| `PULSEOPS_DB_URL` | – | Database to monitor (secret) |
| `PULSEOPS_SECURE_COOKIES` | `0` | Set to `1` when served over HTTPS |
| `PULSEOPS_PUBLIC_URL` | – | Base URL used in reset links, e.g. `https://ops.example.com` |
| `PULSEOPS_API_DOCS` | `0` | Set to `1` to expose `/docs` |

## Alert rules

| Rule | Fires when |
|---|---|
| CPU overload | CPU over 90 %, or trending there |
| Memory exhaustion | Memory predicted to reach 95 % within 30 min |
| Memory leak in an app | One app keeps growing by 10 %+ of RAM per hour, before memory is near its limit |
| Disk full | Disk predicted to reach 95 % within 24 h |
| API latency spike | p95 latency jumps far above its recent normal |
| API latency SLO | p95 latency over 1 000 ms |
| API errors | More than 5 % of requests return 5xx |
| DB connections | Connections predicted to reach 90 % of the limit within 30 min |
| DB unreachable | The database doesn't answer for 30 s |

## Project layout

```
pulseops/
├── collectors/   system, processes, access_log, database, simulated samplers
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
