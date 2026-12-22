"""Which services are configured: HTTP health checks and Redis. The values themselves are metrics."""
from fastapi import APIRouter, Depends, Request

from pulseops.accounts import Session
from pulseops.web.deps import require_user

router = APIRouter(prefix="/api", tags=["services"])


@router.get("/services")
def services(request: Request, _: Session = Depends(require_user)) -> dict:
    settings = request.app.state.settings
    return {
        "checks": [{"name": c.name, "url": c.url} for c in request.app.state.checks],
        "redis": bool(settings.redis_url) or settings.simulate,
        "check_interval_s": settings.http_check_interval,
        "slow_ms": settings.http_slow_ms,
    }
