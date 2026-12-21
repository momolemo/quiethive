"""Écran enseignant : une carte par salle, un clic pour allumer ou éteindre."""
from __future__ import annotations

import datetime as dt
import uuid
from urllib.parse import urlsplit

from fastapi import APIRouter, Request

from sqlalchemy import select
from sqlalchemy.orm import selectinload

from ...models import Salle
from ...services import releves
from ...services import salles as svc
from ...services.ctx import Introuvable, Refus, ServiceError
from ...services.temps import local, to_utc
from ..common import CtxDep, action, form_dict, redirect, render, toast

router = APIRouter()


def _durees(ctx) -> list[int]:
    durees = [d for d in (ctx.tenant.durees_min or [30, 60, 90]) if d <= ctx.tenant.duree_max_min]
    if ctx.tenant.duree_max_min not in durees:
        durees.append(ctx.tenant.duree_max_min)
    return durees


def _page_salle(request: Request) -> bool:
    """La requête vient-elle de la page d'une salle (affiche QR) ? htmx envoie l'adresse de la page."""
    return urlsplit(request.headers.get("HX-Current-URL", "")).path.startswith("/salle/")


async def _rendu_carte(request: Request, ctx, c):
    seule = _page_salle(request)
    return await render(request, "partials/carte.html", c=c, seule=seule, durees=_durees(ctx) if seule else [])


@router.get("/")
async def accueil(request: Request, ctx=CtxDep, etablissement: uuid.UUID | None = None):
    if ctx.platform_user and ctx.user is None and not ctx.au_moins("admin"):
        return redirect("/plateforme")
    cartes = await svc.cartes(ctx, etablissement)
    etabs = sorted({(c.salle.etablissement_id, c.salle.etablissement.nom) for c in cartes}, key=lambda x: x[1])
    return await render(request, "accueil.html", pilotage_arret=await releves.arret_du_pilotage(ctx.db), cartes=cartes, etabs=etabs, etab_choisi=etablissement)


@router.get("/cartes")
async def cartes_partiel(request: Request, ctx=CtxDep, etablissement: uuid.UUID | None = None):
    cartes = await svc.cartes(ctx, etablissement)
    return await render(request, "partials/cartes.html", cartes=cartes,
                        pilotage_arret=await releves.arret_du_pilotage(ctx.db))


@router.get("/salles/{sid}/carte")
async def carte(request: Request, sid: uuid.UUID, ctx=CtxDep):
    return await _rendu_carte(request, ctx, c=await svc.carte(ctx, sid))


@router.get("/salles/{sid}/allumer")
async def modale_allumer(request: Request, sid: uuid.UUID, ctx=CtxDep):
    c = await svc.carte(ctx, sid)
    return await render(request, "partials/modale_allumer.html", c=c, durees=_durees(ctx))


# ---------------------------------------------------------------------------
# Affiche QR : adresse courte d'une salle, puis page de la salle seule (téléphone)
# ---------------------------------------------------------------------------
@router.get("/s/{code}")
@router.get("/S/{code}")
async def adresse_courte(request: Request, code: str, ctx=CtxDep):
    sid = await ctx.db.scalar(select(Salle.id).where(Salle.code == code.upper()[:12]))
    if sid is None:
        return await render(request, "salle_seule.html", c=None, refus="Cette affiche ne correspond à aucune salle "
                            "(elle a peut-être été renouvelée) : demandez une nouvelle affiche à votre directeur.",
                            status=404)
    return redirect(f"/salle/{sid}")


@router.get("/salle/{sid}")
async def salle_seule(request: Request, sid: uuid.UUID, ctx=CtxDep):
    try:
        c = await svc.carte(ctx, sid)
    except Introuvable:
        return await render(request, "salle_seule.html", c=None, refus="Salle introuvable.", status=404)
    except Refus:
        s = await ctx.db.get(Salle, sid, options=[selectinload(Salle.etablissement)])
        return await render(request, "salle_seule.html", c=None, status=403,
                            refus=f"Vous n'avez pas de droit sur la salle {s.nom} ({s.etablissement.nom}) : "
                                  "demandez-le à votre directeur ou à votre référent numérique.")
    return await render(request, "salle_seule.html", c=c, seule=True, durees=_durees(ctx))


@router.post("/salles/{sid}/allumer")
@action("POST /api/v1/salles/{salle_id}/allumage")
async def allumer(request: Request, sid: uuid.UUID, ctx=CtxDep):
    f = await form_dict(request)
    try:
        c = await svc.allumer(ctx, sid, int(f.get("duree_min", 60)))
    except ServiceError as e:
        return toast(e.message)
    resp = await _rendu_carte(request, ctx, c=c)
    resp.headers["HX-Trigger"] = "fermer-modale"
    return resp


@router.post("/salles/{sid}/prolonger")
@action("POST /api/v1/salles/{salle_id}/prolongation")
async def prolonger(request: Request, sid: uuid.UUID, ctx=CtxDep):
    try:
        c = await svc.prolonger(ctx, sid)
    except ServiceError as e:
        return toast(e.message)
    return await _rendu_carte(request, ctx, c=c)


@router.post("/salles/{sid}/eteindre")
@action("POST /api/v1/salles/{salle_id}/extinction")
async def eteindre(request: Request, sid: uuid.UUID, ctx=CtxDep):
    try:
        c = await svc.eteindre(ctx, sid)
    except ServiceError as e:
        return toast(e.message)
    resp = await _rendu_carte(request, ctx, c=c)
    resp.headers["HX-Trigger"] = "fermer-modale"
    return resp


def _parse_creneau(f: dict) -> dict:
    try:
        jour = dt.date.fromisoformat(f["date"])
        debut = to_utc(jour, dt.time.fromisoformat(f["debut"]))
        fin = to_utc(jour, dt.time.fromisoformat(f["fin"]))
    except (KeyError, ValueError):
        raise ServiceError("date ou heures invalides") from None
    hebdo = f.get("hebdo") in ("on", "1", "true")
    jusqu_au = dt.date.fromisoformat(f["jusqu_au"]) if hebdo and f.get("jusqu_au") else None
    return dict(debut=debut, fin=fin, hebdo=hebdo, jusqu_au=jusqu_au, commentaire=f.get("commentaire", ""))


@router.get("/salles/{sid}/planifier")
async def modale_planifier(request: Request, sid: uuid.UUID, ctx=CtxDep):
    c = await svc.carte(ctx, sid)
    now = local(ctx.now)
    debut = (now + dt.timedelta(minutes=60 - now.minute)).replace(second=0, microsecond=0)
    return await render(request, "partials/modale_planifier.html", c=c, creneau=None,
                        defaut={"date": debut.date().isoformat(), "debut": debut.strftime("%H:%M"),
                                "fin": (debut + dt.timedelta(hours=1)).strftime("%H:%M")})


@router.post("/salles/{sid}/planifier")
@action("POST /api/v1/salles/{salle_id}/creneaux")
async def planifier(request: Request, sid: uuid.UUID, ctx=CtxDep):
    f = await form_dict(request)
    try:
        await svc.planifier(ctx, sid, **_parse_creneau(f))
        c = await svc.carte(ctx, sid)
    except ServiceError as e:
        return toast(e.message)
    resp = await _rendu_carte(request, ctx, c=c)
    resp.headers["HX-Trigger"] = "fermer-modale"
    return resp


@router.get("/creneaux")
async def agenda(request: Request, ctx=CtxDep, salle: uuid.UUID | None = None):
    occs = await svc.creneaux(ctx, salle, jours=21)
    return await render(request, "agenda.html", occs=occs, salle=salle)


@router.get("/creneaux/{cid}")
async def modale_creneau(request: Request, cid: uuid.UUID, ctx=CtxDep, date: str | None = None,
                         depuis: str | None = None):
    cr = await svc.get_creneau(ctx, cid)
    c = await svc.carte(ctx, cr.salle_id)
    modifiable = ctx.au_moins("directeur") or (ctx.user is not None and cr.auteur_id == ctx.user.id)
    d0 = local(cr.debut)
    return await render(request, "partials/modale_planifier.html", c=c, creneau=cr, modifiable=modifiable,
                        occurrence=date, depuis=depuis,
                        defaut={"date": d0.date().isoformat(), "debut": d0.strftime("%H:%M"),
                                "fin": local(cr.fin).strftime("%H:%M")})


@router.post("/creneaux/{cid}")
@action("PUT /api/v1/creneaux/{creneau_id}")
async def modifier_creneau(request: Request, cid: uuid.UUID, ctx=CtxDep):
    f = await form_dict(request)
    try:
        cr = await svc.modifier_creneau(ctx, cid, **_parse_creneau(f))
        c = await svc.carte(ctx, cr.salle_id)
    except ServiceError as e:
        return toast(e.message)
    if f.get("retour") == "agenda":
        return redirect("/creneaux", request)
    resp = await _rendu_carte(request, ctx, c=c)
    resp.headers["HX-Trigger"] = "fermer-modale"
    return resp


@router.post("/creneaux/{cid}/annuler")
@action("DELETE /api/v1/creneaux/{creneau_id}")
async def annuler_creneau(request: Request, cid: uuid.UUID, ctx=CtxDep):
    f = await form_dict(request)
    occ = dt.date.fromisoformat(f["occurrence"]) if f.get("occurrence") else None
    try:
        cr = await svc.get_creneau(ctx, cid)
        sid = cr.salle_id
        await svc.annuler_creneau(ctx, cid, occ)
    except ServiceError as e:
        return toast(e.message)
    if f.get("retour") == "agenda":
        return redirect("/creneaux", request)
    resp = await _rendu_carte(request, ctx, c=await svc.carte(ctx, sid))
    resp.headers["HX-Trigger"] = "fermer-modale"
    return resp
