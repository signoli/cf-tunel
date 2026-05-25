"""Job diario: purga checks viejos y calcula uptime del día anterior."""
import logging
from datetime import datetime, timedelta, timezone

from app.config import settings
from app.db import get_conn

logger = logging.getLogger(__name__)


def daily_maintenance() -> None:
    """Corre una vez por día. Idempotente."""
    cutoff = datetime.now(timezone.utc) - timedelta(days=settings.checks_retention_days)
    cutoff_iso = cutoff.isoformat()

    with get_conn() as conn:
        # 1. Calcular uptime del día anterior (idempotente: REPLACE)
        yesterday = (datetime.now(timezone.utc) - timedelta(days=1)).date()
        _calculate_uptime_for_day(conn, yesterday)

        # 2. Purgar checks viejos
        cur = conn.execute("DELETE FROM checks WHERE checked_at < ?", (cutoff_iso,))
        deleted = cur.rowcount
        conn.commit()

        # 3. Vacuum ocasional para recuperar espacio (semanal: lunes)
        if datetime.now(timezone.utc).weekday() == 0:
            conn.execute("VACUUM")

    logger.info(f"Maintenance done. Deleted {deleted} old check rows. Uptime calculated for {yesterday}.")


def _calculate_uptime_for_day(conn, day) -> None:
    """Calcula uptime agregado por túnel para un día específico."""
    day_str = day.isoformat()
    start = f"{day_str}T00:00:00+00:00"
    end = f"{day_str}T23:59:59+00:00"

    # Obtener todos los checks del día agrupados por túnel
    rows = conn.execute(
        """
        SELECT tunnel_id, status, COUNT(*) as cnt
        FROM checks
        WHERE checked_at >= ? AND checked_at <= ?
        GROUP BY tunnel_id, status
        """,
        (start, end),
    ).fetchall()

    # Cantidad de incidentes por túnel (eventos a down/degraded)
    incident_rows = conn.execute(
        """
        SELECT tunnel_id, COUNT(*) as cnt
        FROM events
        WHERE occurred_at >= ? AND occurred_at <= ?
          AND to_status IN ('down', 'degraded')
        GROUP BY tunnel_id
        """,
        (start, end),
    ).fetchall()
    incidents_map = {r["tunnel_id"]: r["cnt"] for r in incident_rows}

    # Agrupar por túnel
    by_tunnel: dict[str, dict[str, int]] = {}
    for row in rows:
        tid = row["tunnel_id"]
        if tid not in by_tunnel:
            by_tunnel[tid] = {
                "healthy": 0, "degraded": 0, "down": 0,
                "inactive": 0, "unknown": 0, "total": 0,
            }
        status = row["status"] if row["status"] in by_tunnel[tid] else "unknown"
        by_tunnel[tid][status] += row["cnt"]
        by_tunnel[tid]["total"] += row["cnt"]

    # Convertir conteo de checks a segundos aproximados (cada check = poll_interval segundos)
    interval = settings.poll_interval_seconds
    for tid, counts in by_tunnel.items():
        conn.execute(
            """
            INSERT OR REPLACE INTO uptime_daily
                (tunnel_id, day, healthy_seconds, degraded_seconds, down_seconds, inactive_seconds, unknown_seconds, total_checks, incidents)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                tid,
                day_str,
                counts["healthy"] * interval,
                counts["degraded"] * interval,
                counts["down"] * interval,
                counts["inactive"] * interval,
                counts["unknown"] * interval,
                counts["total"],
                incidents_map.get(tid, 0),
            ),
        )
