"""Fournisseur LDAP / Active Directory (ldap3). LDAPS obligatoire."""
from __future__ import annotations

import asyncio
import datetime as dt
import re
import ssl
import uuid
from dataclasses import dataclass, field
from urllib.parse import urlsplit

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


def _attributs(cfg: LdapConfig) -> list[str]:
    return [a for a in {cfg.attr_id, cfg.attr_login, cfg.attr_nom, cfg.attr_email, "memberOf"} if a]


def _identite(cfg: LdapConfig, svc: Connection, entry, groupes_role: list[str], login: str = "") -> Identite:
    """Identité et groupes d'une entrée trouvée. `svc` est la connexion du compte de recherche."""
    dn = entry.entry_dn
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
            svc.search(cfg.base_dn, flt, SUBTREE, attributes=_attributs(cfg), size_limit=2)
            if len(svc.entries) != 1:
                return None
            entry = svc.entries[0]
            dn = entry.entry_dn
            try:
                user = Connection(srv, user=dn, password=password, auto_bind=True, receive_timeout=cfg.timeout_s)
                user.unbind()
            except LDAPException:
                return None
            return _identite(cfg, svc, entry, groupes_role, login)
        finally:
            svc.unbind()
    raise LdapError(f"annuaire injoignable : {last}")


async def authentifier(cfg: dict, bind_pw: str, login: str, password: str, groupes_role: list[str]) -> Identite | None:
    return await asyncio.to_thread(_authentifier, LdapConfig(**cfg), bind_pw, login, password, groupes_role)


# -- contrôle d'un compte déjà connu, sans son mot de passe ----------------------------
# Désactivation d'un compte : Active Directory, OpenLDAP (ppolicy), 389 Directory Server
ATTRS_ETAT = ("userAccountControl", "accountExpires", "pwdAccountLockedTime", "nsAccountLock")
JAMAIS = (0, 0x7FFFFFFFFFFFFFFF)            # accountExpires : pas de date de fin


def _filtre_id(cfg: LdapConfig, external_id: str) -> str:
    """Filtre retrouvant le compte par son identifiant stable (le nom de connexion a pu changer)."""
    octets = None
    if re.fullmatch(r"\{[0-9a-fA-F-]{36}\}", external_id):       # objectGUID mis en forme par ldap3
        octets = uuid.UUID(external_id).bytes_le
    elif cfg.attr_id.lower() == "objectguid" and re.fullmatch(r"[0-9a-f]{32}", external_id):
        octets = bytes.fromhex(external_id)
    valeur = "".join(f"\\{b:02x}" for b in octets) if octets else escape_filter_chars(external_id)
    # {login} → * : les autres conditions du filtre de la collectivité continuent de s'appliquer
    base = cfg.filtre.replace("{login}", "*").strip()
    base = base if base.startswith("(") else f"({base})"
    return f"(&{base}({cfg.attr_id}={valeur}))"


def _brut(entry, attr: str) -> str:
    v = entry[attr].raw_values if attr in entry else []
    return v[0].decode(errors="replace") if v and isinstance(v[0], bytes) else str(v[0]) if v else ""


def _desactive(entry, now: dt.datetime | None = None) -> bool:
    uac, fin = _brut(entry, "userAccountControl"), _brut(entry, "accountExpires")
    if uac.lstrip("-").isdigit() and int(uac) & 2:
        return True
    if fin.isdigit() and int(fin) not in JAMAIS:            # centaines de ns depuis 1601
        secondes = int(fin) / 10_000_000 - 11_644_473_600
        if secondes < (now or dt.datetime.now(dt.UTC)).timestamp():
            return True
    # 000001010000Z : verrouillé par un administrateur (une autre date : trop d'essais, passager)
    return _brut(entry, "pwdAccountLockedTime") == "000001010000Z" or _brut(entry, "nsAccountLock").lower() == "true"


def _retrouver(cfg: LdapConfig, bind_pw: str, external_id: str, groupes_role: list[str]) -> Identite | None:
    last: Exception | str | None = None
    for srv in _servers(cfg):
        try:
            svc = Connection(srv, user=cfg.bind_dn, password=bind_pw, auto_bind=True, receive_timeout=cfg.timeout_s)
        except LDAPException as e:
            last = e
            continue
        try:
            connus = srv.schema.attribute_types if srv.schema else None
            attrs = _attributs(cfg) + [a for a in ATTRS_ETAT if connus is None or a in connus]
            if cfg.attr_id and "=" not in external_id:
                svc.search(cfg.base_dn, _filtre_id(cfg, external_id), SUBTREE, attributes=attrs, size_limit=2)
                absent = (0,)
            else:                       # pas d'identifiant stable : c'est le nom complet (DN) qui a été retenu
                svc.search(external_id, "(objectClass=*)", BASE, attributes=attrs)
                absent = (0, 32)        # 32 : cette entrée n'existe pas
            code = svc.result.get("result")
            if len(svc.entries) == 1:
                return None if _desactive(svc.entries[0]) else _identite(cfg, svc, svc.entries[0], groupes_role)
            if not svc.entries and code in absent:
                return None
            # une recherche en échec (droits, base inconnue, serveur occupé) ne dit rien du compte
            last = f"recherche en échec ({svc.result.get('description')})"
        except LDAPException as e:
            last = e
        finally:
            svc.unbind()
    raise LdapError(f"annuaire injoignable : {last}")


async def retrouver(cfg: dict, bind_pw: str, external_id: str, groupes_role: list[str]) -> Identite | None:
    """Le compte existe-t-il encore, actif ? None s'il est absent ou désactivé ; LdapError si l'on ne peut le dire."""
    return await asyncio.to_thread(_retrouver, LdapConfig(**cfg), bind_pw, external_id, groupes_role)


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
