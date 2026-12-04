"""Harness Unified Web UI backend.

Every endpoint is defensive: a broken subsystem returns a structured error payload for
its own panel and never takes the server down. The SPA is served from disk so the page
renders even when the harness failed to construct.
"""

from __future__ import annotations

import asyncio
import time
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

import httpx
from fastapi import FastAPI, HTTPException, Request, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles

from harness.core.config import get_config
from harness.core.event_relay import forward_journal, journal_writer
from harness.core.events import bus as event_bus
from harness.runtime import Harness

STATIC_DIR = Path(__file__).resolve().parent / "static"


def _err(exc: BaseException) -> dict[str, Any]:
    return {"ok": False, "error": f"{type(exc).__name__}: {exc}"}


async def _hermes_reachable(url: str, timeout: float = 2.0) -> dict[str, Any]:
    try:
        async with httpx.AsyncClient(timeout=timeout) as client:
            response = await client.get(url)
        return {"reachable": True, "status_code": response.status_code, "url": url}
    except Exception as exc:  # noqa: BLE001 - a missing dashboard is an honest state
        return {"reachable": False, "url": url, "error": f"{type(exc).__name__}: {exc}"}


def create_app(harness: Harness | None = None) -> FastAPI:
    state: dict[str, Any] = {
        "harness": harness,
        "error": "" if harness is not None else "harness not constructed yet",
    }

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        relay_task: asyncio.Task[None] | None = None
        if state["harness"] is None:
            try:
                state["harness"] = Harness(get_config())
                state["error"] = ""
            except Exception as exc:  # noqa: BLE001 - UI must still serve
                state["error"] = f"harness construction failed: {type(exc).__name__}: {exc}"
        if state["harness"] is not None:
            try:
                await state["harness"].start()
            except Exception as exc:  # noqa: BLE001
                state["error"] = f"harness start failed: {type(exc).__name__}: {exc}"
        app.state.harness_state = state
        # Gateway events arrive through the shared journal; republish them on this
        # process's bus so they reach the WebSocket feed and /api/proactive.
        relay_task = asyncio.create_task(
            forward_journal(journal_writer(get_config().state_dir), event_bus)
        )
        try:
            yield
        finally:
            if relay_task is not None:
                relay_task.cancel()
                try:
                    await relay_task
                except (asyncio.CancelledError, Exception):  # noqa: BLE001
                    pass
            if state["harness"] is not None:
                try:
                    await asyncio.wait_for(state["harness"].stop(), timeout=10)
                except Exception:  # noqa: BLE001
                    pass

    app = FastAPI(title="Proactive AI Agent Harness", version="1.0.0", lifespan=lifespan)
    app.state.harness_state = state

    @app.middleware("http")
    async def _revalidate_static(request: Request, call_next):
        """Assets are edited in place, so make browsers revalidate instead of heuristically caching."""
        response = await call_next(request)
        if not request.url.path.startswith("/api/"):
            response.headers["Cache-Control"] = "no-cache"
        return response

    def h() -> Harness:
        current = state["harness"]
        if current is None:
            raise HTTPException(status_code=503, detail=state["error"] or "harness unavailable")
        return current

    # -- page ----------------------------------------------------------
    @app.get("/", include_in_schema=False)
    async def index() -> FileResponse:
        return FileResponse(STATIC_DIR / "index.html")

    @app.get("/favicon.svg", include_in_schema=False)
    async def favicon() -> FileResponse:
        return FileResponse(STATIC_DIR / "favicon.svg")

    # -- health / overview --------------------------------------------
    @app.get("/api/health")
    async def health() -> dict[str, Any]:
        cfg = get_config()
        hermes = await _hermes_reachable(cfg.hermes_url)
        payload: dict[str, Any] = {
            "ok": state["harness"] is not None and not state["error"],
            "error": state["error"],
            "ts": time.time(),
            "ports": {"hermes": cfg.hermes_port, "ui": cfg.ui_port, "gateway": cfg.gateway_port},
            "hermes_home": str(cfg.hermes_home),
            "workspace": str(cfg.workspace),
            "hermes": hermes,
            "ws_subscribers": event_bus.subscribers,
        }
        return payload

    @app.get("/api/overview")
    async def overview() -> dict[str, Any]:
        try:
            hx = h()
            data = hx.snapshot()
            data["ok"] = True
            data["hermes"] = await _hermes_reachable(hx.config.hermes_url)
            return data
        except HTTPException:
            return {"ok": False, "error": state["error"]}
        except Exception as exc:  # noqa: BLE001
            return _err(exc)

    # -- integrations --------------------------------------------------
    @app.get("/api/integrations")
    async def integrations() -> dict[str, Any]:
        try:
            hx = h()
            return {
                "ok": True,
                "rows": hx.supervisor.snapshot(),
                "summary": hx.supervisor.summary(),
            }
        except HTTPException:
            return {"ok": False, "rows": [], "error": state["error"]}
        except Exception as exc:  # noqa: BLE001
            return {"ok": False, "rows": [], **_err(exc)}

    @app.post("/api/integrations/sweep")
    async def sweep() -> dict[str, Any]:
        try:
            hx = h()
            rows = await asyncio.wait_for(hx.supervisor.sweep(), timeout=120)
            hx.bus.publish("ui.sweep", {"rows": len(rows)}, source="ui")
            return {"ok": True, "rows": rows, "summary": hx.supervisor.summary()}
        except Exception as exc:  # noqa: BLE001
            return _err(exc)

    @app.post("/api/integrations/{integration_id}/self-test")
    async def self_test(integration_id: str) -> dict[str, Any]:
        try:
            hx = h()
            result = await asyncio.wait_for(
                hx.supervisor.self_test(integration_id), timeout=60
            )
            return {"ok": bool(result.get("ok")), "result": result}
        except KeyError:
            return {"ok": False, "error": f"unknown integration {integration_id}"}
        except Exception as exc:  # noqa: BLE001
            return _err(exc)

    @app.post("/api/integrations/{integration_id}/action")
    async def integration_action(integration_id: str, request: Request) -> dict[str, Any]:
        try:
            body = await request.json()
        except Exception:  # noqa: BLE001
            body = {}
        action = str(body.get("action", "probe"))
        kwargs = body.get("kwargs") or {}
        try:
            hx = h()
            return await asyncio.wait_for(
                hx.supervisor.run(integration_id, action, **kwargs), timeout=90
            )
        except KeyError:
            return {"ok": False, "error": f"unknown integration {integration_id}"}
        except Exception as exc:  # noqa: BLE001
            return _err(exc)

    # -- approvals -----------------------------------------------------
    @app.get("/api/approvals")
    async def approvals(status: str | None = None) -> dict[str, Any]:
        try:
            hx = h()
            items = hx.approvals.list(status=status, limit=200)
            return {
                "ok": True,
                "proposals": items,
                "items": items,
                "counts": hx.approvals.counts(),
            }
        except HTTPException:
            return {"ok": False, "items": [], "counts": {}, "error": state["error"]}
        except Exception as exc:  # noqa: BLE001
            return {"ok": False, "items": [], "counts": {}, **_err(exc)}

    @app.post("/api/approvals/{proposal_id}/{decision}")
    async def decide(proposal_id: str, decision: str, request: Request) -> dict[str, Any]:
        if decision not in ("approve", "reject", "rollback"):
            raise HTTPException(status_code=400, detail="decision must be approve|reject|rollback")
        try:
            body = await request.json()
        except Exception:  # noqa: BLE001
            body = {}
        actor = str(body.get("actor", "operator"))
        note = str(body.get("note", ""))
        try:
            hx = h()
            if decision == "rollback":
                proposal = await hx.approvals.rollback(proposal_id, actor=actor)
            else:
                proposal = await hx.approvals.decide(
                    proposal_id, approve=decision == "approve", actor=actor, note=note
                )
            key = str((proposal.payload or {}).get("key", ""))
            if key:
                try:
                    hx.priority.engage(key, approved=decision == "approve")
                except Exception:  # noqa: BLE001 - weighting must not fail a decision
                    pass
            hx.bus.publish(
                "ui.approval",
                {"id": proposal_id, "decision": decision, "status": proposal.status},
                source="ui",
                severity="info" if decision == "approve" else "warn",
            )
            return {"ok": True, "proposal": proposal.as_dict(),
                    "counts": hx.approvals.counts()}
        except KeyError:
            return {"ok": False, "error": f"unknown proposal {proposal_id}"}
        except ValueError as exc:
            return {"ok": False, "error": str(exc)}
        except Exception as exc:  # noqa: BLE001
            return _err(exc)

    # -- proactive -----------------------------------------------------
    @app.get("/api/proactive")
    async def proactive() -> dict[str, Any]:
        try:
            hx = h()
            payload = hx.service.snapshot()
            payload["ok"] = True
            payload["events"] = event_bus.recent(100)
            payload["priority"] = hx.priority.snapshot(limit=12)
            return payload
        except HTTPException:
            return {"ok": False, "error": state["error"], "events": event_bus.recent(100)}
        except Exception as exc:  # noqa: BLE001
            return {"ok": False, "events": event_bus.recent(100), **_err(exc)}

    @app.post("/api/proactive/tick")
    async def proactive_tick(request: Request) -> dict[str, Any]:
        try:
            body = await request.json()
        except Exception:  # noqa: BLE001
            body = {}
        dry_run = bool(body.get("dry_run", True))
        try:
            hx = h()
            result = await asyncio.wait_for(hx.proactive.tick(dry_run=dry_run), timeout=90)
            return {"ok": True, "result": result}
        except Exception as exc:  # noqa: BLE001
            return _err(exc)

    @app.post("/api/proactive/trigger")
    async def proactive_trigger() -> dict[str, Any]:
        try:
            hx = h()
            hx.service.trigger()
            return {"ok": True, "queued": True}
        except Exception as exc:  # noqa: BLE001
            return _err(exc)

    # -- governance ----------------------------------------------------
    @app.get("/api/governance")
    async def governance() -> dict[str, Any]:
        try:
            hx = h()
            payload = hx.governance.snapshot()
            payload["ok"] = True
            payload["router"] = hx.router.snapshot()
            return payload
        except HTTPException:
            return {"ok": False, "error": state["error"]}
        except Exception as exc:  # noqa: BLE001
            return _err(exc)

    @app.post("/api/governance/pause")
    async def pause(request: Request) -> dict[str, Any]:
        try:
            body = await request.json()
        except Exception:  # noqa: BLE001
            body = {}
        paused = bool(body.get("paused", True))
        reason = str(body.get("reason", ""))
        actor = str(body.get("actor", "operator"))
        try:
            hx = h()
            kill = hx.governance.set_paused(paused, reason=reason, actor=actor)
            hx.bus.publish(
                "governance.killswitch",
                {"paused": paused, "reason": reason, "actor": actor},
                source="ui",
                severity="warn" if paused else "info",
            )
            return {"ok": True, "kill_switch": kill.as_dict()}
        except Exception as exc:  # noqa: BLE001
            return _err(exc)

    @app.post("/api/governance/spend")
    async def spend(request: Request) -> dict[str, Any]:
        try:
            body = await request.json()
        except Exception:  # noqa: BLE001
            body = {}
        try:
            amount = float(body.get("amount_usd", 0))
        except (TypeError, ValueError):
            return {"ok": False, "error": "amount_usd must be numeric"}
        try:
            hx = h()
            snapshot = hx.governance.record_spend(
                amount, str(body.get("label", "manual entry")), str(body.get("model", ""))
            )
            return {"ok": True, "budget": snapshot}
        except Exception as exc:  # noqa: BLE001
            return _err(exc)

    @app.get("/api/audit")
    async def audit(limit: int = 200) -> dict[str, Any]:
        try:
            hx = h()
            ok, detail = hx.governance.audit.verify_chain()
            return {"ok": True, "chain_ok": ok, "detail": detail,
                    "records": hx.governance.audit.read(limit=max(1, min(limit, 500)))}
        except Exception as exc:  # noqa: BLE001
            return {"ok": False, "records": [], **_err(exc)}

    # -- memory / evals / router --------------------------------------
    @app.get("/api/memory")
    async def memory_search(q: str = "", limit: int = 20) -> dict[str, Any]:
        try:
            hx = h()
            rows = (
                hx.memory.recall(q, limit=limit) if q.strip()
                else hx.memory.recent(limit=limit)
            )
            return {"ok": True, "stats": hx.memory.stats(),
                    "rows": [row.as_dict() for row in rows]}
        except Exception as exc:  # noqa: BLE001
            return {"ok": False, "rows": [], **_err(exc)}

    @app.post("/api/memory")
    async def memory_write(request: Request) -> dict[str, Any]:
        try:
            body = await request.json()
        except Exception:  # noqa: BLE001
            body = {}
        try:
            hx = h()
            memory_id = hx.memory.remember(
                str(body.get("text", "")),
                kind=str(body.get("kind", "note")),
                tags=list(body.get("tags") or []),
            )
            return {"ok": True, "id": memory_id}
        except ValueError as exc:
            return {"ok": False, "error": str(exc)}
        except Exception as exc:  # noqa: BLE001
            return _err(exc)

    @app.get("/api/evals/run")
    async def evals_run() -> dict[str, Any]:
        try:
            hx = h()
            result = await asyncio.to_thread(hx.evals.run)
            hx.bus.publish(
                "evals.result",
                {"passed": result["passed"], "failed": result["failed"], "ok": result["ok"]},
                source="evals",
                severity="info" if result["ok"] else "warn",
            )
            return {"ok": True, "suite": result}
        except Exception as exc:  # noqa: BLE001
            return _err(exc)

    @app.get("/api/router/preview")
    async def router_preview(strength: int = 1) -> dict[str, Any]:
        try:
            hx = h()
            route = hx.router.route(strength=strength)
            return {"ok": True, "route": route.as_dict(),
                    "providers": hx.router.providers_configured()}
        except Exception as exc:  # noqa: BLE001
            return _err(exc)

    # -- websocket feed ------------------------------------------------
    @app.websocket("/ws")
    async def ws_feed(websocket: WebSocket) -> None:
        await websocket.accept()
        queue = event_bus.subscribe()
        try:
            await websocket.send_json({"type": "history", "events": event_bus.recent(80)})
            while True:
                try:
                    event = await asyncio.wait_for(queue.get(), timeout=20)
                    await websocket.send_json({"type": "event", "event": event.as_dict()})
                except asyncio.TimeoutError:
                    await websocket.send_json({"type": "ping", "ts": time.time()})
        except WebSocketDisconnect:
            pass
        except Exception:  # noqa: BLE001 - a dropped socket is not a server error
            pass
        finally:
            event_bus.unsubscribe(queue)

    app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")
    return app


app = create_app()


@app.exception_handler(Exception)
async def _unhandled(request: Request, exc: Exception) -> JSONResponse:  # pragma: no cover
    return JSONResponse(status_code=500, content={"ok": False, "error": str(exc)})
