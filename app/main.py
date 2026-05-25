"""Aplicación FastAPI: rutas web + API + scheduler."""
import logging
import os
from contextlib import asynccontextmanager
from pathlib import Path

from apscheduler.schedulers.asyncio import AsyncIOScheduler
from apscheduler.triggers.cron import CronTrigger
from apscheduler.triggers.interval import IntervalTrigger
from fastapi import FastAPI, Request, HTTPException
from fastapi.responses import HTMLResponse, JSONResponse
from fastapi.templating import Jinja2Templates

from app.config import settings
from app.db import init_db, get_conn
from app.poller import poll_once
from app.retention import daily_maintenance

# Logging
logging.basicConfig(
    level=getattr(logging, settings.log_level.upper(), logging.INFO),
    format="%(asctime)s %(levelname)s %(name)s :: %(message)s",
)
logger = logging.getLogger("dashboard")

# Set TZ from env if provided
if settings.tz:
    os.environ["TZ"] = settings.tz

scheduler = AsyncIOScheduler(timezone="UTC")
templates = Jinja2Templates(directory=str(Path(__file__).parent / "templates"))


@asynccontextmanager
async def lifespan(app: FastAPI):
    init_db()
    logger.info(f"Starting scheduler. Poll every {settings.poll_interval_seconds}s")

    # Job de polling
    scheduler.add_job(
        poll_once,
        IntervalTrigger(seconds=settings.poll_interval_seconds),
        id="poller",
        replace_existing=True,
        max_instances=1,
        coalesce=True,
    )

    # Job de mantenimiento diario a las 03:00 UTC
    scheduler.add_job(
        daily_maintenance,
        CronTrigger(hour=3, minute=0),
        id="maintenance",
        replace_existing=True,
        max_instances=1,
    )

    scheduler.start()

    # Primer poll inmediato para no esperar el intervalo en el arranque
    try:
        await poll_once()
    except Exception as e:
        logger.error(f"Initial poll failed: {e}")

    yield
    scheduler.shutdown(wait=False)


app = FastAPI(title="Cloudflared Tunnels Dashboard", lifespan=lifespan)


# ==========================
# Rutas web (HTML)
# ==========================

@app.get("/", response_class=HTMLResponse)
async def index(request: Request):
    return templates.TemplateResponse("index.html", {"request": request})


@app.get("/tunnel/{tunnel_id}", response_class=HTMLResponse)
async def tunnel_detail_page(request: Request, tunnel_id: str):
    with get_conn() as conn:
        row = conn.execute("SELECT * FROM tunnels WHERE id = ?", (tunnel_id,)).fetchone()
    if not row:
        raise HTTPException(404, "Túnel no encontrado")
    return templates.TemplateResponse("tunnel.html", {"request": request, "tunnel_id": tunnel_id})


# ==========================
# Rutas API (JSON)
# ==========================

@app.get("/api/summary")
async def api_summary():
    """Contadores de estados + lista completa de túneles."""
    with get_conn() as conn:
        rows = conn.execute(
            """
            SELECT id, name, current_status, connections_count, last_seen_at
            FROM tunnels
            WHERE deleted_at IS NULL
            ORDER BY name COLLATE NOCASE ASC
            """
        ).fetchall()

        counts = {"healthy": 0, "degraded": 0, "down": 0, "inactive": 0, "unknown": 0}
        tunnels = []
        for r in rows:
            status = r["current_status"] or "unknown"
            counts[status] = counts.get(status, 0) + 1
            tunnels.append({
                "id": r["id"],
                "name": r["name"],
                "status": status,
                "connections": r["connections_count"],
                "last_seen_at": r["last_seen_at"],
            })

        last_poll = conn.execute(
            "SELECT MAX(checked_at) as t FROM checks"
        ).fetchone()

    return {
        "counts": counts,
        "tunnels": tunnels,
        "total": len(tunnels),
        "last_poll": last_poll["t"] if last_poll else None,
    }


@app.get("/api/tunnel/{tunnel_id}")
async def api_tunnel_detail(tunnel_id: str):
    with get_conn() as conn:
        tunnel = conn.execute(
            "SELECT * FROM tunnels WHERE id = ?", (tunnel_id,)
        ).fetchone()
        if not tunnel:
            raise HTTPException(404, "Túnel no encontrado")

        events = conn.execute(
            """
            SELECT occurred_at, from_status, to_status
            FROM events
            WHERE tunnel_id = ?
            ORDER BY occurred_at DESC
            LIMIT 100
            """,
            (tunnel_id,),
        ).fetchall()

        uptime = conn.execute(
            """
            SELECT day, healthy_seconds, degraded_seconds, down_seconds, inactive_seconds, incidents, total_checks
            FROM uptime_daily
            WHERE tunnel_id = ?
            ORDER BY day DESC
            LIMIT 30
            """,
            (tunnel_id,),
        ).fetchall()

    return {
        "tunnel": {
            "id": tunnel["id"],
            "name": tunnel["name"],
            "status": tunnel["current_status"],
            "connections": tunnel["connections_count"],
            "created_at": tunnel["created_at"],
            "last_seen_at": tunnel["last_seen_at"],
            "metadata": tunnel["metadata_json"],
        },
        "events": [
            {
                "occurred_at": e["occurred_at"],
                "from_status": e["from_status"],
                "to_status": e["to_status"],
            }
            for e in events
        ],
        "uptime_daily": [
            {
                "day": u["day"],
                "healthy_seconds": u["healthy_seconds"],
                "degraded_seconds": u["degraded_seconds"],
                "down_seconds": u["down_seconds"],
                "inactive_seconds": u["inactive_seconds"],
                "incidents": u["incidents"],
                "total_checks": u["total_checks"],
            }
            for u in uptime
        ],
    }


@app.get("/healthz")
async def healthz():
    """Endpoint de salud para el HEALTHCHECK del Dockerfile."""
    try:
        with get_conn() as conn:
            conn.execute("SELECT 1").fetchone()
        return JSONResponse({"status": "ok"})
    except Exception as e:
        return JSONResponse({"status": "error", "detail": str(e)}, status_code=503)
