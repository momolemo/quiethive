"""Écrans de l'admin plateforme (opérateur de l'instance)."""
from __future__ import annotations

import datetime as dt
import uuid

from fastapi import APIRouter, Request
from pydantic import ValidationError
from sqlalchemy import select

from ... import certificat as certm
from ... import db as dbm
from ...config import settings
from ...drivers import profil as profilm
from ...models import ProfilConstructeur
from ...services import plateforme as svc
from ...services import schemas as sc
from ...services import calendrier, stats
from ...services.ctx import ServiceError
from ...services.temps import local
from ..site import base_domain, url_tenant
from ..common import PlatformDep, echec, en_modale, flash, secret_modale, form_dict, redirect, render, save_session, web_session

router = APIRouter(prefix="/plateforme")


@router.get("")
async def accueil(request: Request, pu=PlatformDep):
    ts = await svc.tenants()
    resumes = {t.id: await svc.resume_tenant(t) for t in ts}
    return await render(request, "plateforme/accueil.html", tenants=ts, resumes=resumes, nouveau=None,
                        certificat=etat_certificat(), calendrier=await etat_calendrier(ts))


async def etat_calendrier(tenants) -> dict | None:
    """Calendrier officiel : à signaler seulement s'il sert et n'a pas été téléchargé depuis plus de 3 jours."""
    if not any(t.academie or t.feries_zone for t in tenants):
        return None
    async with dbm.session(platform=True) as s:
        src = (await calendrier.etat(s)).get("vacances")
    if src and src.ok_at and dt.datetime.now(dt.UTC) - src.ok_at < dt.timedelta(days=3):
        return None
    return {"ok_at": src.ok_at if src else None, "erreur": src.erreur if src else "",
            "desactive": not settings().qh_calendrier}


def etat_certificat() -> dict | None:
    """Certificat fourni par l'exploitant (QH_TLS_CERT_FILE) : expiration et noms couverts."""
    chemin = settings().qh_tls_cert_file
    if not chemin:
        return None
    try:
        c = certm.lire(chemin)
    except (OSError, ValueError) as e:
        return {"erreur": f"lecture impossible de {chemin} : {e}"}
    d = base_domain()
    manquants = [h for h in (d, f"admin.{d}", f"exemple.{d}") if not c.couvre(h)]
    return {"c": c, "niveau": c.niveau(), "jours": c.jours_restants(), "expire": local(c.expire),
            "manquants": [h.replace(f"exemple.{d}", f"*.{d}") for h in manquants]}


@router.post("/tenants")
async def creer_tenant(request: Request, pu=PlatformDep):
    f = await form_dict(request)
    try:
        t, pw = await svc.creer_tenant(sc.TenantIn(slug=f.get("slug", ""), nom=f.get("nom", ""),
                                                   admin_login=f.get("admin_login") or "admin",
                                                   admin_email=f.get("admin_email", "")), f"plateforme:{pu.login}")
    except (ServiceError, ValidationError) as e:
        return await echec(request, getattr(e, "message", None) or str(e), "/plateforme")
    login = f.get("admin_login") or "admin"
    if en_modale(request):
        return await secret_modale(request, "Collectivité créée", f"{t.nom} est accessible à l'adresse",
                                   [("Identifiant de l'admin de secours", login), ("Mot de passe", pw)],
                                   "Transmettez-le par un canal sûr. Ce compte local reste utilisable si l'annuaire tombe.",
                                   lien=(url_tenant(t.slug), url_tenant(t.slug)))
    ts = await svc.tenants()
    resumes = {x.id: await svc.resume_tenant(x) for x in ts}
    return await render(request, "plateforme/accueil.html", tenants=ts, resumes=resumes,
                        nouveau={"tenant": t, "login": f.get("admin_login") or "admin", "mot_de_passe": pw})


@router.post("/tenants/{tid}")
async def modifier_tenant(request: Request, tid: uuid.UUID, pu=PlatformDep):
    f = await form_dict(request)
    await svc.modifier_tenant(tid, f.get("nom") or None, f.get("actif") == "on", f"plateforme:{pu.login}")
    await flash(request, "Collectivité enregistrée.")
    return redirect("/plateforme", request)


@router.post("/tenants/{tid}/entrer")
async def entrer(request: Request, tid: uuid.UUID, pu=PlatformDep):
    """Accède aux données d'un tenant : l'accès est journalisé et visible par la collectivité."""
    ws = await web_session(request)
    ws.data = {**(ws.data or {}), "tenant_id": str(tid)}
    await save_session(ws)
    await svc.journaliser_acces(tid, pu, "entrée dans le tenant depuis la console plateforme")
    return redirect("/admin", request)


@router.post("/sortir")
async def sortir(request: Request, pu=PlatformDep):
    ws = await web_session(request)
    ws.data = {k: v for k, v in (ws.data or {}).items() if k != "tenant_id"}
    await save_session(ws)
    return redirect("/plateforme", request)


@router.get("/profils")
async def profils(request: Request, pu=PlatformDep):
    async with dbm.session(platform=True) as s:
        ps = list((await s.scalars(select(ProfilConstructeur).where(ProfilConstructeur.tenant_id.is_(None))
                                   .order_by(ProfilConstructeur.nom))).all())
    return await render(request, "plateforme/profils.html", profils=ps)


@router.post("/profils/installer")
async def installer(request: Request, pu=PlatformDep):
    n = await svc.installer_profils()
    await flash(request, f"{n} profil(s) fourni(s) installé(s).")
    return redirect("/plateforme/profils", request)


@router.get("/profils/{pid}")
async def profil(request: Request, pid: str, pu=PlatformDep):
    data = {}
    if pid != "nouveau":
        async with dbm.session(platform=True) as s:
            p = await s.get(ProfilConstructeur, uuid.UUID(pid))
            data = p.data if p else {}
    return await render(request, "plateforme/profil.html", pid=pid, yaml=profilm.to_yaml(data) if data else "",
                        erreurs=[])


@router.post("/profils/{pid}")
async def enregistrer_profil(request: Request, pid: str, pu=PlatformDep):
    f = await form_dict(request)
    try:
        p = profilm.from_yaml(f.get("yaml", ""))
    except (ValidationError, ValueError) as e:
        errs = profilm.erreurs(e) if isinstance(e, ValidationError) else [str(e)]
        return await render(request, "plateforme/profil.html", pid=pid, yaml=f.get("yaml", ""), erreurs=errs)
    async with dbm.session(platform=True) as s:
        if pid == "nouveau":
            obj = ProfilConstructeur(tenant_id=None, nom=p.nom, data=p.model_dump(exclude_none=True))
            s.add(obj)
        else:
            obj = await s.get(ProfilConstructeur, uuid.UUID(pid))
            obj.nom, obj.data = p.nom, p.model_dump(exclude_none=True)
        await s.commit()
    await flash(request, f"Profil partagé « {p.nom} » enregistré.")
    return redirect("/plateforme/profils", request)


@router.get("/stats")
async def page_stats(request: Request, pu=PlatformDep, du: str = "", au: str = ""):
    fin = dt.date.fromisoformat(au) if au else local(dt.datetime.now(dt.UTC)).date()
    debut = dt.date.fromisoformat(du) if du else fin - dt.timedelta(days=29)
    lignes, total = [], {"heures": 0.0, "hors": 0.0, "kwh": 0.0, "bornes": 0}
    for t in await svc.tenants():
        async with dbm.session(t.id) as s:
            ind = await stats.indicateurs(s, t, debut, fin)
        d = ind.as_dict()
        lignes.append((t, d))
        total["heures"] += d["heures_emission"]
        total["hors"] += d["heures_hors_plage"]
        total["kwh"] += d["energie_evitee_kwh"]
        total["bornes"] += d["bornes"]
    return await render(request, "plateforme/stats.html", lignes=lignes, total=total, du=debut, au=fin)


@router.get("/admins")
async def admins(request: Request, pu=PlatformDep):
    return await render(request, "plateforme/admins.html", admins=await svc.platform_users(), nouveau=None)


@router.post("/admins")
async def creer_admin(request: Request, pu=PlatformDep):
    f = await form_dict(request)
    try:
        u, pw = await svc.creer_platform_user(f.get("login", ""), None, f.get("nom", ""), f.get("email", ""))
    except ServiceError as e:
        return await echec(request, e.message, "/plateforme/admins")
    if en_modale(request):
        return await secret_modale(request, "Admin plateforme créé", f"Le compte « {u.login} » est créé. Il devra activer la double authentification à sa première connexion.",
                                   [("Mot de passe initial", pw)])
    return await render(request, "plateforme/admins.html", admins=await svc.platform_users(),
                        nouveau={"login": u.login, "mot_de_passe": pw})
