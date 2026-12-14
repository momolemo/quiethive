"""Garde-fou des connexions sortantes demandées par un admin de collectivité (OIDC, LDAP).

L'admin d'une collectivité saisit l'adresse de son fournisseur d'identité ; le processus web s'y connecte.
Sans contrôle, il pourrait viser les services internes de la plateforme (coffre, base) ou l'adresse de
métadonnées d'un hébergeur cloud. Les réseaux privés restent permis : un annuaire ou un Keycloak interne est
le cas normal.
"""
from __future__ import annotations

import asyncio
import ipaddress
import socket
from urllib.parse import urlsplit

# Noms des services internes de la plateforme (compose) : jamais une destination légitime.
HOTES_INTERDITS = frozenset({"localhost", "openbao", "postgres", "bao-init", "migrate", "web", "worker", "caddy"})


class DestinationInterdite(ValueError):
    pass


def _ip_interdite(ip: ipaddress.IPv4Address | ipaddress.IPv6Address) -> bool:
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped:
        ip = ip.ipv4_mapped
    return ip.is_loopback or ip.is_link_local or ip.is_unspecified or ip.is_multicast or ip.is_reserved


def verifier_url(url: str, schemas: tuple[str, ...] = ("https", "http")) -> str:
    """Contrôle de forme (à l'enregistrement) : schéma, pas d'identifiants ni de fragment, hôte permis."""
    u = urlsplit(url.strip())
    if u.scheme.lower() not in schemas:
        raise DestinationInterdite(f"l'adresse doit commencer par {' ou '.join(s + '://' for s in schemas)}")
    if not u.hostname or u.username or u.password or u.fragment:
        raise DestinationInterdite("adresse invalide (hôte manquant, identifiants ou fragment « # » interdits)")
    verifier_hote(u.hostname)
    return url.strip()


def verifier_hote(hote: str) -> None:
    h = hote.lower().strip("[]").rstrip(".")
    if h in HOTES_INTERDITS or h.endswith(".localhost"):
        raise DestinationInterdite(f"« {hote} » est un service interne de la plateforme")
    try:
        if _ip_interdite(ipaddress.ip_address(h)):
            raise DestinationInterdite(f"« {hote} » : adresse locale ou réservée")
    except ValueError as e:
        if isinstance(e, DestinationInterdite):
            raise


async def verifier_resolution(hote: str, port: int = 443) -> None:
    """Au moment de la connexion : aucune des adresses résolues ne doit être locale ou réservée."""
    verifier_hote(hote)
    try:
        infos = await asyncio.get_running_loop().getaddrinfo(hote, port, type=socket.SOCK_STREAM)
    except OSError:
        return          # la connexion échouera d'elle-même, avec un message plus parlant
    for *_, addr in infos:
        if _ip_interdite(ipaddress.ip_address(addr[0])):
            raise DestinationInterdite(f"« {hote} » se résout en une adresse locale ou réservée ({addr[0]})")


def verifier_resolution_sync(hote: str, port: int) -> None:
    verifier_hote(hote)
    try:
        infos = socket.getaddrinfo(hote, port, type=socket.SOCK_STREAM)
    except OSError:
        return
    for *_, addr in infos:
        if _ip_interdite(ipaddress.ip_address(addr[0])):
            raise DestinationInterdite(f"« {hote} » se résout en une adresse locale ou réservée ({addr[0]})")
