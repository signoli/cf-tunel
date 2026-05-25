"""Cliente async de la API de Cloudflare para túneles cloudflared."""
import logging
from typing import Any

import httpx

from app.config import settings

logger = logging.getLogger(__name__)

API_BASE = "https://api.cloudflare.com/client/v4"

# Mapeo de estados que devuelve Cloudflare a los que usamos internamente.
# La API puede devolver: "healthy", "degraded", "down", "inactive".
KNOWN_STATUSES = {"healthy", "degraded", "down", "inactive"}


class CloudflareClient:
    def __init__(self) -> None:
        self._headers = {
            "Authorization": f"Bearer {settings.cf_api_token}",
            "Content-Type": "application/json",
        }
        self._account_id = settings.cf_account_id

    async def list_tunnels(self) -> list[dict[str, Any]]:
        """Devuelve TODOS los túneles cloudflared no-eliminados de la cuenta.

        Pagina automáticamente.
        """
        url = f"{API_BASE}/accounts/{self._account_id}/cfd_tunnel"
        all_tunnels: list[dict[str, Any]] = []
        page = 1
        per_page = 50

        async with httpx.AsyncClient(timeout=30.0) as client:
            while True:
                params = {
                    "page": page,
                    "per_page": per_page,
                    "is_deleted": "false",
                }
                resp = await client.get(url, headers=self._headers, params=params)
                resp.raise_for_status()
                payload = resp.json()

                if not payload.get("success"):
                    errors = payload.get("errors", [])
                    raise RuntimeError(f"Cloudflare API error: {errors}")

                result = payload.get("result", []) or []
                all_tunnels.extend(result)

                result_info = payload.get("result_info", {}) or {}
                total_pages = result_info.get("total_pages", 1)
                if page >= total_pages or len(result) == 0:
                    break
                page += 1

        return all_tunnels

    async def get_tunnel_connections(self, tunnel_id: str) -> list[dict[str, Any]]:
        """Devuelve los conectores activos de un túnel específico."""
        url = f"{API_BASE}/accounts/{self._account_id}/cfd_tunnel/{tunnel_id}/connections"
        async with httpx.AsyncClient(timeout=15.0) as client:
            resp = await client.get(url, headers=self._headers)
            resp.raise_for_status()
            payload = resp.json()
            if not payload.get("success"):
                return []
            return payload.get("result", []) or []


def normalize_status(status: str | None) -> str:
    """Normaliza el estado a uno de los conocidos, o 'unknown'."""
    if not status:
        return "unknown"
    s = status.lower().strip()
    return s if s in KNOWN_STATUSES else "unknown"
