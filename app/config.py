"""Configuración centralizada desde variables de entorno."""
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    # Cloudflare
    cf_api_token: str
    cf_account_id: str
    poll_interval_seconds: int = 30

    # SMTP
    smtp_host: str
    smtp_port: int = 587
    smtp_username: str
    smtp_password: str
    smtp_from: str
    smtp_use_tls: bool = True

    # Alertas
    alert_to: str
    alert_environment_name: str = "Producción"
    alert_debounce_seconds: int = 60
    alert_grouping_window_seconds: int = 120
    alert_rate_limit_seconds: int = 300

    # Retención
    checks_retention_days: int = 30

    # App
    database_path: str = "/data/dashboard.db"
    tz: str = "America/Argentina/Buenos_Aires"
    log_level: str = "INFO"


settings = Settings()
