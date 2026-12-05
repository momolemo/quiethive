"""Connexion : comptes locaux, LDAP, OIDC ; création du compte à la première connexion."""
from __future__ import annotations

import datetime as dt
import logging
import uuid

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from ..models import AuthProvider, Journal, Tenant, Utilisateur
from ..secrets import SecretError, auth_path, vault
from ..services.ctx import RANK
from . import ldap as ldapm
from .base import verify_password

log = logging.getLogger("quiethive.auth")


class LoginError(Exception):
    pass


def role_depuis_groupes(p: AuthProvider, groupes: list[str]) -> tuple[str | None, uuid.UUID | None]:
    """Applique la table de correspondance du tenant ; le rôle le plus élevé l'emporte."""
    best, etab = None, None
    gl = {g.lower() for g in groupes}
    for m in p.role_map or []:
        if str(m.get("valeur", "")).lower() in gl:
            r = m.get("role")
            if r in RANK and (best is None or RANK[r] > RANK[best]):
                best = r
                etab = uuid.UUID(m["etablissement_id"]) if m.get("etablissement_id") else None
    return best, etab


async def upsert(s: AsyncSession, tenant: Tenant, p: AuthProvider, ident: dict) -> Utilisateur:
    u = await s.scalar(select(Utilisateur).where(Utilisateur.provider_id == p.id,
                                                 Utilisateur.external_id == ident["external_id"]))
    role, etab = role_depuis_groupes(p, ident.get("groupes", []))
    if u is None:
        if role is None:
            raise LoginError("aucun rôle ne vous est attribué dans QuietHive ; contactez votre administrateur")
        u = Utilisateur(tenant_id=tenant.id, provider_id=p.id, external_id=ident["external_id"],
                        login=ident["login"], role=role, etablissement_id=etab)
        s.add(u)
        s.add(Journal(tenant_id=tenant.id, categorie="auth", action="compte_cree", origine="auth",
                      acteur=ident["login"], details={"fournisseur": p.nom, "role": role}))
    elif not u.role_force:
        if role is None:
            raise LoginError("aucun rôle ne vous est attribué dans QuietHive ; contactez votre administrateur")
        u.role = role
        if etab:
            u.etablissement_id = etab
    u.login = ident["login"] or u.login
    u.nom = ident.get("nom") or u.nom
    u.email = ident.get("email") or u.email
    await s.flush()
    return u


async def connexion_mot_de_passe(s: AsyncSession, tenant: Tenant, login: str, password: str) -> Utilisateur:
    login = (login or "").strip()
    providers = (await s.scalars(select(AuthProvider).where(AuthProvider.actif.is_(True),
                                                            AuthProvider.type.in_(["local", "ldap"]))
                                 .order_by(AuthProvider.ordre))).all()
    erreurs = []
    for p in providers:
        if p.type == "local":
            u = await s.scalar(select(Utilisateur).where(Utilisateur.provider_id == p.id,
                                                         Utilisateur.external_id == login.lower()))
            if u is not None and u.actif and verify_password(u.password_hash, password):
                return u
            if u is None:
                verify_password(None, password)
        else:
            try:
                bind_pw = (await vault().read(p.secret_ref)).get("mot_de_passe", "") if p.secret_ref else ""
                groupes_role = [m["valeur"] for m in p.role_map or [] if m.get("valeur")]
                ident = await ldapm.authentifier(p.config, bind_pw, login, password, groupes_role)
            except (ldapm.LdapError, SecretError, ValueError) as e:
                log.warning("LDAP %s : %s", p.nom, e)
                erreurs.append(p.nom)
                continue
            if ident is not None:
                u = await upsert(s, tenant, p, ident.__dict__)
                if not u.actif:
                    raise LoginError("compte désactivé")
                return u
    if erreurs:
        raise LoginError(f"identifiants refusés (annuaire indisponible : {', '.join(erreurs)})")
    raise LoginError("identifiant ou mot de passe incorrect")


def totp_exige(tenant: Tenant, u: Utilisateur) -> bool:
    if u.provider and u.provider.type == "oidc":
        return False        # la double authentification relève du fournisseur d'identité
    pol = tenant.totp_politique
    return pol == "tous" or (pol == "admins" and u.role in ("admin", "directeur"))


def marquer_connexion(s: AsyncSession, tenant: Tenant, u: Utilisateur, methode: str, ip: str) -> None:
    u.last_login = dt.datetime.now(dt.UTC)
    s.add(Journal(tenant_id=tenant.id, categorie="auth", action="connexion", origine="auth", acteur=u.login,
                  utilisateur_id=u.id, details={"methode": methode, "ip": ip}))
