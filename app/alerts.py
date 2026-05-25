"""Envío de alertas por email con debounce, agrupación, recovery y rate limit."""
import logging
import smtplib
from datetime import datetime, timezone, timedelta
from email.mime.multipart import MIMEMultipart
from email.mime.text import MIMEText
from typing import Any

from app.config import settings
from app.db import get_conn

logger = logging.getLogger(__name__)


def _now_utc() -> datetime:
    return datetime.now(timezone.utc)


def _iso(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).isoformat()


def _parse_iso(s: str) -> datetime:
    return datetime.fromisoformat(s)


def _send_smtp(subject: str, body_html: str, body_text: str) -> bool:
    """Envío crudo por SMTP. Devuelve True si se envió OK."""
    msg = MIMEMultipart("alternative")
    msg["Subject"] = subject
    msg["From"] = settings.smtp_from
    msg["To"] = settings.alert_to
    msg.attach(MIMEText(body_text, "plain", "utf-8"))
    msg.attach(MIMEText(body_html, "html", "utf-8"))

    try:
        if settings.smtp_port == 465:
            with smtplib.SMTP_SSL(settings.smtp_host, settings.smtp_port, timeout=20) as s:
                s.login(settings.smtp_username, settings.smtp_password)
                s.send_message(msg)
        else:
            with smtplib.SMTP(settings.smtp_host, settings.smtp_port, timeout=20) as s:
                s.ehlo()
                if settings.smtp_use_tls:
                    s.starttls()
                    s.ehlo()
                s.login(settings.smtp_username, settings.smtp_password)
                s.send_message(msg)
        logger.info(f"Alert email sent: {subject}")
        return True
    except Exception as e:
        logger.error(f"Failed to send alert email: {e}")
        return False


def process_pending_alerts() -> None:
    """Llamado por el poller después de cada ciclo.

    Recorre eventos no notificados y decide:
      - Si es una caída (->down/degraded): esperar debounce antes de alertar.
      - Si en ese tiempo el túnel volvió a healthy, no alertar (anti-flap).
      - Agrupar todas las caídas pendientes en un solo mail.
      - Aplicar rate limit por túnel.
      - Mandar mails de recovery cuando vuelven a healthy y hubo alerta previa.
    """
    now = _now_utc()
    debounce = timedelta(seconds=settings.alert_debounce_seconds)
    rate_limit = timedelta(seconds=settings.alert_rate_limit_seconds)

    with get_conn() as conn:
        # 1. Recolectar eventos pendientes
        rows = conn.execute(
            """
            SELECT id, tunnel_id, tunnel_name, occurred_at, from_status, to_status
            FROM events
            WHERE notified_at IS NULL
            ORDER BY occurred_at ASC
            """
        ).fetchall()

        if not rows:
            return

        down_events_to_send: list[dict[str, Any]] = []
        recovery_events_to_send: list[dict[str, Any]] = []
        events_to_mark_notified: list[int] = []
        events_to_discard: list[int] = []  # se "marcan" como notified para no reprocesar

        for row in rows:
            event_id = row["id"]
            tunnel_id = row["tunnel_id"]
            tunnel_name = row["tunnel_name"]
            occurred_at = _parse_iso(row["occurred_at"])
            from_status = row["from_status"]
            to_status = row["to_status"]

            # Caso 1: caída (a down o degraded)
            if to_status in ("down", "degraded"):
                # Verificar debounce
                if now - occurred_at < debounce:
                    # Todavía dentro de la ventana, esperar
                    continue

                # Verificar si en este intervalo el túnel ya volvió a healthy
                later = conn.execute(
                    """
                    SELECT to_status FROM events
                    WHERE tunnel_id = ?
                      AND occurred_at > ?
                      AND id != ?
                    ORDER BY occurred_at ASC
                    LIMIT 1
                    """,
                    (tunnel_id, row["occurred_at"], event_id),
                ).fetchone()

                if later and later["to_status"] == "healthy":
                    # Flap: descartar este evento de alerta
                    events_to_discard.append(event_id)
                    continue

                # Verificar rate limit
                state = conn.execute(
                    "SELECT last_alert_sent_at FROM alert_state WHERE tunnel_id = ?",
                    (tunnel_id,),
                ).fetchone()
                if state and state["last_alert_sent_at"]:
                    last_sent = _parse_iso(state["last_alert_sent_at"])
                    if now - last_sent < rate_limit:
                        # Aún no podemos volver a alertar, dejamos pendiente
                        continue

                down_events_to_send.append(
                    {
                        "id": event_id,
                        "tunnel_id": tunnel_id,
                        "tunnel_name": tunnel_name,
                        "occurred_at": occurred_at,
                        "from_status": from_status,
                        "to_status": to_status,
                    }
                )

            # Caso 2: recovery (a healthy desde algo malo)
            elif to_status == "healthy" and from_status in ("down", "degraded"):
                # Solo mandar recovery si previamente alertamos por esa caída
                state = conn.execute(
                    "SELECT last_alert_sent_at FROM alert_state WHERE tunnel_id = ?",
                    (tunnel_id,),
                ).fetchone()
                if not state or not state["last_alert_sent_at"]:
                    # Nunca alertamos, no hace falta recovery
                    events_to_discard.append(event_id)
                    continue

                # Calcular duración del incidente: desde el primer evento malo no recuperado
                first_bad = conn.execute(
                    """
                    SELECT occurred_at FROM events
                    WHERE tunnel_id = ?
                      AND to_status IN ('down', 'degraded')
                      AND occurred_at < ?
                    ORDER BY occurred_at DESC
                    LIMIT 1
                    """,
                    (tunnel_id, row["occurred_at"]),
                ).fetchone()
                incident_start = _parse_iso(first_bad["occurred_at"]) if first_bad else occurred_at
                duration = occurred_at - incident_start

                recovery_events_to_send.append(
                    {
                        "id": event_id,
                        "tunnel_id": tunnel_id,
                        "tunnel_name": tunnel_name,
                        "occurred_at": occurred_at,
                        "duration_seconds": int(duration.total_seconds()),
                    }
                )
            else:
                # Otros cambios (ej: inactive -> healthy, healthy -> inactive) los descartamos
                events_to_discard.append(event_id)

        # 2. Enviar mail agrupado de caídas
        if down_events_to_send:
            if _send_down_email(down_events_to_send):
                for ev in down_events_to_send:
                    events_to_mark_notified.append(ev["id"])
                    conn.execute(
                        """
                        INSERT INTO alert_state (tunnel_id, last_alert_sent_at, last_known_status)
                        VALUES (?, ?, ?)
                        ON CONFLICT(tunnel_id) DO UPDATE SET
                            last_alert_sent_at = excluded.last_alert_sent_at,
                            last_known_status = excluded.last_known_status
                        """,
                        (ev["tunnel_id"], _iso(now), ev["to_status"]),
                    )

        # 3. Enviar mail agrupado de recoveries
        if recovery_events_to_send:
            if _send_recovery_email(recovery_events_to_send):
                for ev in recovery_events_to_send:
                    events_to_mark_notified.append(ev["id"])
                    # Limpiar last_alert_sent_at para que un próximo down pueda alertar inmediatamente
                    conn.execute(
                        """
                        UPDATE alert_state
                        SET last_alert_sent_at = NULL, last_known_status = 'healthy'
                        WHERE tunnel_id = ?
                        """,
                        (ev["tunnel_id"],),
                    )

        # 4. Marcar notificados y descartados
        all_to_close = events_to_mark_notified + events_to_discard
        if all_to_close:
            placeholders = ",".join("?" * len(all_to_close))
            conn.execute(
                f"UPDATE events SET notified_at = ? WHERE id IN ({placeholders})",
                [_iso(now), *all_to_close],
            )
        conn.commit()


def _send_down_email(events: list[dict[str, Any]]) -> bool:
    env = settings.alert_environment_name
    count = len(events)
    if count == 1:
        ev = events[0]
        subject = f"[Failed] Tunel en {ev['tunnel_name']} caido - Cloudflared"
    else:
        subject = f"[Failed] {count} tuneles caidos - Cloudflared"

    rows_html = ""
    rows_text = ""
    for ev in events:
        rows_html += f"""
        <tr>
            <td style="padding:8px;border-bottom:1px solid #eee;"><strong>{ev['tunnel_name']}</strong></td>
            <td style="padding:8px;border-bottom:1px solid #eee;">{ev['from_status'] or 'desconocido'} → <strong style="color:#dc2626;">{ev['to_status']}</strong></td>
            <td style="padding:8px;border-bottom:1px solid #eee;color:#666;font-family:monospace;">{ev['tunnel_id'][:8]}…</td>
            <td style="padding:8px;border-bottom:1px solid #eee;color:#666;">{ev['occurred_at'].strftime('%Y-%m-%d %H:%M:%S UTC')}</td>
        </tr>
        """
        rows_text += f"- {ev['tunnel_name']} ({ev['from_status'] or '?'} → {ev['to_status']}) @ {ev['occurred_at'].strftime('%Y-%m-%d %H:%M:%S UTC')}\n"

    body_html = f"""
    <html><body style="font-family:system-ui,sans-serif;color:#111;">
    <h2 style="color:#dc2626;">Túneles con problemas detectados</h2>
    <p>Entorno: <strong>{env}</strong></p>
    <table style="border-collapse:collapse;width:100%;max-width:700px;">
        <thead>
            <tr style="background:#f3f4f6;">
                <th style="padding:8px;text-align:left;">Túnel</th>
                <th style="padding:8px;text-align:left;">Cambio</th>
                <th style="padding:8px;text-align:left;">ID</th>
                <th style="padding:8px;text-align:left;">Detectado</th>
            </tr>
        </thead>
        <tbody>{rows_html}</tbody>
    </table>
    <p style="margin-top:24px;font-size:12px;color:#666;">
        Esta alerta se envió tras un debounce de {settings.alert_debounce_seconds}s para evitar falsos positivos por flapping.
    </p>
    </body></html>
    """
    body_text = f"Túneles con problemas detectados\nEntorno: {env}\n\n{rows_text}"
    return _send_smtp(subject, body_html, body_text)


def _send_recovery_email(events: list[dict[str, Any]]) -> bool:
    env = settings.alert_environment_name
    count = len(events)
    if count == 1:
        ev = events[0]
        subject = f"[Success] Tunel en {ev['tunnel_name']} recuperado - Cloudflared"
    else:
        subject = f"[Success] {count} túneles recuperados - Cloudflared"

    rows_html = ""
    rows_text = ""
    for ev in events:
        dur = _humanize_seconds(ev["duration_seconds"])
        rows_html += f"""
        <tr>
            <td style="padding:8px;border-bottom:1px solid #eee;"><strong>{ev['tunnel_name']}</strong></td>
            <td style="padding:8px;border-bottom:1px solid #eee;color:#16a34a;">healthy</td>
            <td style="padding:8px;border-bottom:1px solid #eee;">{dur}</td>
            <td style="padding:8px;border-bottom:1px solid #eee;color:#666;">{ev['occurred_at'].strftime('%Y-%m-%d %H:%M:%S UTC')}</td>
        </tr>
        """
        rows_text += f"- {ev['tunnel_name']} recuperado (incidente duró {dur}) @ {ev['occurred_at'].strftime('%Y-%m-%d %H:%M:%S UTC')}\n"

    body_html = f"""
    <html><body style="font-family:system-ui,sans-serif;color:#111;">
    <h2 style="color:#16a34a;">Túneles recuperados</h2>
    <p>Entorno: <strong>{env}</strong></p>
    <table style="border-collapse:collapse;width:100%;max-width:700px;">
        <thead>
            <tr style="background:#f3f4f6;">
                <th style="padding:8px;text-align:left;">Túnel</th>
                <th style="padding:8px;text-align:left;">Estado actual</th>
                <th style="padding:8px;text-align:left;">Duración incidente</th>
                <th style="padding:8px;text-align:left;">Recuperado</th>
            </tr>
        </thead>
        <tbody>{rows_html}</tbody>
    </table>
    </body></html>
    """
    body_text = f"Túneles recuperados\nEntorno: {env}\n\n{rows_text}"
    return _send_smtp(subject, body_html, body_text)


def _humanize_seconds(secs: int) -> str:
    if secs < 60:
        return f"{secs}s"
    minutes, s = divmod(secs, 60)
    if minutes < 60:
        return f"{minutes}m {s}s"
    hours, m = divmod(minutes, 60)
    if hours < 24:
        return f"{hours}h {m}m"
    days, h = divmod(hours, 24)
    return f"{days}d {h}h"
