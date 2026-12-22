"""Settings, read from PULSEOPS_* environment variables and an optional .env file."""
from __future__ import annotations

import logging
import os
import stat
from dataclasses import dataclass
from pathlib import Path
from typing import List, Optional

log = logging.getLogger("pulseops.config")

LOG_FORMATS = ("auto", "json", "logfmt", "access")
LATENCY_UNITS = ("ns", "us", "ms", "s")


def load_dotenv(path: str = ".env") -> None:
    """Load KEY=VALUE lines into the environment. Real environment variables win."""
    file = Path(path)
    if not file.is_file():
        return
    if file.stat().st_mode & (stat.S_IRWXG | stat.S_IRWXO):
        log.warning("%s is readable by other users; run: chmod 600 %s", path, path)
    for line in file.read_text().splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        key = key.strip().removeprefix("export ").strip()
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
            value = value[1:-1]
        os.environ.setdefault(key, value)


def _env(name: str, default: str = "") -> str:
    return os.environ.get(f"PULSEOPS_{name}", default)


def _flag(name: str) -> bool:
    return _env(name).lower() in ("1", "true", "yes", "on")


@dataclass
class Settings:
    data_file: str = "data/pulseops.db"  # PulseOps' own SQLite store
    host: str = "127.0.0.1"
    port: int = 8000
    sample_interval: float = 5.0
    predict_interval: float = 15.0
    process_interval: float = 15.0  # seconds between scans of every process
    retention_hours: float = 48.0
    collect: bool = True  # sample this machine
    cleanup: bool = True  # admins can move caches, old logs and the like to the Trash
    disk_path: Optional[str] = None  # filesystem to watch; None = the main one (macOS: the data volume)
    folder_scan: bool = True  # measure the folders in the home folder, to see what fills the disk
    folder_scan_interval: float = 1800.0
    disk_folders: str = ""  # extra folders to measure, comma-separated (e.g. ~/Downloads on macOS)
    simulate: bool = False  # demo data instead of real metrics
    access_log: Optional[str] = None
    log_format: str = "auto"
    latency_unit: str = "ms"
    db_url: Optional[str] = None  # database to monitor; secret, so env/.env only
    redis_url: Optional[str] = None  # Redis to monitor; secret too
    http_checks: str = ""  # "name=url,url,..." health checks
    http_check_interval: float = 30.0
    http_slow_ms: float = 2000.0  # a check answering slower than this for 2 minutes is an incident
    # Notifications. Destinations are secrets: environment or .env only.
    notify_webhook: Optional[str] = None
    notify_webhook_secret: Optional[str] = None
    notify_slack: Optional[str] = None
    smtp_url: Optional[str] = None
    notify_email_from: Optional[str] = None
    notify_email: str = ""  # comma-separated addresses
    notify_severity: str = "warning"  # least severe incident worth a message
    notify_on: str = "opened,escalated,resolved"
    secure_cookies: bool = False  # set when served over HTTPS
    public_url: Optional[str] = None  # base URL used in password-reset links
    api_docs: bool = False  # expose /docs; off unless asked for

    def notify(self):
        from pulseops.notify import NotifySettings
        split = lambda text: tuple(p.strip() for p in text.split(",") if p.strip())  # noqa: E731
        return NotifySettings(
            webhook_url=self.notify_webhook, webhook_secret=self.notify_webhook_secret, slack_url=self.notify_slack,
            smtp_url=self.smtp_url, email_from=self.notify_email_from, email_to=split(self.notify_email),
            min_severity=self.notify_severity, events=split(self.notify_on), dashboard_url=self.public_url)

    def extra_folders(self) -> List[str]:
        return [os.path.expanduser(p.strip()) for p in self.disk_folders.split(",") if p.strip()]

    def checks(self):
        from pulseops.collectors.http_check import parse_checks
        return parse_checks(self.http_checks)

    @classmethod
    def from_env(cls) -> "Settings":
        return cls(
            data_file=_env("DATA_FILE", cls.data_file),
            host=_env("HOST", cls.host),
            port=int(_env("PORT", str(cls.port))),
            sample_interval=float(_env("SAMPLE_INTERVAL", str(cls.sample_interval))),
            predict_interval=float(_env("PREDICT_INTERVAL", str(cls.predict_interval))),
            process_interval=float(_env("PROCESS_INTERVAL", str(cls.process_interval))),
            retention_hours=float(_env("RETENTION_HOURS", str(cls.retention_hours))),
            access_log=_env("ACCESS_LOG") or None,
            log_format=_env("LOG_FORMAT", cls.log_format),
            latency_unit=_env("LATENCY_UNIT", cls.latency_unit),
            db_url=_env("DB_URL") or None,
            redis_url=_env("REDIS_URL") or None,
            http_checks=_env("HTTP_CHECKS"),
            http_check_interval=float(_env("HTTP_CHECK_INTERVAL", str(cls.http_check_interval))),
            http_slow_ms=float(_env("HTTP_SLOW_MS", str(cls.http_slow_ms))),
            notify_webhook=_env("NOTIFY_WEBHOOK") or None,
            notify_webhook_secret=_env("NOTIFY_WEBHOOK_SECRET") or None,
            notify_slack=_env("NOTIFY_SLACK") or None,
            smtp_url=_env("SMTP_URL") or None,
            notify_email_from=_env("NOTIFY_EMAIL_FROM") or None,
            notify_email=_env("NOTIFY_EMAIL"),
            notify_severity=_env("NOTIFY_SEVERITY", cls.notify_severity),
            notify_on=_env("NOTIFY_ON", cls.notify_on),
            disk_path=_env("DISK_PATH") or None,
            folder_scan=_env("FOLDER_SCAN", "1").lower() not in ("0", "false", "no", "off"),
            folder_scan_interval=float(_env("FOLDER_SCAN_INTERVAL", str(cls.folder_scan_interval))),
            disk_folders=_env("DISK_FOLDERS"),
            cleanup=_env("CLEANUP", "1").lower() not in ("0", "false", "no", "off"),
            secure_cookies=_flag("SECURE_COOKIES"),
            public_url=(_env("PUBLIC_URL") or "").rstrip("/") or None,
            api_docs=_flag("API_DOCS"),
        )

    def validate(self) -> None:
        if not 0 < self.port < 65536:
            raise ValueError("port must be between 1 and 65535")
        if not 0.5 <= self.sample_interval <= 3600:
            raise ValueError("sample interval must be between 0.5 and 3600 seconds")
        if not 1 <= self.process_interval <= 3600:
            raise ValueError("process interval must be between 1 and 3600 seconds")
        if self.log_format not in LOG_FORMATS:
            raise ValueError(f"log format must be one of {', '.join(LOG_FORMATS)}")
        if self.latency_unit not in LATENCY_UNITS:
            raise ValueError(f"latency unit must be one of {', '.join(LATENCY_UNITS)}")
        if not 5 <= self.http_check_interval <= 60:  # incidents ignore data older than 2 minutes
            raise ValueError("health check interval must be between 5 and 60 seconds")
        if not 50 <= self.http_slow_ms <= 60_000:
            raise ValueError("PULSEOPS_HTTP_SLOW_MS must be between 50 and 60000")
        self.checks()  # raises on a bad PULSEOPS_HTTP_CHECKS
        self.notify().validate()
        if not 300 <= self.folder_scan_interval <= 86400:
            raise ValueError("folder scan interval must be between 300 and 86400 seconds")
        for folder in self.extra_folders():
            if not os.path.isdir(folder):
                raise ValueError(f"PULSEOPS_DISK_FOLDERS: {folder} is not a folder")
        if self.disk_path and not os.path.isdir(self.disk_path):
            raise ValueError(f"PULSEOPS_DISK_PATH {self.disk_path} is not a folder")
        if self.public_url and not self.public_url.startswith(("http://", "https://")):
            raise ValueError("PULSEOPS_PUBLIC_URL must start with http:// or https://")
