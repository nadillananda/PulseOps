"""Builds the FastAPI application and starts the background jobs."""
from __future__ import annotations

import asyncio
import logging
import tempfile
import time
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Optional

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles

from pulseops.accounts import AccountError, Accounts
from pulseops.agents import Agents, host_rules, watch_agents
from pulseops.attribution import Attributor
from pulseops.cleanup import Cleanup, Trash, seed_demo_home
from pulseops.collectors import collector_loop
from pulseops.collectors.access_log import LatencyAggregator, LogTailer, log_loop
from pulseops.collectors.database import DatabaseSampler
from pulseops.collectors.folders import FolderScanner, folder_loop
from pulseops.collectors.http_check import HttpCheckSampler
from pulseops.collectors.processes import AppTracker, ProcessSampler, process_loop
from pulseops.collectors.redis_server import RedisSampler
from pulseops.collectors.simulated import (DEMO_CHECKS, SimulatedFolderScanner, SimulatedHosts,
                                          SimulatedProcessSampler, SimulatedSampler)
from pulseops.collectors.system import SystemSampler
from pulseops.config import Settings
from pulseops.db import Database
from pulseops.notify import Notifier
from pulseops.predictors import DEFAULT_RULES, IncidentEngine, http_rules, predictor_loop
from pulseops.store import Store
from pulseops.web.routes import (agents as agent_routes, apps, auth, cleanup, disk, incidents, metrics, notifications,
                                 pages, rules, services, users)
from pulseops.web.routes.pages import STATIC
from pulseops.web.security import BodyLimit, LoginThrottle, SecurityHeaders

log = logging.getLogger("pulseops.web")

HOUSEKEEPING_EVERY_S = 600
DEMO_HISTORY_S = 15 * 60
APP_RETENTION_S = 24 * 3600
FOLDER_RETENTION_S = 48 * 3600  # growth is shown over 24 hours, so keep at least two days
DEMO_FOLDER_INTERVAL_S = 300
DEMO_FOLDER_HISTORY_S = 2 * 3600


def create_app(settings: Optional[Settings] = None, background: bool = True) -> FastAPI:
    settings = settings or Settings.from_env()
    settings.validate()
    db = Database(settings.data_file)
    store, accounts = Store(db), Accounts(db)
    tracker = AppTracker()
    checks = DEMO_CHECKS if settings.simulate else settings.checks()
    engine = IncidentEngine(store, rules=(*DEFAULT_RULES, *http_rules(checks, settings.http_slow_ms)),
                            attribute=Attributor(store, tracker), apps=lambda: tracker.latest)
    # Created up front so a bad URL or missing driver stops start-up with a clear message.
    notifier = Notifier(settings.notify(), store)
    agents = Agents(db)
    engine.set_host_rules(host_rules(agents.list()))
    real = not settings.simulate
    samplers = {
        "database": DatabaseSampler(settings.db_url) if settings.db_url and real else None,
        "redis": RedisSampler(settings.redis_url) if settings.redis_url and real else None,
        "http": HttpCheckSampler(checks) if checks and real else None,
    }

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        jobs = _background_jobs(app, settings, store, accounts, engine, tracker, samplers, notifier, agents) \
            if background else []
        tasks = [asyncio.create_task(job) for job in jobs]
        if accounts.count_users() == 0:
            log.warning("No users yet. Create an admin with: pulseops users add <name> --role admin")
        yield
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        db.close()

    app = FastAPI(
        title="PulseOps",
        debug=False,
        lifespan=lifespan,
        docs_url="/docs" if settings.api_docs else None,
        redoc_url=None,
        openapi_url="/openapi.json" if settings.api_docs else None,
    )
    app.state.settings = settings
    app.state.store = store
    app.state.accounts = accounts
    app.state.engine = engine
    app.state.apps = tracker
    app.state.checks = checks
    app.state.notifier = notifier
    app.state.agents = agents
    app.state.agent_last_ingest = {}
    app.state.folders = None  # set when the folder scan starts
    app.state.folder_interval = DEMO_FOLDER_INTERVAL_S if settings.simulate else settings.folder_scan_interval
    app.state.cleanup = _cleanup(settings)
    app.state.throttle = LoginThrottle()

    app.add_middleware(BodyLimit, max_bytes=64 * 1024)
    app.add_middleware(SecurityHeaders, hsts=settings.secure_cookies)
    _add_error_handlers(app)
    for module in (pages, auth, metrics, rules, incidents, apps, services, disk, agent_routes, notifications, cleanup,
                   users):
        app.include_router(module.router)
    app.mount("/static", StaticFiles(directory=STATIC), name="static")
    return app


def _cleanup(settings: Settings) -> Optional[Cleanup]:
    """Cleanup of this user's home folder. The demo cleans a generated fake home instead."""
    if not settings.cleanup:
        return None
    if settings.simulate:
        data_dir = (Path(tempfile.mkdtemp(prefix="pulseops-")) if settings.data_file == ":memory:"
                    else Path(settings.data_file).expanduser().resolve().parent)
        base = data_dir / "demo-home"
        home = seed_demo_home(base)
        return Cleanup(home, "darwin", Trash(home / ".Trash"))
    return Cleanup(Path.home())


def _background_jobs(app, settings, store, accounts, engine, tracker, samplers, notifier, agents):
    interval, process_interval = settings.sample_interval, settings.process_interval
    jobs = []
    if settings.simulate:
        sampler = SimulatedSampler(anchor=time.time() - DEMO_HISTORY_S)
        sampler.backfill(store, DEMO_HISTORY_S, interval)
        processes = SimulatedProcessSampler(sampler)
        processes.backfill(store, tracker, DEMO_HISTORY_S, process_interval)
        jobs.append(collector_loop(store, sampler, interval))
        jobs.append(process_loop(store, processes, tracker, process_interval))
        hosts = SimulatedHosts(sampler, agents)
        hosts.backfill(store, DEMO_HISTORY_S, interval)
        jobs.append(collector_loop(store, hosts, interval))
        if settings.folder_scan:
            app.state.folders = SimulatedFolderScanner(sampler)
            app.state.folders.backfill(store, DEMO_FOLDER_HISTORY_S, DEMO_FOLDER_INTERVAL_S)
            jobs.append(folder_loop(store, app.state.folders, DEMO_FOLDER_INTERVAL_S, pause_s=0))
    else:
        if settings.collect:
            disk = SystemSampler(settings.disk_path)
            log.info("watching disk usage of %s", disk.disk_path)
            jobs.append(collector_loop(store, disk, interval))
            jobs.append(process_loop(store, ProcessSampler(), tracker, process_interval))
            if settings.folder_scan:
                app.state.folders = FolderScanner(extra=settings.extra_folders())
                jobs.append(folder_loop(store, app.state.folders, settings.folder_scan_interval))
        if samplers["database"]:
            log.info("monitoring database %s", samplers["database"].safe_url)
            jobs.append(collector_loop(store, samplers["database"], interval))
        if samplers["redis"]:
            log.info("monitoring Redis %s", samplers["redis"].safe_url)
            jobs.append(collector_loop(store, samplers["redis"], interval))
        if samplers["http"]:
            log.info("health checks: %s", ", ".join(c.name for c in samplers["http"].checks))
            jobs.append(collector_loop(store, samplers["http"], settings.http_check_interval))
        if settings.access_log:
            jobs.append(log_loop(store, LogTailer(settings.access_log), LatencyAggregator(), interval,
                                 settings.log_format, settings.latency_unit))
    jobs.append(watch_agents(store, agents, engine))
    jobs.append(predictor_loop(engine, settings.predict_interval, notifier))
    if notifier.enabled:
        log.info("notifications: %s", ", ".join(notifier.settings.channels()))
        jobs.append(notifier.run())
    jobs.append(_housekeeping(store, accounts, settings.retention_hours * 3600))
    return jobs


async def _housekeeping(store: Store, accounts: Accounts, retention_s: float) -> None:
    """Drop old samples and expired sessions/reset tokens."""
    while True:
        try:
            store.prune(time.time() - retention_s)
            store.prune_app_samples(time.time() - min(retention_s, APP_RETENTION_S))
            store.prune_folder_sizes(time.time() - max(retention_s, FOLDER_RETENTION_S))
            accounts.purge_expired()
        except Exception:
            log.exception("housekeeping failed")
        await asyncio.sleep(HOUSEKEEPING_EVERY_S)


def _add_error_handlers(app: FastAPI) -> None:
    @app.exception_handler(AccountError)
    async def account_error(request: Request, exc: AccountError) -> JSONResponse:
        return JSONResponse({"detail": str(exc)}, status_code=400)

    @app.exception_handler(RequestValidationError)
    async def invalid_request(request: Request, exc: RequestValidationError) -> JSONResponse:
        # FastAPI's default echoes the submitted values back, passwords included. Send field + reason only.
        errors = [
            {"field": ".".join(str(p) for p in e.get("loc", ())[1:]), "message": e.get("msg", "Invalid value")}
            for e in exc.errors()
        ]
        return JSONResponse({"detail": "Invalid request.", "errors": errors}, status_code=422)

    @app.exception_handler(Exception)
    async def unexpected_error(request: Request, exc: Exception) -> JSONResponse:
        # Details go to the server log only; the client gets a generic message.
        log.error("unhandled error on %s %s", request.method, request.url.path, exc_info=exc)
        return JSONResponse({"detail": "Something went wrong."}, status_code=500)

