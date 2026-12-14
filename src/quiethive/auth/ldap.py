"""Fournisseur LDAP / Active Directory (ldap3). LDAPS obligatoire."""
from __future__ import annotations

import asyncio
import ssl
from urllib.parse import urlsplit
from dataclasses import dataclass, field

from ldap3 import BASE, SUBTREE, Connection, Server, Tls
from ldap3.core.exceptions import LDAPException
from ldap3.utils.conv import escape_filter_chars
from pydantic import BaseModel, ConfigDict, Field, field_validator

from .. import reseau


class LdapConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")
    url: str = Field(description="ldaps://annuaire.exemple.fr:636 (plusieurs URL séparées par des espaces)")
    base_dn: str
    bind_dn: str = Field(description="Compte de service pour la recherche")
    filtre: str = Field("(|(sAMAccountName={login})(userPrincipalName={login}))",
                        description="Filtre de recherche de l'utilisateur ; {login} est échappé et substitué")
    attr_id: str = Field("objectGUID", description="Attribut d'identifiant stable (objectGUID, entryUUID…)")
    attr_login: str = "sAMAccountName"
    attr_nom: str = "displayName"
    attr_email: str = "mail"
    groupes: str = Field("ad_imbrique", description="ad_imbrique | memberof | recherche")
    base_groupes: str = ""
    ca_pem: str = Field("", description="Certificat de l'autorité (PEM) si non public")
    verifier_tls: bool = True
    timeout_s: int = 8

    @field_validator("url")
    @classmethod
    def _ldaps(cls, v: str) -> str:
        for u in v.split():
            if not u.lower().startswith("ldaps://"):
                raise ValueError("LDAPS obligatoire : les URL doivent commencer par ldaps://")
            reseau.verifier_url(u, ("ldaps",))
        return v


@dataclass
class Identite:
    external_id: str
    login: str
    nom: str = ""
    email: str = ""
    groupes: list[str] = field(default_factory=list)


class LdapError(Exception):
    pass


def _servers(cfg: LdapConfig):
    tls_kw = {"validate": ssl.CERT_REQUIRED if cfg.verifier_tls else ssl.CERT_NONE,
              "version": ssl.PROTOCOL_TLS_CLIENT}
    if cfg.ca_pem.strip():
        tls_kw["ca_certs_data"] = cfg.ca_pem
    tls = Tls(**tls_kw)
    serveurs = []
    for u in cfg.url.split():
        p = urlsplit(u)
        try:
            reseau.verifier_resolution_sync(p.hostname or "", p.port or 636)
        except reseau.DestinationInterdite as e:
            raise LdapError(str(e)) from e
        serveurs.append(Server(u, use_ssl=True, tls=tls, connect_timeout=cfg.timeout_s))
    return serveurs


def _first(entry, attr: str) -> str:
    if not attr or attr not in entry:
        return ""
    v = entry[attr].value
    if isinstance(v, list):
        v = v[0] if v else ""
    if isinstance(v, bytes):
        return v.hex()
    return str(v)


def _authentifier(cfg: LdapConfig, bind_pw: str, login: str, password: str, groupes_role: list[str]) -> Identite | None:
    if not login or not password:
        return None
    last: Exception | None = None
    for srv in _servers(cfg):
        try:
            svc = Connection(srv, user=cfg.bind_dn, password=bind_pw, auto_bind=True, receive_timeout=cfg.timeout_s)
        except LDAPException as e:
            last = e
            continue
        try:
            flt = cfg.filtre.replace("{login}", escape_filter_chars(login))
            attrs = [a for a in {cfg.attr_id, cfg.attr_login, cfg.attr_nom, cfg.attr_email, "memberOf"} if a]
            svc.search(cfg.base_dn, flt, SUBTREE, attributes=attrs, size_limit=2)
            if len(svc.entries) != 1:
                return None
            entry = svc.entries[0]
            dn = entry.entry_dn
            try:
                user = Connection(srv, user=dn, password=password, auto_bind=True, receive_timeout=cfg.timeout_s)
                user.unbind()
            except LDAPException:
                return None
            groupes: list[str] = []
            if cfg.groupes == "ad_imbrique":
                for g in groupes_role:
                    svc.search(dn, f"(memberOf:1.2.840.113556.1.4.1941:={escape_filter_chars(g)})", BASE, attributes=["1.1"])
                    if svc.entries:
                        groupes.append(g)
            elif cfg.groupes == "memberof":
                groupes = [str(x) for x in (entry["memberOf"].values if "memberOf" in entry else [])]
            else:
                uid = _first(entry, cfg.attr_login)
                svc.search(cfg.base_groupes or cfg.base_dn,
                           f"(|(member={escape_filter_chars(dn)})(uniqueMember={escape_filter_chars(dn)})"
                           f"(memberUid={escape_filter_chars(uid)}))", SUBTREE, attributes=["cn"])
                groupes = [e.entry_dn for e in svc.entries]
            return Identite(external_id=_first(entry, cfg.attr_id) or dn, login=_first(entry, cfg.attr_login) or login,
                            nom=_first(entry, cfg.attr_nom), email=_first(entry, cfg.attr_email), groupes=groupes)
        finally:
            svc.unbind()
    raise LdapError(f"annuaire injoignable : {last}")


async def authentifier(cfg: dict, bind_pw: str, login: str, password: str, groupes_role: list[str]) -> Identite | None:
    return await asyncio.to_thread(_authentifier, LdapConfig(**cfg), bind_pw, login, password, groupes_role)


def _tester(cfg: LdapConfig, bind_pw: str) -> str:
    for srv in _servers(cfg):
        try:
            c = Connection(srv, user=cfg.bind_dn, password=bind_pw, auto_bind=True, receive_timeout=cfg.timeout_s)
            c.search(cfg.base_dn, "(objectClass=*)", BASE, attributes=["1.1"])
            c.unbind()
            return f"connexion réussie à {srv.host}"
        except LDAPException as e:
            last = e
    raise LdapError(f"échec : {last}")


async def tester(cfg: dict, bind_pw: str) -> str:
    return await asyncio.to_thread(_tester, LdapConfig(**cfg), bind_pw)
