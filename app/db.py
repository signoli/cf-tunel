"""Manejo de SQLite: schema, conexión y queries."""
import sqlite3
import logging
from contextlib import contextmanager
from pathlib import Path
from typing import Iterator

from app.config import settings

logger = logging.getLogger(__name__)


SCHEMA = """
CREATE TABLE IF NOT EXISTS tunnels (
    id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    account_tag TEXT,
    created_at TEXT,
    deleted_at TEXT,
    last_seen_at TEXT,
    current_status TEXT,
    connections_count INTEGER DEFAULT 0,
    metadata_json TEXT
);

CREATE INDEX IF NOT EXISTS idx_tunnels_status ON tunnels(current_status);
CREATE INDEX IF NOT EXISTS idx_tunnels_name ON tunnels(name);

-- Cada poll individual. Retención: CHECKS_RETENTION_DAYS.
CREATE TABLE IF NOT EXISTS checks (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    tunnel_id TEXT NOT NULL,
    checked_at TEXT NOT NULL,
    status TEXT NOT NULL,
    connections_count INTEGER NOT NULL DEFAULT 0,
    FOREIGN KEY (tunnel_id) REFERENCES tunnels(id)
);

CREATE INDEX IF NOT EXISTS idx_checks_tunnel_time ON checks(tunnel_id, checked_at DESC);
CREATE INDEX IF NOT EXISTS idx_checks_time ON checks(checked_at);

-- Cambios de estado. Retención: PERMANENTE.
CREATE TABLE IF NOT EXISTS events (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    tunnel_id TEXT NOT NULL,
    tunnel_name TEXT NOT NULL,
    occurred_at TEXT NOT NULL,
    from_status TEXT,
    to_status TEXT NOT NULL,
    notified_at TEXT,
    FOREIGN KEY (tunnel_id) REFERENCES tunnels(id)
);

CREATE INDEX IF NOT EXISTS idx_events_tunnel ON events(tunnel_id, occurred_at DESC);
CREATE INDEX IF NOT EXISTS idx_events_time ON events(occurred_at DESC);
CREATE INDEX IF NOT EXISTS idx_events_unnotified ON events(notified_at) WHERE notified_at IS NULL;

-- Resumen por túnel/día. Retención: PERMANENTE.
CREATE TABLE IF NOT EXISTS uptime_daily (
    tunnel_id TEXT NOT NULL,
    day TEXT NOT NULL,
    healthy_seconds INTEGER NOT NULL DEFAULT 0,
    degraded_seconds INTEGER NOT NULL DEFAULT 0,
    down_seconds INTEGER NOT NULL DEFAULT 0,
    inactive_seconds INTEGER NOT NULL DEFAULT 0,
    unknown_seconds INTEGER NOT NULL DEFAULT 0,
    total_checks INTEGER NOT NULL DEFAULT 0,
    incidents INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (tunnel_id, day)
);

CREATE INDEX IF NOT EXISTS idx_uptime_day ON uptime_daily(day DESC);

-- Estado para debounce/agrupación/rate limit de alertas (in-memory hubiera sido frágil entre restarts).
CREATE TABLE IF NOT EXISTS alert_state (
    tunnel_id TEXT PRIMARY KEY,
    last_alert_sent_at TEXT,
    pending_down_since TEXT,
    last_known_status TEXT
);
"""


def init_db() -> None:
    """Crea las tablas si no existen y aplica PRAGMAs de performance."""
    Path(settings.database_path).parent.mkdir(parents=True, exist_ok=True)
    with get_conn() as conn:
        # WAL para mejor concurrencia lectura/escritura
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA synchronous=NORMAL")
        conn.execute("PRAGMA foreign_keys=ON")
        conn.executescript(SCHEMA)
        conn.commit()
    logger.info(f"Database initialized at {settings.database_path}")


@contextmanager
def get_conn() -> Iterator[sqlite3.Connection]:
    """Context manager para una conexión SQLite con row_factory."""
    conn = sqlite3.connect(settings.database_path, timeout=10.0)
    conn.row_factory = sqlite3.Row
    try:
        yield conn
    finally:
        conn.close()
