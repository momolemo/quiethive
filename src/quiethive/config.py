"""Configuration : uniquement des variables d'environnement."""
from __future__ import annotations

from functools import lru_cache
from pathlib import Path
from zoneinfo import ZoneInfo

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="", extra="ignore", env_file=None)

    # Base : rôle propriétaire (migrations) et rôle applicatif soumis à la RLS
    database_url: str = "postgresql+psycopg://quiethive:quiethive@localhost:5432/quiethive"
    app_database_url: str = "postgresql+psycopg://quiethive_app:quiethive_app@localhost:5432/quiethive"

    # OpenBao
    bao_addr: str = "http://localhost:8200"
    bao_role_id_file: str = ""
    bao_secret_id_file: str = ""
    bao_role_id: str = ""
    bao_secret_id: str = ""
    bao_kv_mount: str = "kv"
    bao_transit_mount: str = "transit"
    bao_cacert: str = ""
    bao_fake: bool = False          # tests uniquement : coffre en mémoire

    # Web
    # Une adresse par collectivité : <slug>.<domaine> ; administration de la plateforme : admin.<domaine>.
    # Le domaine est l'hôte de QH_PUBLIC_URL (QH_BASE_DOMAIN pour le fixer autrement).
    qh_public_url: str = "http://localhost:8000"
    qh_base_domain: str = ""
    qh_admin_subdomain: str = "admin"
    qh_cookie_secure: bool = True
    qh_session_idle_min: int = 30
    qh_tz: str = "Europe/Paris"
    qh_log_level: str = "INFO"
    qh_rate_limit_per_min: int = 120
    # Adresses (ou réseaux, « 10.0.0.0/8 ») des proxys dont on croit X-Forwarded-For et X-Forwarded-Proto :
    # Caddy en compose, le répartiteur ou le front de la collectivité sinon. « * » : tout le monde (à réserver à
    # un web joignable seulement par son proxy).
    qh_proxy_ips: str = "127.0.0.1"
    # /_tls/ask répond à Caddy en TLS à la demande ; désactivé avec un certificat fourni ou un front existant.
    qh_tls_ask: bool = True
    # Certificat fourni (chaîne PEM) : son expiration est affichée à la plateforme et exportée en métrique.
    qh_tls_cert_file: str = ""

    # Worker
    qh_worker_id: str = ""
    qh_loop_seconds: int = 60
    qh_lease_seconds: int = 150
    qh_measure_minutes: int = 5
    qh_metrics_port: int = 9100
    qh_max_workers_threads: int = 16
    # Calendrier officiel (vacances scolaires, jours fériés) téléchargé chaque jour ; false sans accès à Internet
    qh_calendrier: bool = True

    # Alertes par courriel
    smtp_host: str = ""
    smtp_port: int = 25
    smtp_from: str = "quiethive@localhost"
    smtp_user: str = ""
    smtp_password: str = ""
    smtp_starttls: bool = False

    def read_file(self, path: str) -> str:
        return Path(path).read_text().strip() if path else ""

    @property
    def tz(self) -> ZoneInfo:
        return ZoneInfo(self.qh_tz)


@lru_cache
def settings() -> Settings:
    return Settings()
