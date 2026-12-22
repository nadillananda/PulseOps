"""Hosts: this machine plus remote agents. Admins add agents; agents send metrics with their token."""
import logging
import socket
import sys
import time
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Path, Request, Response

from pulseops.accounts import Session
from pulseops.agents import (MAX_SAMPLE_AGE_S, METRICS, MIN_GAP_S, OFFLINE_AFTER_S, AgentError, Agents, clean_samples,
                              metric)
from pulseops.web.deps import require_admin, require_user
from pulseops.web.schemas import AgentCreateIn, AgentUpdateIn, IngestIn
from pulseops.web.security import client_ip

router = APIRouter(prefix="/api", tags=["hosts"])
log = logging.getLogger("pulseops.web.agents")

AgentId = Path(..., ge=1, le=2 ** 53)
MAX_METRICS_PER_SAMPLE = len(METRICS)
SUMMARY = ("cpu.percent", "mem.percent", "disk.percent")


def _value(latest: dict, name: str, now: float) -> Optional[float]:
    point = latest.get(name)
    return point["value"] if point and now - point["ts"] <= MAX_SAMPLE_AGE_S else None


@router.get("/hosts")
def hosts(request: Request, _: Session = Depends(require_user)) -> list:
    """Every host with its status and latest CPU, memory and disk. Readable by everyone signed in."""
    store, agents, now = request.app.state.store, request.app.state.agents, time.time()
    latest = store.latest()
    here_ts = latest.get("cpu.percent", {}).get("ts")
    demo = request.app.state.settings.simulate
    out = [{
        "id": None, "name": "demo-machine" if demo else socket.gethostname().split(".")[0][:40] or "this machine",
        "local": True,
        "platform": sys.platform, "enabled": True, "last_seen_ts": here_ts,
        "status": "online" if here_ts and now - here_ts <= OFFLINE_AFTER_S else "no data",
        **{key: _value(latest, key, now) for key in SUMMARY},
    }]
    for agent in agents.list():
        seen = agent["last_seen_ts"]
        status = ("disabled" if not agent["enabled"] else "waiting" if seen is None
                  else "online" if now - seen <= OFFLINE_AFTER_S else "offline")
        out.append({"id": agent["id"], "name": agent["name"], "local": False, "platform": agent["platform"],
                    "enabled": bool(agent["enabled"]), "last_seen_ts": seen, "status": status,
                    **{key: _value(latest, metric(agent["name"], key), now) for key in SUMMARY}})
    return out


# Admins: adding, switching off, new token, removing


@router.get("/agents")
def list_agents(request: Request, _: Session = Depends(require_admin)) -> list:
    return request.app.state.agents.list()


@router.post("/agents", status_code=201)
def create_agent(request: Request, body: AgentCreateIn, session: Session = Depends(require_admin)) -> dict:
    try:
        agent, token = request.app.state.agents.create(body.name, session.user.username)
    except AgentError as exc:
        raise HTTPException(400, str(exc)) from None
    log.info("%s added host %s", session.user.username, agent["name"])
    return {"agent": agent, "token": token}  # the only time the token is shown


@router.patch("/agents/{agent_id}")
def update_agent(request: Request, body: AgentUpdateIn, agent_id: int = AgentId,
                 session: Session = Depends(require_admin)) -> dict:
    agents: Agents = request.app.state.agents
    agent = _agent(agents, agent_id)
    agents.set_enabled(agent_id, body.enabled)
    log.info("%s switched host %s %s", session.user.username, agent["name"], "on" if body.enabled else "off")
    return agents.get(agent_id)


@router.post("/agents/{agent_id}/token")
def new_token(request: Request, agent_id: int = AgentId, session: Session = Depends(require_admin)) -> dict:
    agents: Agents = request.app.state.agents
    agent = _agent(agents, agent_id)
    token = agents.new_token(agent_id)
    log.info("%s made a new token for host %s; the old one no longer works", session.user.username, agent["name"])
    return {"agent": agent, "token": token}


@router.delete("/agents/{agent_id}", status_code=204)
def delete_agent(request: Request, agent_id: int = AgentId, session: Session = Depends(require_admin)) -> Response:
    agents: Agents = request.app.state.agents
    agent = _agent(agents, agent_id)
    agents.delete(agent_id)
    log.info("%s removed host %s", session.user.username, agent["name"])
    return Response(status_code=204)


def _agent(agents: Agents, agent_id: int) -> dict:
    agent = agents.get(agent_id)
    if agent is None:
        raise HTTPException(404, "No such host.")
    return agent


# Agents sending metrics. No cookies here: the agent's token is its only credential.


@router.post("/agents/ingest", status_code=204)
def ingest(request: Request, body: IngestIn) -> Response:
    auth = request.headers.get("authorization", "")
    scheme, _, token = auth.partition(" ")
    agents: Agents = request.app.state.agents
    agent = agents.by_token(token.strip()) if scheme.lower() == "bearer" else None
    if agent is None:
        raise HTTPException(401, "Invalid agent token.", headers={"WWW-Authenticate": "Bearer"})
    if not agent["enabled"]:
        raise HTTPException(403, "This host is switched off in PulseOps.")
    now = time.time()
    last = request.app.state.agent_last_ingest.get(agent["id"])
    if last is not None and now - last < MIN_GAP_S:
        raise HTTPException(429, "Too many requests; send at most once a second.")
    request.app.state.agent_last_ingest[agent["id"]] = now
    if any(len(s.metrics) > MAX_METRICS_PER_SAMPLE for s in body.samples):
        raise HTTPException(422, "Too many metrics in one sample.")
    try:
        kept, dropped = clean_samples([s.model_dump() for s in body.samples], now)
    except AgentError as exc:
        raise HTTPException(422, str(exc)) from None
    store = request.app.state.store
    store.insert_many([(ts, metric(agent["name"], key), value) for ts, values in kept for key, value in values.items()])
    agents.seen(agent["id"], client_ip(request), body.platform, now)
    headers = {"X-PulseOps-Dropped": str(dropped)} if dropped else None
    return Response(status_code=204, headers=headers)
