"""Poller: consulta Cloudflare API, persiste, detecta cambios y dispara alertas."""
import json
import logging
from datetime import datetime, timezone
from typing import Any

from app.cloudflare import CloudflareClient, normalize_status
from app.config import settings
from app.db import get_conn
from app.alerts import process_pending_alerts

logger = logging.getLogger(__name__)


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def derive_status(tunnel: dict[str, Any]) -> tuple[str, int]:
    """Determina el estado y cantidad de conexiones de un túnel.

    Cloudflare devuelve el campo 'status' directamente. Si no está, lo derivamos
    a partir de las conexiones activas.
    """
    raw_status = normalize_status(tunnel.get("status"))
    connections = tunnel.get("connections", []) or []
    conn_count = len(connections)

    if raw_status != "unknown":
        return raw_status, conn_count

    # Fallback: derivar por conexiones
    if conn_count == 0:
        # Sin conexiones, puede ser inactive o down
        return "inactive" if tunnel.get("conns_active_at") is None else "down", 0
    return "healthy", conn_count


async def poll_once() -> None:
    """Un ciclo completo de polling. Llamado por el scheduler."""
    started = datetime.now(timezone.utc)
    logger.debug("Polling Cloudflare...")

    client = CloudflareClient()
    try:
        tunnels = await client.list_tunnels()
    except Exception as e:
        logger.error(f"Poll failed: {e}")
        return

    now_iso = _now_iso()
    new_events: list[tuple[str, str, str | None, str]] = []

    with get_conn() as conn:
        # Cargar estados actuales conocidos en una sola query
        existing = {
            row["id"]: row["current_status"]
            for row in conn.execute("SELECT id, current_status FROM tunnels").fetchall()
        }

        for t in tunnels:
            tunnel_id = t.get("id")
            tunnel_name = t.get("name", "(sin nombre)")
            if not tunnel_id:
                continue

            status, conn_count = derive_status(t)
            previous_status = existing.get(tunnel_id)

            # Upsert del túnel
            conn.execute(
                """
                INSERT INTO tunnels (id, name, account_tag, created_at, deleted_at, last_seen_at, current_status, connections_count, metadata_json)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(id) DO UPDATE SET
                    name = excluded.name,
                    deleted_at = excluded.deleted_at,
                    last_seen_at = excluded.last_seen_at,
                    current_status = excluded.current_status,
                    connections_count = excluded.connections_count,
                    metadata_json = excluded.metadata_json
                """,
                (
                    tunnel_id,
                    tunnel_name,
                    t.get("account_tag"),
                    t.get("created_at"),
                    t.get("deleted_at"),
                    now_iso,
                    status,
                    conn_count,
                    json.dumps({"connections": t.get("connections", [])}, default=str),
                ),
            )

            # Check crudo
            conn.execute(
                "INSERT INTO checks (tunnel_id, checked_at, status, connections_count) VALUES (?, ?, ?, ?)",
                (tunnel_id, now_iso, status, conn_count),
            )

            # Detectar cambio de estado
            if previous_status is None:
                # Primera vez que vemos este túnel: registramos evento "inicial" solo si está mal
                if status in ("down", "degraded"):
                    new_events.append((tunnel_id, tunnel_name, None, status))
            elif previous_status != status:
                new_events.append((tunnel_id, tunnel_name, previous_status, status))

        # Insertar los eventos en bulk
        for tunnel_id, tunnel_name, from_status, to_status in new_events:
            conn.execute(
                """
                INSERT INTO events (tunnel_id, tunnel_name, occurred_at, from_status, to_status)
                VALUES (?, ?, ?, ?, ?)
                """,
                (tunnel_id, tunnel_name, now_iso, from_status, to_status),
            )

        conn.commit()

    if new_events:
        logger.info(f"Detected {len(new_events)} status change(s)")

    # Procesar alertas pendientes (incluyendo las recién creadas + las que estaban en debounce)
    try:
        process_pending_alerts()
    except Exception as e:
        logger.error(f"Error processing alerts: {e}")

    elapsed = (datetime.now(timezone.utc) - started).total_seconds()
    logger.debug(f"Poll done in {elapsed:.2f}s ({len(tunnels)} tunnels)")
