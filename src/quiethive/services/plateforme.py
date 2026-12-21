"""Administration plateforme : tenants, admins plateforme, profils partagés, vue agrégée."""
from __future__ import annotations

import datetime as dt
import uuid

from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError

from .. import db as dbm
from ..auth.base import hash_password, mot_de_passe_aleatoire, politique_mot_de_passe
from ..drivers.profil import PROFILS_PLATEFORME
from ..models import (
    AuthProvider, Borne, Equipement, Etablissement, Journal, PlatformUser, ProfilConstructeur, Salle, Tenant,
    Utilisateur,
)
from . import releves
from . import schemas as sc
from .ctx import Conflit, Invalide
from .salles import CANAL_RECONCILE


async def tenants() -> list[Tenant]:
    async with dbm.session() as s:
        return list((await s.scalars(select(Tenant).order_by(Tenant.nom))).all())


async def tenant_par_slug(slug: str) -> Tenant | None:
    async with dbm.session() as s:
        return await s.scalar(select(Tenant).where(Tenant.slug == slug))


async def creer_tenant(d: sc.TenantIn, auteur: str = "cli") -> tuple[Tenant, str]:
    """Crée un tenant avec ses comptes locaux et un compte admin de secours (mot de passe renvoyé une fois)."""
    async with dbm.session() as s:
        t = Tenant(slug=d.slug, nom=d.nom)
        s.add(t)
        try:
            await s.commit()
        except IntegrityError as e:
            raise Conflit("ce code de collectivité existe déjà", "slug") from e
    pw = mot_de_passe_aleatoire()
    async with dbm.session(t.id) as s:
        p = AuthProvider(tenant_id=t.id, type="local", nom="Comptes locaux", slug="local", ordre=0)
        s.add(p)
        await s.flush()
        s.add(Utilisateur(tenant_id=t.id, provider_id=p.id, external_id=d.admin_login.lower(),
                          login=d.admin_login.lower(), nom="Admin de secours", email=d.admin_email, role="admin",
                          role_force=True, secours=True, password_hash=hash_password(pw)))
        s.add(Journal(tenant_id=t.id, categorie="plateforme", action="tenant_cree", origine="plateforme",
                      acteur=auteur, details={"nom": d.nom}))
        await s.commit()
    return t, pw


async def modifier_tenant(tenant_id: uuid.UUID, nom: str | None, actif: bool | None, auteur: str) -> Tenant:
    async with dbm.session() as s:
        t = await s.get(Tenant, tenant_id)
        if nom:
            t.nom = nom
        if actif is not None:
            t.actif = actif
        await s.commit()
    async with dbm.session(tenant_id) as s:
        s.add(Journal(tenant_id=tenant_id, categorie="plateforme", action="tenant_modifie", origine="plateforme",
                      acteur=auteur, details={"nom": nom, "actif": actif}))
        await dbm.notify(s, CANAL_RECONCILE, str(tenant_id))      # suspendue : ses bornes allumées sont éteintes
        await s.commit()
    return t


async def journaliser_acces(tenant_id: uuid.UUID, pu: PlatformUser, ressource: str) -> None:
    """Chaque accès d'un admin plateforme aux données d'un tenant est visible par la collectivité."""
    async with dbm.session(tenant_id) as s:
        s.add(Journal(tenant_id=tenant_id, categorie="plateforme", action="acces_plateforme", origine="plateforme",
                      acteur=f"plateforme:{pu.login}", details={"ressource": ressource}))
        await s.commit()


async def resume_tenant(t: Tenant) -> dict:
    async with dbm.session(t.id) as s:
        def c(model):
            return select(func.count()).select_from(model)
        return {
            "etablissements": await s.scalar(c(Etablissement)),
            "salles": await s.scalar(c(Salle)),
            "bornes": await s.scalar(c(Borne)),
            "emettent": await s.scalar(c(Borne).where(Borne.etat_reel.is_(True))),
            "equipements": await s.scalar(c(Equipement)),
            "injoignables": await s.scalar(c(Equipement).where(Equipement.etat == "injoignable")),
            "utilisateurs": await s.scalar(c(Utilisateur)),
            "arret": await releves.arret_du_pilotage(s) if t.actif else None,
        }


async def platform_users() -> list[PlatformUser]:
    async with dbm.session() as s:
        return list((await s.scalars(select(PlatformUser).order_by(PlatformUser.login))).all())


async def creer_platform_user(login: str, password: str | None = None, nom: str = "", email: str = "") -> tuple[PlatformUser, str]:
    pw = password or mot_de_passe_aleatoire()
    if (err := politique_mot_de_passe(pw)):
        raise Invalide(f"mot de passe : {err}")
    async with dbm.session() as s:
        u = PlatformUser(login=login.lower(), nom=nom, email=email, password_hash=hash_password(pw))
        s.add(u)
        try:
            await s.commit()
        except IntegrityError as e:
            raise Conflit("cet identifiant existe déjà") from e
    return u, pw


async def installer_profils() -> int:
    """Installe ou met à jour les profils constructeurs fournis avec l'application."""
    n = 0
    async with dbm.session(platform=True) as s:
        for data in PROFILS_PLATEFORME:
            p = await s.scalar(select(ProfilConstructeur).where(ProfilConstructeur.tenant_id.is_(None),
                                                                ProfilConstructeur.nom == data["nom"]))
            if p is None:
                s.add(ProfilConstructeur(tenant_id=None, nom=data["nom"], data=data))
                n += 1
        await s.commit()
    return n


async def purger_sessions() -> None:
    from ..auth.base import purger_sessions as ps
    async with dbm.session() as s:
        await ps(s)


def now() -> dt.datetime:
    return dt.datetime.now(dt.UTC)
