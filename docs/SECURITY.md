# Security

PulseOps shows details about your servers, so it is locked down by default. This page lists how
each part of the security checklist is handled and what you still need to do when you deploy it.

## Deploying safely

1. Keep the default `PULSEOPS_HOST=127.0.0.1`. To reach it from elsewhere, put it behind a reverse
   proxy with HTTPS (nginx, Caddy) and set `PULSEOPS_SECURE_COOKIES=1` and `PULSEOPS_PUBLIC_URL`.
2. Put secrets only in the environment or in `.env` (ignored by git, should be `chmod 600`).
3. Give the monitored database a **read-only monitoring user** (below), never the app's own user.
4. Create the first admin with `pulseops users add <name> --role admin`. There is no sign-up page.

### Read-only database user

PostgreSQL (`pg_monitor` can read `pg_stat_activity` for all sessions, nothing else):

```sql
CREATE ROLE pulseops_monitor LOGIN PASSWORD '<strong password>' CONNECTION LIMIT 2;
GRANT pg_monitor TO pulseops_monitor;
```

MySQL (`PROCESS` lets it read global status; it gets no table access):

```sql
CREATE USER 'pulseops_monitor'@'localhost' IDENTIFIED BY '<strong password>' WITH MAX_USER_CONNECTIONS 2;
GRANT PROCESS ON *.* TO 'pulseops_monitor'@'localhost';
```

PulseOps also opens every session read-only (`default_transaction_read_only` on PostgreSQL,
`SET SESSION TRANSACTION READ ONLY` on MySQL) with a 3 s statement timeout, and only ever runs
fixed queries.

### Read-only Redis user

Redis 6+ ACLs can limit PulseOps to the two commands it sends:

```
ACL SETUSER pulseops on ><strong-password> -@all +info +ping
```

Then `PULSEOPS_REDIS_URL=redis://pulseops:<password>@localhost:6379/0` (use `rediss://` for TLS).
Health-check URLs are shown in the dashboard, so they can't contain a user name or password.

## Checklist

| # | Item | How it is handled |
|---|---|---|
| 1 | Safe API key | PulseOps uses no third-party API keys; agent tokens are its own (see Agents below). The only secrets it reads are the database and Redis URLs and the notification destinations (Slack and webhook URLs, webhook signing key, mail server login), from the environment or `.env` only, never from a CLI flag (which would show in `ps`) or from the browser. Logs print them with the password replaced by `***` (`redact_url`). |
| 2 | Don't publish `.env` | `.gitignore` excludes `.env` and `.env.*`; only `.env.example` with placeholders is committed. PulseOps warns at start-up if `.env` is readable by other users. |
| 3 | No hard-coded secrets | No passwords, tokens or keys in the code. Session, CSRF and reset tokens come from `secrets.token_urlsafe`. Demo and test accounts are created at run time with random passwords. |
| 4 | Check git for secrets | The repository was scanned before each push (patterns for keys, tokens, private keys, passwords, connection strings with credentials, `.env`/`.db` files). Run it again before you push, e.g. `gitleaks detect` or `git grep -nIE "(password|secret|token|api[_-]?key)\s*[:=]"`. |
| 5 | Debug mode off | `FastAPI(debug=False)`. `/docs` and `/openapi.json` are off unless `PULSEOPS_API_DOCS=1`. The `Server` header is not sent. |
| 6 | Errors don't leak | Unexpected errors return `{"detail": "Something went wrong."}` with status 500; the details go only to the server log. Validation errors name the field but never echo the submitted value (so a password can't come back in a response). Sign-in failures always say "Incorrect username or password." |
| 7 | Input validation | Every request body is a Pydantic model with `extra="forbid"`, length limits and patterns (usernames `^[A-Za-z0-9_.-]{3,32}$`, passwords 12–128 characters, reset tokens 20–128 URL-safe characters). Query parameters have ranges and patterns (metric names, `limit` 1–200, `minutes` ≤ 2 880, at most 24 series). Settings are validated at start-up. |
| 8 | Sanitize input | Unknown fields are rejected (no mass assignment: a viewer can't send `role`). Search text is length-limited and its `%` and `_` are escaped before use in `LIKE`. Log lines from the access log are parsed into numbers and normalised routes; nothing is executed. CSV downloads put a `'` before any cell starting with `=`, `+`, `-` or `@`, so a hostile app or route name can't run as a spreadsheet formula. |
| 9 | Anti SQL injection | Every query uses `?` placeholders; no user input is ever formatted into SQL. Tests send classic injection strings to search and filters. The database sampler runs only fixed queries. |
| 10 | Anti XSS | The UI never uses `innerHTML` with data: every element is built with `textContent`. A strict Content-Security-Policy allows only same-origin scripts and styles, with no inline code (`script-src 'self'; style-src 'self'; object-src 'none'; frame-ancestors 'none'`). Also sent: `X-Content-Type-Options: nosniff`, `X-Frame-Options: DENY`, `Referrer-Policy: no-referrer`, `Cross-Origin-Opener-Policy`, `Permissions-Policy`, and HSTS when secure cookies are on. |
| 11 | Server-side auth | Every API route except `/api/health` depends on `require_user`, which looks the session up in the database. The dashboard page itself redirects to `/login` on the server. The live stream re-checks the session every 30 s and closes when it ends. |
| 12 | Check user access | Roles are checked on the server for each request (`require_admin` for all `/api/users` routes, for changing alert rules and for the notification settings). Hiding the Users page in the UI is only cosmetic. Disabled users can't sign in, and their sessions end at once. |
| 13 | Admin role is safe | There is no public sign-up; the first admin is created from the CLI. An admin can't demote, disable or delete themself, and the last active admin can't be removed. Role changes, deletions, reset links and alert-rule changes are logged with the admin's name. Changing a user's role or status signs them out everywhere. |
| 14 | Don't publish the DB | The SQLite file lives in `data/` (git-ignored, along with `*.db`, `*.db-wal`, `*.db-shm`). It is never served over HTTP: only `pulseops/static/` is mounted. The server binds to `127.0.0.1` by default. |
| 15 | Tight DB permissions | PulseOps creates its data folder `0700` and database file `0600`, and runs with `umask 077`. The monitored database is accessed with a read-only monitoring user and read-only sessions (above). |
| 16 | Hash passwords | Argon2id (`argon2-cffi`, library defaults), rehashed on sign-in when the parameters change. Unknown usernames are checked against a dummy hash so timing doesn't reveal which accounts exist. Passwords must be 12–128 characters, differ from the username and use at least 4 different characters. |
| 17 | Safe sessions | Random 256-bit tokens; only their sha256 is stored. Cookie is `HttpOnly`, `SameSite=Strict`, `Path=/`, and `Secure` when `PULSEOPS_SECURE_COOKIES=1`. A new session is issued at sign-in (no fixation). Sessions end after 12 h idle or 7 days. Unsafe requests need the per-session CSRF token (`X-CSRF-Token`), and are refused when their `Origin` is another site. Sign-in is throttled: 5 failures per account and IP, 20 per IP, in 15 minutes. Users can sign out all other devices. |
| 18 | Safe password reset | Only an admin can create a reset link (`pulseops users reset` or the Users page). The token is random, stored hashed, valid for 30 minutes, works once and cancels older links. It travels in the URL **fragment** (`/reset#token=…`), which browsers never send to servers or in `Referer`, and the page removes it from the address bar. A successful reset ends all the user's sessions. Failed attempts count toward the throttle. |
| 19 | Limit file upload | PulseOps has **no file upload feature**. All request bodies are capped at 64 KB (413 beyond that), checked on `Content-Length` and while streaming. |
| 20 | Scan uploaded files | Not applicable: no files are accepted. If uploads are added later, they must be size-limited, type-checked by content (not extension), stored outside `static/`, and scanned (e.g. ClamAV) before use. |

## Process information (Apps page)

PulseOps only observes processes: no kill, signal or priority change exists in the UI or the API
(the `/api/apps*` routes are `GET` only). Per process it keeps the name, the executable's file
name and numbers. Command lines are read only for interpreters, only the script's **file name** is
kept, and options followed by inline code (`python -c`, `node -e`, `php -r`) are never taken as
a name, so passwords or tokens on a command line are not stored or shown. Environment variables,
open files and network connections are never read. On macOS the memory figure comes from
`proc_pid_rusage` (usage counters only, no access to the process's memory). Process names are cleaned (control characters
removed, cut to 80 characters) and always shown with `textContent`. The owner (OS user) of a
process is returned to admins only. With PostgreSQL or MySQL monitoring, the existing monitoring
grants (`pg_monitor`, `PROCESS`) already allow listing connections by application, user and host.

## Folder sizes (System page)

- Read-only: the scan only lists folders and reads file sizes; it never opens a file.
- Only folder names are stored and shown (`~/Library/Developer`), never file names. Signed-in users
  see them, like the app names on the Apps page.
- It never follows symbolic links and never crosses onto another disk or a network mount.
- On macOS it doesn't touch folders behind privacy controls (Desktop, Documents, Downloads, Pictures,
  Movies, Music, other apps' containers, iCloud, Mail, Messages, Safari and similar), so it never
  makes macOS ask for permission or reads another app's private data. They can be added on purpose
  with `PULSEOPS_DISK_FOLDERS`.
- It runs in one-second slices with pauses, so it doesn't load the disk.

## Cleanup (moving files to the Trash)

This is the only feature that changes the machine, so it is narrow on purpose:

- Admins only (`require_admin`, CSRF and origin checks like every change). Viewers see totals, never
  paths or screenshots. `PULSEOPS_CLEANUP=0` turns it off completely.
- It never deletes: items are renamed into the user's Trash on the same disk; a move to another disk
  is refused rather than copied and deleted. The Trash can be restored from until it is emptied.
- Scanning reads only a fixed list of folders in the home of the user PulseOps runs as; there is no
  way to point it elsewhere from the browser.
- The browser sends 16-character ids from the last scan, never paths (`TrashIn` rejects anything
  else). Just before moving, the server re-checks each item: it must still exist, not be a symlink,
  resolve to the same path (no symlinked folder on the way), lie inside the folder it was found in,
  that folder must be one of the allowed ones under home, and a file must have the same size and
  modification time as at scan time. Tests swap files for symlinks and folders for links to check this.
- Screenshot thumbnails are served only for image items of the last scan, after the same checks.
- Every move is written to the server log and to `cleanup_actions` in the private database.

## Notifications

- Slack and webhook URLs carry their own tokens and the mail URL a password, so all of them are
  read from the environment only. The Settings page shows them cut to scheme and host, and a failed
  send is logged by error type only (an error message could quote the URL).
- Mail is sent over SMTPS or STARTTLS; PulseOps refuses to log in to a mail server that offers
  neither (except on localhost). Subjects are single-line, so a crafted incident title can't add
  headers such as `Bcc`.
- Slack text is escaped, so an app or route name like `<!channel>` can't notify a whole channel or
  turn into a link.
- Set `PULSEOPS_NOTIFY_WEBHOOK_SECRET` and check `X-PulseOps-Signature` (`sha256=` HMAC of the
  body) on the receiving side to know a message really came from PulseOps.
- Only admins can see the settings or send a test message, and tests are limited to one per 10 s.

## Agents (other machines)

- Each agent has its own random 256-bit token. Only its sha256 is stored; the token is shown once,
  when the host is added or given a new one, and the old one stops working at once.
- The token is read from `PULSEOPS_AGENT_TOKEN` (environment or `.env`), never a command-line flag,
  and the agent refuses to send it over plain HTTP to another machine.
- The ingest endpoint uses the bearer token only (no cookies, so no CSRF). It accepts nothing but a
  fixed list of system metric names, stored under that host's own prefix (`agent:<host>/…`), so an
  agent can't write this machine's metrics or another host's. Times must be within the last hour
  (or a minute ahead), values must be finite, at most 200 samples per request, one request a second
  per host, and the 64 KB body limit applies.
- A host that is switched off gets 403; an unknown or replaced token gets 401.
- Adding, switching off, new tokens and removing are admin-only and logged with the admin's name.

## Reporting a problem

Please open a private security advisory on the GitHub repository instead of a public issue.
