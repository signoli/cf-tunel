# Cloudflared Tunnels Dashboard

Dashboard self-hosted para monitorear el estado de los túneles `cloudflared` de una cuenta de Cloudflare. Consulta la API oficial de Cloudflare cada 30 segundos, guarda histórico de eventos y envía alertas por email cuando un túnel se cae o se recupera.

## Requisitos

- Docker + docker-compose
- Un API Token de Cloudflare con permisos de solo lectura sobre Tunnels
- Una cuenta SMTP (Google Workspace, M365 o cualquier SMTP estándar)

## Crear el API Token de Cloudflare

1. Andá a https://dash.cloudflare.com/profile/api-tokens
2. Click en **Create Token** → **Create Custom Token**
3. Asignale estos permisos:
   - `Account` → `Cloudflare Tunnel` → **Read**
4. En "Account Resources" elegí tu cuenta
5. Copiá el token (solo se ve una vez)

## Obtener el Account ID

Andá al dashboard de Cloudflare, en el sidebar derecho de cualquier zona o en la URL después de `/accounts/` está tu Account ID.

## Configuración

Copiá `.env.example` a `.env` y completá:

```bash
cp .env.example .env
nano .env
```

Variables principales:

| Variable | Descripción |
|----------|-------------|
| `CF_API_TOKEN` | El token que creaste arriba |
| `CF_ACCOUNT_ID` | Tu Account ID de Cloudflare |
| `POLL_INTERVAL_SECONDS` | Intervalo de polling (default 30) |
| `SMTP_HOST` | Servidor SMTP (ej: `smtp.gmail.com`) |
| `SMTP_PORT` | Puerto (587 para STARTTLS, 465 para SSL) |
| `SMTP_USERNAME` | Usuario SMTP |
| `SMTP_PASSWORD` | Password o app password |
| `SMTP_FROM` | Dirección remitente |
| `ALERT_TO` | Email destino de las alertas |
| `ALERT_DEBOUNCE_SECONDS` | Tiempo de gracia antes de alertar (default 60) |
| `CHECKS_RETENTION_DAYS` | Cuántos días guardar checks crudos (default 30) |

### SMTP en Google Workspace

Necesitás un **App Password**, no la contraseña normal de la cuenta. Generalo en https://myaccount.google.com/apppasswords (requiere 2FA activado).

Configuración:
- Host: `smtp.gmail.com`
- Port: `587`
- Username: la dirección completa
- Password: el app password generado

### SMTP en Microsoft 365

- Host: `smtp.office365.com`
- Port: `587`
- Username: la dirección completa
- Password: la del usuario (o app password si tiene MFA)

Asegurate de que el tenant tenga SMTP AUTH habilitado para esa cuenta.

## Levantar el servicio

```bash
docker compose up -d
```

El dashboard queda disponible en `http://<servidor>:8080`.

## Restringir acceso (importante)

El dashboard **no tiene autenticación**. Está pensado para correr en una red LAN/VPN solamente. Opciones:

1. **No publicar el puerto al exterior** — en docker-compose ya está bindeado a `127.0.0.1` por defecto, accedés vía VPN o SSH tunnel.
2. **Si necesitás acceso interno desde varios equipos**, cambiá el bind a `0.0.0.0` solo en la LAN o ponelo detrás de un reverse proxy con allowlist de IPs.
3. **Nunca lo expongas a internet sin auth**.

## Histórico y retención

- **Eventos** (cambios de estado): retención permanente
- **Checks** (cada poll): retención configurable, default 30 días
- **Uptime diario** (resumen por túnel/día): retención permanente

Un job corre todos los días a las 03:00 y purga checks viejos + calcula el uptime del día anterior.

## Backup

La DB SQLite está en el volumen `./data/dashboard.db`. Backupealá periódicamente con tu sistema habitual.

## Logs

```bash
docker compose logs -f
```
