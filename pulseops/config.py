"""Settings, read from PULSEOPS_* environment variables and an optional .env file."""
from __future__ import annotations

import logging
import os
import stat
from dataclasses import dataclass
from pathlib import Path
from typing import Optional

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
    simulate: bool = False  # demo data instead of real metrics
    access_log: Optional[str] = None
    log_format: str = "auto"
    latency_unit: str = "ms"
    db_url: Optional[str] = None  # database to monitor; secret, so env/.env only
    secure_cookies: bool = False  # set when served over HTTPS
    public_url: Optional[str] = None  # base URL used in password-reset links
    api_docs: bool = False  # expose /docs; off unless asked for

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
            disk_path=_env("DISK_PATH") or None,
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
        if self.disk_path and not os.path.isdir(self.disk_path):
            raise ValueError(f"PULSEOPS_DISK_PATH {self.disk_path} is not a folder")
        if self.public_url and not self.public_url.startswith(("http://", "https://")):
            raise ValueError("PULSEOPS_PUBLIC_URL must start with http:// or https://")
