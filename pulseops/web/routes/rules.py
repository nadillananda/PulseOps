"""Alert rules: everyone can read them (charts draw the limits); admins can change or switch them off."""
import logging
import time

from fastapi import APIRouter, Depends, HTTPException, Path, Request

from pulseops.accounts import Session
from pulseops.predictors import (APP_LEAK, APP_LEAK_KIND, DEFAULT_RULES, HORIZON_LIMITS_S, MEMORY_PRESSURE,
                                 AnomalyRule, AppLeakRule, IncidentEngine, has_horizon, rule_kind, threshold_limits)
from pulseops.web.deps import require_admin, require_user
from pulseops.web.schemas import RuleUpdateIn

router = APIRouter(prefix="/api/rules", tags=["rules"])
log = logging.getLogger("pulseops.web.rules")

Kind = Path(..., min_length=1, max_length=120, pattern=r"^[\x20-\x7e]+$")


def _defaults(engine: IncidentEngine) -> dict:
    """kind -> the rule before any admin change (the rule as this machine would use it)."""
    now = time.time()
    base = {r.kind: r for r in (*DEFAULT_RULES, MEMORY_PRESSURE, *engine.rules, *engine.host_rules)}
    for rule in engine._effective_rules(now):  # on macOS memory exhaustion is the pressure rule
        base[rule.kind] = rule
    base[APP_LEAK_KIND] = APP_LEAK
    return base


def describe(engine: IncidentEngine, store) -> list:
    defaults = _defaults(engine)
    saved = store.rule_settings()
    out = []
    for rule in engine.current_rules():
        kind = rule_kind(rule)
        default = defaults.get(kind, rule)
        is_leak = isinstance(rule, AppLeakRule)
        limits = threshold_limits(rule)
        out.append({
            "kind": kind,
            "title": "Memory leak in an app" if is_leak else rule.title,
            "metric": rule.metric,
            "source": rule.source,
            "unit": "% of RAM/h" if is_leak else ("checks" if limits == (1.0, 10.0) else rule.unit),
            "threshold": rule.min_ram_share_per_hour * 100 if is_leak else getattr(rule, "threshold", None),
            "default_threshold": default.min_ram_share_per_hour * 100 if is_leak else getattr(default, "threshold", None),
            "limits": limits,
            "horizon_s": rule.horizon_s if has_horizon(rule) else None,
            "default_horizon_s": default.horizon_s if has_horizon(default) else None,
            "anomaly": isinstance(rule, AnomalyRule),
            "enabled": engine.enabled(kind),
            "changed_by": saved[kind]["updated_by"] if kind in saved else None,
            "changed_ts": saved[kind]["updated_ts"] if kind in saved else None,
        })
    return out


@router.get("")
def rules(request: Request, _: Session = Depends(require_user)) -> list:
    return describe(request.app.state.engine, request.app.state.store)


@router.put("/{kind}")
def change(request: Request, body: RuleUpdateIn, kind: str = Kind, session: Session = Depends(require_admin)) -> dict:
    engine: IncidentEngine = request.app.state.engine
    rule = next((r for r in engine.current_rules() if rule_kind(r) == kind), None)
    if rule is None:
        raise HTTPException(404, "No such rule.")
    current = engine.settings.get(kind)
    threshold = current.threshold if current else None
    horizon_s = current.horizon_s if current else None
    enabled = current.enabled if current else True
    if body.threshold is not None:
        limits = threshold_limits(rule)
        if limits is None:
            raise HTTPException(400, "This rule's limit can't be changed.")
        if not limits[0] <= body.threshold <= limits[1]:
            raise HTTPException(400, f"The limit must be between {limits[0]:g} and {limits[1]:g}.")
        threshold = body.threshold
    if body.horizon_minutes is not None:
        if not has_horizon(rule):
            raise HTTPException(400, "This rule doesn't warn ahead.")
        horizon_s = body.horizon_minutes * 60.0
        if not HORIZON_LIMITS_S[0] <= horizon_s <= HORIZON_LIMITS_S[1]:
            raise HTTPException(400, "Warn between 5 minutes and 7 days ahead.")
    if body.enabled is not None:
        enabled = body.enabled
    request.app.state.store.save_rule_setting(kind, threshold, horizon_s, enabled, session.user.username, time.time())
    engine.reload_settings()
    log.info("%s changed rule %s: limit %s, warn ahead %s s, %s", session.user.username, kind, threshold, horizon_s,
             "on" if enabled else "off")
    return next(r for r in describe(engine, request.app.state.store) if r["kind"] == kind)


@router.delete("/{kind}")
def reset(request: Request, kind: str = Kind, session: Session = Depends(require_admin)) -> dict:
    engine: IncidentEngine = request.app.state.engine
    if not any(rule_kind(r) == kind for r in engine.current_rules()):
        raise HTTPException(404, "No such rule.")
    request.app.state.store.delete_rule_setting(kind)
    engine.reload_settings()
    log.info("%s reset rule %s to its defaults", session.user.username, kind)
    return next(r for r in describe(engine, request.app.state.store) if r["kind"] == kind)
