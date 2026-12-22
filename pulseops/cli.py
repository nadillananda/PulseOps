"""Command line: `pulseops run` starts the server, `pulseops users ...` manages accounts."""
from __future__ import annotations

import argparse
import dataclasses
import getpass
import ipaddress
import logging
import os
import sys
from typing import List, Optional

from pulseops.config import LATENCY_UNITS, LOG_FORMATS, Settings, load_dotenv

log = logging.getLogger("pulseops")
SHUTDOWN_GRACE_S = 5  # seconds open connections get to finish when PulseOps is stopped


def main(argv: Optional[List[str]] = None) -> None:
    os.umask(0o077)  # files we create (database, WAL) are private to this user
    load_dotenv()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    defaults = Settings.from_env()
    args = _parser(defaults).parse_args(argv)
    try:
        if args.command == "users":
            _users(args, defaults)
        elif args.command == "agent":
            _agent(args, defaults)
        else:
            _run(args, defaults)
    except (ValueError, RuntimeError) as exc:
        sys.exit(f"error: {exc}")


def _parser(defaults: Settings) -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="pulseops", description="Local monitoring with incident prediction.")
    parser.set_defaults(command="run", **_run_defaults(defaults))
    sub = parser.add_subparsers(dest="command")

    run = sub.add_parser("run", help="start collectors, predictions and the dashboard (default)")
    run.add_argument("--host", default=defaults.host)
    run.add_argument("--port", type=int, default=defaults.port)
    run.add_argument("--data-file", default=defaults.data_file, help="PulseOps database file (default: %(default)s)")
    run.add_argument("--interval", type=float, default=defaults.sample_interval, help="seconds between samples")
    run.add_argument("--no-collect", action="store_true", help="don't sample this machine")
    run.add_argument("--access-log", default=defaults.access_log, metavar="FILE", help="API access log to tail")
    run.add_argument("--log-format", choices=LOG_FORMATS, default=defaults.log_format)
    run.add_argument("--latency-unit", choices=LATENCY_UNITS, default=defaults.latency_unit,
                     help="unit of latency values without a suffix (nginx $request_time is s)")
    run.add_argument("--simulate", action="store_true",
                     help="demo data instead of real metrics; use a separate --data-file")

    # Every users action takes --data-file, so it can go after the action name.
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--data-file", default=defaults.data_file, help="PulseOps database file (default: %(default)s)")

    agent = sub.add_parser("agent", help="send this machine's metrics to a PulseOps server (token in "
                                         "PULSEOPS_AGENT_TOKEN)")
    agent.add_argument("--server", required=True, help="the PulseOps server, e.g. https://ops.example.com")
    agent.add_argument("--interval", type=float, default=5.0, help="seconds between samples (default 5)")

    users = sub.add_parser("users", help="manage dashboard accounts")
    users_sub = users.add_subparsers(dest="action", required=True)
    add = users_sub.add_parser("add", parents=[common], help="create an account (asks for the password)")
    add.add_argument("username")
    add.add_argument("--role", choices=["admin", "viewer"], default="viewer")
    users_sub.add_parser("list", parents=[common], help="list accounts")
    reset = users_sub.add_parser("reset", parents=[common], help="print a one-time password reset link")
    reset.add_argument("username")
    reset.add_argument("--url", default=None, help="dashboard address used in the link")
    remove = users_sub.add_parser("remove", parents=[common], help="delete an account")
    remove.add_argument("username")
    return parser


def _run_defaults(defaults: Settings) -> dict:
    """Values for a bare `pulseops` with no sub-command."""
    return dict(
        host=defaults.host, port=defaults.port, data_file=defaults.data_file, interval=defaults.sample_interval,
        no_collect=False, access_log=defaults.access_log, log_format=defaults.log_format,
        latency_unit=defaults.latency_unit, simulate=False,
    )


def _run(args: argparse.Namespace, defaults: Settings) -> None:
    import uvicorn

    from pulseops.web import create_app

    # Everything else (database, Redis, health checks, notifications...) comes from the environment.
    settings = dataclasses.replace(
        defaults, data_file=args.data_file, host=args.host, port=args.port, sample_interval=args.interval,
        predict_interval=min(defaults.predict_interval, max(args.interval * 3, 1.0)),
        collect=not args.no_collect, simulate=args.simulate,
        access_log=args.access_log, log_format=args.log_format, latency_unit=args.latency_unit,
    )
    if not _is_loopback(settings.host) and not settings.secure_cookies:
        log.warning("Listening on %s over plain HTTP. Put PulseOps behind HTTPS and set "
                    "PULSEOPS_SECURE_COOKIES=1 before exposing it to a network.", settings.host)
    # Open dashboards keep a live stream open; without a limit, stopping waits for them forever.
    uvicorn.run(create_app(settings), host=settings.host, port=settings.port, log_level="info",
                server_header=False, timeout_graceful_shutdown=SHUTDOWN_GRACE_S)


def _agent(args: argparse.Namespace, defaults: Settings) -> None:
    from pulseops.agent import AgentClient
    from pulseops.collectors.system import SystemSampler

    if not 1 <= args.interval <= 300:
        raise ValueError("--interval must be between 1 and 300 seconds")
    token = os.environ.get("PULSEOPS_AGENT_TOKEN", "").strip()
    AgentClient(args.server, token, SystemSampler(defaults.disk_path), interval=args.interval,
                send_every=max(15.0, args.interval)).run()


def _is_loopback(host: str) -> bool:
    if host == "localhost":
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def _users(args: argparse.Namespace, defaults: Settings) -> None:
    from pulseops.accounts import Accounts
    from pulseops.db import Database

    accounts = Accounts(Database(args.data_file))
    if args.action == "list":
        rows = accounts.list_users()
        if not rows:
            print("No users yet.")
        for row in rows:
            state = "" if row["is_active"] else "  (disabled)"
            print(f"{row['username']:<32} {row['role']}{state}")
        return

    if args.action == "add":
        password = getpass.getpass("Password (12+ characters): ")
        if password != getpass.getpass("Repeat password: "):
            raise ValueError("passwords don't match")
        user = accounts.create_user(args.username, password, args.role)
        print(f"Created {user.role} '{user.username}'.")
        return

    user = accounts.find_user(args.username)
    if user is None:
        raise ValueError(f"no user named '{args.username}'")
    if args.action == "reset":
        base = (args.url or defaults.public_url or f"http://{defaults.host}:{defaults.port}").rstrip("/")
        token = accounts.create_reset_token(user)
        print(f"One-time reset link for {user.username} (valid 30 minutes):\n{base}/reset#token={token}")
    elif args.action == "remove":
        accounts.delete_user(user.id)
        print(f"Removed '{user.username}'.")


if __name__ == "__main__":
    main()
