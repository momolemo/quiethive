"""Une adresse par collectivité : <slug>.<domaine>, l'administration de la plateforme sur admin.<domaine>.

La collectivité se déduit du nom d'hôte : la page de connexion n'a rien à choisir et ne révèle pas la liste
des clients. L'adresse nue (domaine seul, adresse IP) ne montre qu'une page neutre.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Literal
from urllib.parse import urlsplit

from fastapi import Request
from sqlalchemy import select

from .. import db as dbm
from ..config import settings
from ..models import Tenant

# sous-domaines qui ne peuvent pas être des collectivités
RESERVES = frozenset({"admin", "www", "api", "static", "mail", "smtp", "auth", "sso", "idp", "status", "docs",
                      "quiethive", "plateforme"})


@dataclass
class Site:
    kind: Literal["tenant", "plateforme", "neutre"]
    slug: str = ""
    tenant: Tenant | None = None      # None pour un sous-domaine inconnu ou une collectivité désactivée


def base_domain() -> str:
    cfg = settings()
    return (cfg.qh_base_domain or urlsplit(cfg.qh_public_url).hostname or "localhost").lower().strip(".")


def admin_host() -> str:
    return f"{settings().qh_admin_subdomain}.{base_domain()}"


def url_hote(hote: str) -> str:
    """URL publique d'un hôte du domaine (même schéma et même port que QH_PUBLIC_URL)."""
    u = urlsplit(settings().qh_public_url)
    port = f":{u.port}" if u.port else ""
    return f"{u.scheme or 'https'}://{hote}{port}"


def url_tenant(slug: str) -> str:
    return url_hote(f"{slug}.{base_domain()}")


def url_admin() -> str:
    return url_hote(admin_host())


def slug_reserve(slug: str) -> bool:
    return slug in RESERVES or slug == settings().qh_admin_subdomain


def _hote(request: Request) -> str:
    return (request.headers.get("host") or "").rsplit(":", 1)[0].lower().strip("[]").rstrip(".")


async def tenant_par_slug(slug: str) -> Tenant | None:
    async with dbm.session() as s:
        return await s.scalar(select(Tenant).where(Tenant.slug == slug, Tenant.actif.is_(True)))


async def resoudre(request: Request) -> Site:
    if "site" in request.state._state:
        return request.state.site
    hote, base = _hote(request), base_domain()
    site = Site("neutre")
    if hote == admin_host():
        site = Site("plateforme")
    elif hote.endswith("." + base):
        slug = hote[: -len(base) - 1]
        if "." not in slug and not slug_reserve(slug):
            site = Site("tenant", slug, await tenant_par_slug(slug))
    request.state.site = site
    return site


def site(request: Request) -> Site:
    return request.state.site


async def domaine_autorise(domaine: str) -> bool:
    """Pour Caddy (TLS à la demande) : ne délivrer un certificat qu'aux hôtes servis."""
    domaine, base = domaine.lower().rstrip("."), base_domain()
    if domaine in (base, admin_host()):
        return True
    if domaine.endswith("." + base):
        slug = domaine[: -len(base) - 1]
        return "." not in slug and not slug_reserve(slug) and await tenant_par_slug(slug) is not None
    return False
