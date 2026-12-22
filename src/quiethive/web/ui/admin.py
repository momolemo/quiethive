"""Écrans d'administration (admin collectivité ; directeur pour son établissement)."""
from __future__ import annotations

import datetime as dt
import json
import re
import unicodedata
import uuid

from fastapi import APIRouter, Request, UploadFile
from fastapi.responses import Response
from pydantic import ValidationError
from sqlalchemy import func, select

from ...drivers import profil as profilm
from ...drivers import registry
from ...models import Borne, Equipement, Etablissement, Salle, Utilisateur
from ...services import admin as svc
from ...services import affiches, alertes_texte, calendrier, fichiers, journal_texte, rapport, releves, stats
from ...services import schemas as sc
from ...services.ctx import Refus, ServiceError
from ...services.temps import MOIS, local
from ..common import CtxDep, action, echec, en_modale, flash, secret_modale, form_dict, parse_uuid, redirect, render, toast

router = APIRouter(prefix="/admin")


async def _err(request: Request, e: Exception, url: str):
    if isinstance(e, ValidationError):
        msg = "; ".join(profilm.erreurs(e))
    else:
        msg = getattr(e, "message", None) or str(e)
    return await echec(request, msg, url)


def _liste(v) -> list:
    if v is None or v == "":
        return []
    return v if isinstance(v, list) else [v]


# ---------------------------------------------------------------------------
# Tableau de bord
# ---------------------------------------------------------------------------
@router.get("")
async def tableau(request: Request, ctx=CtxDep):
    ctx.exiger("directeur")
    al = await svc.alertes(ctx)
    db = ctx.db
    n = {
        "etablissements": await db.scalar(select(func.count()).select_from(Etablissement)),
        "salles": await db.scalar(select(func.count()).select_from(Salle)),
        "bornes": await db.scalar(select(func.count()).select_from(Borne)),
        "emettent": await db.scalar(select(func.count()).select_from(Borne).where(Borne.etat_reel.is_(True))),
        "equipements": await db.scalar(select(func.count()).select_from(Equipement)),
        "injoignables": await db.scalar(select(func.count()).select_from(Equipement).where(Equipement.etat == "injoignable")),
        "utilisateurs": await db.scalar(select(func.count()).select_from(Utilisateur)),
    }
    today = local(ctx.now).date()
    etab = None if ctx.au_moins("admin") else (ctx.user.etablissement_id if ctx.user else None)
    ind = await stats.indicateurs(ctx.db, ctx.tenant, today - dt.timedelta(days=6), today, etablissement_id=etab)
    journal = await journal_texte.lignes(ctx, await svc.journal(ctx, limite=12, exclure=("auth", "api")))
    return await render(request, "admin/tableau.html", pilotage_arret=await releves.arret_du_pilotage(db), n=n, alertes=al, ind=ind, journal=journal,
                        textes=await alertes_texte.rediger_toutes(ctx.db, al[:10]))


# ---------------------------------------------------------------------------
# Établissements, salles, plages
# ---------------------------------------------------------------------------
@router.get("/etablissements")
async def etablissements(request: Request, ctx=CtxDep):
    ctx.exiger("admin")
    etabs = await svc.etablissements(ctx)
    salles = await svc.salles(ctx)
    return await render(request, "admin/etablissements.html", etabs=etabs, salles=salles)


@router.post("/etablissements")
@action("POST /api/v1/etablissements")
async def creer_etablissement(request: Request, ctx=CtxDep):
    f = await form_dict(request)
    choix = f.pop("modele_horaires", "") or ""
    jours = f.pop("jours", [])
    debut, fin = f.pop("debut", ""), f.pop("fin", "")
    data = {**f}
    if choix == "perso":
        data["horaires"] = [{"jours": [int(j) for j in (jours if isinstance(jours, list) else [jours])],
                             "debut": debut, "fin": fin}]
    elif choix == "aucune":
        data["horaires"] = []
    elif choix:
        data["modele_horaires"] = choix
    try:
        e = await svc.creer_etablissement(ctx, sc.EtablissementCreation(**data))
    except (ServiceError, ValidationError, ValueError) as ex:
        return await _err(request, ex, "/admin/etablissements")
    if choix == "aucune":
        await flash(request, f"Établissement « {e.nom} » créé. Ajoutez ses horaires autorisés : sans eux, "
                             "le Wi-Fi ne peut pas s'allumer.")
    else:
        await flash(request, f"Établissement « {e.nom} » créé avec ses horaires autorisés : vérifiez-les ci-dessous.")
    return redirect(f"/admin/etablissements/{e.id}", request)


@router.post("/etablissements/{eid}/plages/modele")
@action("POST /api/v1/etablissements/{etablissement_id}/plages/modele")
async def appliquer_modele(request: Request, eid: uuid.UUID, ctx=CtxDep):
    f = await form_dict(request)
    try:
        await svc.appliquer_modele(ctx, eid, f.get("modele", ""))
        await flash(request, "Horaires autorisés remplacés par le modèle.")
    except ServiceError as ex:
        return await _err(request, ex, f"/admin/etablissements/{eid}")
    return redirect(f"/admin/etablissements/{eid}", request)


@router.get("/etablissements/{eid}")
async def etablissement(request: Request, eid: uuid.UUID, ctx=CtxDep):
    ctx.exiger("admin")
    e = await ctx.db.get(Etablissement, eid)
    if e is None:
        return redirect("/admin/etablissements", request)
    aujourd_hui = local(ctx.now).date()
    officielles = await calendrier.periodes(ctx.db, ctx.tenant, depuis=aujourd_hui)
    return await render(request, "admin/etablissement.html", e=e, salles=await svc.salles(ctx, eid),
                        plages=await svc.plages(ctx, eid),
                        fermetures=[f for f in await svc.fermetures(ctx) if f.etablissement_id in (None, eid)],
                        officielles=[p for p in officielles if p.debut <= aujourd_hui + dt.timedelta(days=366)
                                     and not (p.source == "feries" and any(  # férié pendant les vacances : déjà fermé
                                         v.source == "vacances" and v.debut <= p.debut <= v.fin for v in officielles))])


@router.post("/etablissements/{eid}")
@action("PUT /api/v1/etablissements/{etablissement_id}")
async def modifier_etablissement(request: Request, eid: uuid.UUID, ctx=CtxDep):
    f = await form_dict(request)
    f["calendrier_officiel"] = "calendrier_officiel" in f       # case décochée : absente du formulaire
    try:
        await svc.modifier_etablissement(ctx, eid, sc.EtablissementIn(**f))
        await flash(request, "Établissement enregistré.")
    except (ServiceError, ValidationError) as ex:
        return await _err(request, ex, f"/admin/etablissements/{eid}")
    return redirect(f"/admin/etablissements/{eid}", request)


@router.post("/etablissements/{eid}/supprimer")
@action("DELETE /api/v1/etablissements/{etablissement_id}")
async def supprimer_etablissement(request: Request, eid: uuid.UUID, ctx=CtxDep):
    try:
        await svc.supprimer_etablissement(ctx, eid)
    except ServiceError as ex:
        return await _err(request, ex, f"/admin/etablissements/{eid}")
    await flash(request, "Établissement supprimé.")
    return redirect("/admin/etablissements", request)


@router.post("/salles")
@action("POST /api/v1/salles")
async def creer_salle(request: Request, ctx=CtxDep):
    f = await form_dict(request)
    back = f"/admin/etablissements/{f.get('etablissement_id')}"
    try:
        s = await svc.creer_salle(ctx, sc.SalleIn(**f))
    except (ServiceError, ValidationError) as ex:
        return await _err(request, ex, back)
    await flash(request, f"Salle « {s.nom} » créée.")
    return redirect(back, request)


@router.get("/salles/{sid}")
async def salle(request: Request, sid: uuid.UUID, ctx=CtxDep):
    ctx.exiger("admin")
    s = await svc.salle(ctx, sid)
    autres = [b for b in await svc.bornes(ctx) if sid not in {x.id for x in b.salles}]
    return await render(request, "admin/salle.html", s=s, autres=autres,
                        etabs=await svc.etablissements(ctx),
                        qr=affiches.svg(affiches.adresse(ctx.tenant.slug, s.code), titre=f"QR code de {s.nom}"),
                        adresse_qr=affiches.adresse_lisible(ctx.tenant.slug, s.code))


# ---------------------------------------------------------------------------
# Affiches QR des salles
# ---------------------------------------------------------------------------
def _taille(taille: str | float | None, defaut: float = 7.0) -> float:
    try:
        return min(15.0, max(2.0, round(float(str(taille).replace(",", ".")), 1)))
    except (TypeError, ValueError):
        return defaut


@router.get("/affiches")
async def affiches_page(request: Request, ctx=CtxDep, etablissement: str = "", taille: str = "7",
                        mise: str = "page", couleur: str = "couleur"):
    ctx.exiger("directeur")
    etabs = await svc.etablissements(ctx)
    eid = parse_uuid(etablissement) or (etabs[0].id if etabs else None)
    toutes = await svc.salles(ctx, eid) if eid else []
    choisies = set(request.query_params.getlist("salles"))
    salles_choisies = [s for s in toutes if not choisies or str(s.id) in choisies]
    t, nb = _taille(taille), couleur == "nb"
    cartes = [{"salle": s, "adresse": affiches.adresse_lisible(ctx.tenant.slug, s.code),
               "svg": affiches.svg(affiches.adresse(ctx.tenant.slug, s.code), t * 10, nb, titre=f"QR code de {s.nom}")}
              for s in salles_choisies]
    return await render(request, "admin/affiches.html", etabs=etabs, eid=eid, toutes=toutes, choisies=choisies,
                        cartes=cartes, taille=t, mise="planche" if mise == "planche" else "page", couleur=couleur)


@router.get("/salles/{sid}/qr.{fmt}")
async def qr_salle(request: Request, sid: uuid.UUID, fmt: str, ctx=CtxDep, taille: str = "7", couleur: str = "couleur"):
    ctx.exiger("directeur")
    s = await svc.salle(ctx, sid)
    url, t, nb = affiches.adresse(ctx.tenant.slug, s.code), _taille(taille), couleur == "nb"
    ascii_ = unicodedata.normalize("NFKD", f"{s.etablissement.nom}-{s.nom}").encode("ascii", "ignore").decode()
    nom = "qr-" + re.sub(r"[^a-z0-9]+", "-", ascii_.lower()).strip("-")
    if fmt == "svg":
        return Response(affiches.svg(url, t * 10, nb, titre=f"QR code de {s.nom}"), media_type="image/svg+xml",
                        headers={"Content-Disposition": f'attachment; filename="{nom}.svg"'})
    if fmt == "png":
        return Response(affiches.png(url, t * 10, noir_blanc=nb), media_type="image/png",
                        headers={"Content-Disposition": f'attachment; filename="{nom}.png"'})
    return Response(status_code=404)


@router.post("/salles/{sid}/code")
@action("POST /api/v1/salles/{salle_id}/code")
async def renouveler_code(request: Request, sid: uuid.UUID, ctx=CtxDep):
    f = await form_dict(request)
    try:
        s = await svc.renouveler_code(ctx, sid)
    except ServiceError as ex:
        return await _err(request, ex, "/admin/affiches")
    await flash(request, f"Nouvelle adresse pour {s.nom} : imprimez la nouvelle affiche, les anciennes ne fonctionnent plus.")
    if f.get("retour") == "affiches":
        return redirect(f"/admin/affiches?etablissement={s.etablissement_id}&salles={s.id}", request)
    return redirect(f"/admin/salles/{sid}", request)


@router.post("/salles/{sid}")
@action("PUT /api/v1/salles/{salle_id}")
async def modifier_salle(request: Request, sid: uuid.UUID, ctx=CtxDep):
    f = await form_dict(request)
    try:
        await svc.modifier_salle(ctx, sid, sc.SalleIn(**f))
        await flash(request, "Salle enregistrée.")
    except (ServiceError, ValidationError) as ex:
        return await _err(request, ex, f"/admin/salles/{sid}")
    return redirect(f"/admin/salles/{sid}", request)


@router.post("/salles/{sid}/supprimer")
@action("DELETE /api/v1/salles/{salle_id}")
async def supprimer_salle(request: Request, sid: uuid.UUID, ctx=CtxDep):
    s = await svc.salle(ctx, sid)
    await svc.supprimer_salle(ctx, sid)
    await flash(request, f"Salle « {s.nom} » supprimée.")
    return redirect(f"/admin/etablissements/{s.etablissement_id}", request)


@router.get("/salles/{sid}/bornes/ajouter")
async def ajouter_borne_page(request: Request, sid: uuid.UUID, ctx=CtxDep, switch: uuid.UUID | None = None):
    ctx.exiger("admin")
    s = await svc.salle(ctx, sid)
    eqs = await svc.equipements(ctx)
    return await render(request, "admin/borne_ajout.html", s=s, switchs=[e for e in eqs if e.type == "switch"],
                        controleurs=[e for e in eqs if e.type == "controleur"], choisi=switch)


@router.post("/equipements/{eid}/ports")
async def demander_ports(request: Request, eid: uuid.UUID, ctx=CtxDep):
    """Lit les ports réels du switch (tâche exécutée par le worker)."""
    t = await svc.creer_tache(ctx, "lister_ports", {"equipement_id": str(eid)})
    return await render(request, "partials/tache.html", t=t, cible="ports", equipement_id=eid)


@router.post("/salles/{sid}/bornes")
@action("POST /api/v1/bornes")
async def ajouter_borne(request: Request, sid: uuid.UUID, ctx=CtxDep):
    f = await form_dict(request)
    try:
        data = {k: (v or None) for k, v in f.items() if k in sc.BorneIn.model_fields}
        data["salle_ids"] = [sid]
        data["libelle"] = f.get("libelle", "")
        data["pilotage"] = f.get("pilotage") or "poe"
        b = await svc.creer_borne(ctx, sc.BorneIn(**data))
    except (ServiceError, ValidationError) as ex:
        return await _err(request, ex, f"/admin/salles/{sid}/bornes/ajouter")
    await flash(request, f"Borne « {b.libelle} » ajoutée. Utilisez « Tester » pour la vérifier sur place.")
    return redirect(f"/admin/salles/{sid}", request)


@router.post("/salles/{sid}/associer")
@action("POST /api/v1/salles/{salle_id}/bornes/{borne_id}")
async def associer(request: Request, sid: uuid.UUID, ctx=CtxDep):
    f = await form_dict(request)
    bid = parse_uuid(f.get("borne_id"))
    if bid:
        await svc.associer(ctx, sid, bid)
        await flash(request, "Borne associée à la salle.")
    return redirect(f"/admin/salles/{sid}", request)


@router.post("/salles/{sid}/bornes/{bid}/dissocier")
@action("DELETE /api/v1/salles/{salle_id}/bornes/{borne_id}")
async def dissocier(request: Request, sid: uuid.UUID, bid: uuid.UUID, ctx=CtxDep):
    await svc.dissocier(ctx, sid, bid)
    await flash(request, "Borne retirée de la salle.")
    return redirect(f"/admin/salles/{sid}", request)


@router.post("/bornes/{bid}/tester")
@action("POST /api/v1/bornes/{borne_id}/test")
async def tester_borne(request: Request, bid: uuid.UUID, ctx=CtxDep):
    try:
        b = await svc.tester_borne(ctx, bid)
    except ServiceError as e:
        return toast(e.message)
    return toast(f"{b.libelle} est coupée 30 secondes : vérifiez sur place.", "ok")


@router.post("/bornes/{bid}/localiser")
@action("POST /api/v1/bornes/{borne_id}/localisation")
async def localiser_borne(request: Request, bid: uuid.UUID, ctx=CtxDep):
    await svc.creer_tache(ctx, "localiser", {"borne_id": str(bid), "secondes": 30})
    return toast("Demande de clignotement envoyée (30 s).", "ok")


@router.get("/bornes")
async def bornes(request: Request, ctx=CtxDep):
    ctx.exiger("admin")
    return await render(request, "admin/bornes.html", bornes=await svc.bornes(ctx),
                        equipements=await svc.equipements(ctx))


@router.get("/bornes/{bid}")
async def borne(request: Request, bid: uuid.UUID, ctx=CtxDep):
    ctx.exiger("admin")
    b = next((x for x in await svc.bornes(ctx) if x.id == bid), None)
    if b is None:
        return redirect("/admin/bornes", request)
    eqs = await svc.equipements(ctx)
    return await render(request, "admin/borne.html", b=b, switchs=[e for e in eqs if e.type == "switch"],
                        controleurs=[e for e in eqs if e.type == "controleur"])


@router.post("/bornes/{bid}")
@action("PUT /api/v1/bornes/{borne_id}")
async def modifier_borne(request: Request, bid: uuid.UUID, ctx=CtxDep):
    f = await form_dict(request)
    try:
        b = next(x for x in await svc.bornes(ctx) if x.id == bid)
        data = {k: (v or None) for k, v in f.items() if k in sc.BorneIn.model_fields}
        data["libelle"] = f.get("libelle", "")
        data["pilotage"] = f.get("pilotage") or "poe"
        data["salle_ids"] = [s.id for s in b.salles]
        await svc.modifier_borne(ctx, bid, sc.BorneIn(**data))
        await flash(request, "Borne enregistrée.")
    except (ServiceError, ValidationError) as ex:
        return await _err(request, ex, f"/admin/bornes/{bid}")
    return redirect(f"/admin/bornes/{bid}", request)


@router.post("/bornes/{bid}/supprimer")
@action("DELETE /api/v1/bornes/{borne_id}")
async def supprimer_borne(request: Request, bid: uuid.UUID, ctx=CtxDep):
    await svc.supprimer_borne(ctx, bid)
    await flash(request, "Borne supprimée.")
    return redirect("/admin/bornes", request)


@router.post("/plages")
@action("POST /api/v1/plages")
async def creer_plage(request: Request, ctx=CtxDep):
    f = await form_dict(request)
    back = f"/admin/etablissements/{f.get('etablissement_id')}"
    try:
        await svc.creer_plage(ctx, sc.PlageIn(etablissement_id=f.get("etablissement_id"),
                                              jours=[int(j) for j in _liste(f.get("jours"))],
                                              debut=f.get("debut"), fin=f.get("fin")))
        await flash(request, "Plage autorisée ajoutée.")
    except (ServiceError, ValidationError) as ex:
        return await _err(request, ex, back)
    return redirect(back, request)


@router.post("/plages/{pid}/supprimer")
@action("DELETE /api/v1/plages/{plage_id}")
async def supprimer_plage(request: Request, pid: uuid.UUID, ctx=CtxDep):
    f = await form_dict(request)
    await svc.supprimer_plage(ctx, pid)
    return redirect(f.get("retour") or "/admin/etablissements", request)


@router.post("/fermetures")
@action("POST /api/v1/fermetures")
async def creer_fermeture(request: Request, ctx=CtxDep):
    f = await form_dict(request)
    back = f.get("retour") or "/admin/etablissements"
    try:
        await svc.creer_fermeture(ctx, sc.FermetureIn(etablissement_id=f.get("etablissement_id") or None,
                                                      libelle=f.get("libelle", ""), debut=f.get("debut"),
                                                      fin=f.get("fin")))
        await flash(request, "Période de fermeture ajoutée.")
    except (ServiceError, ValidationError) as ex:
        return await _err(request, ex, back)
    return redirect(back, request)


@router.post("/fermetures/{fid}/supprimer")
@action("DELETE /api/v1/fermetures/{fermeture_id}")
async def supprimer_fermeture(request: Request, fid: uuid.UUID, ctx=CtxDep):
    f = await form_dict(request)
    await svc.supprimer_fermeture(ctx, fid)
    return redirect(f.get("retour") or "/admin/etablissements", request)


# ---------------------------------------------------------------------------
# Équipements
# ---------------------------------------------------------------------------
def _secret_depuis_form(f: dict) -> dict:
    return {k.removeprefix("secret_"): v for k, v in f.items() if k.startswith("secret_") and v}


def _params_depuis_form(f: dict) -> dict:
    out: dict = {}
    if f.get("methode") == "api":
        out["verifier_tls"] = f.get("param_verifier_tls") == "on"
    for k, v in f.items():
        if k.startswith("param_") and v != "" and k != "param_verifier_tls":
            key = k.removeprefix("param_")
            if v in ("on", "true"):
                v = True
            elif v == "false":
                v = False
            out[key] = v
    return out


@router.get("/equipements")
async def equipements(request: Request, ctx=CtxDep):
    eqs = await svc.equipements(ctx)
    nb = {e.id: 0 for e in eqs}
    for b in await svc.bornes(ctx):
        for k in (b.switch_id, b.controleur_id):
            if k in nb:
                nb[k] += 1
    return await render(request, "admin/equipements.html", eqs=eqs, nb=nb)


@router.get("/equipements/nouveau")
async def nouvel_equipement(request: Request, ctx=CtxDep, methode: str = "snmp"):
    ctx.exiger("admin")
    return await render(request, "admin/equipement_form.html", e=None, methode=methode,
                        drivers=registry.catalogue(), profils=await svc.profils(ctx),
                        netmiko_types=profilm.NETMIKO_TYPES)


@router.post("/equipements")
@action("POST /api/v1/equipements")
async def creer_equipement(request: Request, ctx=CtxDep):
    f = await form_dict(request)
    try:
        d = sc.EquipementIn(nom=f.get("nom", ""), ip=f.get("ip", ""), methode=f.get("methode", ""),
                            driver=f.get("driver") or None, netmiko_type=f.get("netmiko_type") or None,
                            profil_id=f.get("profil_id") or None, params=_params_depuis_form(f),
                            max_ops=int(f.get("max_ops") or 2))
        e = await svc.creer_equipement(ctx, d, _secret_depuis_form(f))
    except (ServiceError, ValidationError, ValueError) as ex:
        return await _err(request, ex, f"/admin/equipements/nouveau?methode={f.get('methode', 'snmp')}")
    await flash(request, f"« {e.nom} » enregistré ; ses secrets sont dans le coffre. Testez la connexion.")
    return redirect(f"/admin/equipements/{e.id}", request)


@router.get("/equipements/{eid}")
async def equipement(request: Request, eid: uuid.UUID, ctx=CtxDep):
    ctx.exiger("admin")
    e = next((x for x in await svc.equipements(ctx) if x.id == eid), None)
    if e is None:
        return redirect("/admin/equipements", request)
    derniere = await svc.derniere_tache(ctx, "test_connexion", "equipement_id", str(eid))
    detect = await svc.derniere_tache(ctx, "detecter", "equipement_id", str(eid))
    bornes = [b for b in await svc.bornes(ctx) if eid in (b.switch_id, b.controleur_id)]
    return await render(request, "admin/equipement.html", e=e, derniere=derniere, detect=detect, bornes=bornes,
                        drivers=registry.catalogue(), profils=await svc.profils(ctx),
                        netmiko_types=profilm.NETMIKO_TYPES)


@router.post("/equipements/{eid}")
@action("PUT /api/v1/equipements/{equipement_id}")
async def modifier_equipement(request: Request, eid: uuid.UUID, ctx=CtxDep):
    f = await form_dict(request)
    try:
        d = sc.EquipementIn(nom=f.get("nom", ""), ip=f.get("ip", ""), methode=f.get("methode", ""),
                            driver=f.get("driver") or None, netmiko_type=f.get("netmiko_type") or None,
                            profil_id=f.get("profil_id") or None, params=_params_depuis_form(f),
                            max_ops=int(f.get("max_ops") or 2))
        await svc.modifier_equipement(ctx, eid, d)
        await flash(request, "Équipement enregistré.")
    except (ServiceError, ValidationError, ValueError) as ex:
        return await _err(request, ex, f"/admin/equipements/{eid}")
    return redirect(f"/admin/equipements/{eid}", request)


@router.post("/equipements/{eid}/secret")
@action("PUT /api/v1/equipements/{equipement_id}/secret")
async def secret(request: Request, eid: uuid.UUID, ctx=CtxDep):
    f = await form_dict(request)
    try:
        await svc.remplacer_secret(ctx, eid, _secret_depuis_form(f))
        await flash(request, "Secret remplacé dans le coffre.")
    except ServiceError as ex:
        return await _err(request, ex, f"/admin/equipements/{eid}")
    return redirect(f"/admin/equipements/{eid}", request)


@router.post("/equipements/{eid}/identite")
@action("POST /api/v1/equipements/{equipement_id}/identite")
async def accepter_identite(request: Request, eid: uuid.UUID, ctx=CtxDep):
    f = await form_dict(request)
    try:
        await svc.accepter_identite(ctx, eid, f.get("empreinte", ""))
        await flash(request, "Nouvelle identité acceptée : le pilotage reprend.")
    except ServiceError as ex:
        return await _err(request, ex, f"/admin/equipements/{eid}")
    return redirect(f"/admin/equipements/{eid}", request)


@router.post("/equipements/{eid}/supprimer")
@action("DELETE /api/v1/equipements/{equipement_id}")
async def supprimer_equipement(request: Request, eid: uuid.UUID, ctx=CtxDep):
    try:
        await svc.supprimer_equipement(ctx, eid)
    except ServiceError as ex:
        return await _err(request, ex, f"/admin/equipements/{eid}")
    await flash(request, "Équipement supprimé (et son secret).")
    return redirect("/admin/equipements", request)


@router.post("/equipements/{eid}/tester")
@action("POST /api/v1/equipements/{equipement_id}/test")
async def tester_equipement(request: Request, eid: uuid.UUID, ctx=CtxDep):
    t = await svc.creer_tache(ctx, "test_connexion", {"equipement_id": str(eid)})
    return await render(request, "partials/tache.html", t=t, cible="test")


@router.post("/equipements/{eid}/detecter")
@action("POST /api/v1/equipements/{equipement_id}/detection")
async def detecter(request: Request, eid: uuid.UUID, ctx=CtxDep):
    t = await svc.creer_tache(ctx, "detecter", {"equipement_id": str(eid)})
    return await render(request, "partials/tache.html", t=t, cible="detect", equipement_id=eid)


@router.post("/equipements/{eid}/type")
async def confirmer_type(request: Request, eid: uuid.UUID, ctx=CtxDep):
    f = await form_dict(request)
    e = next(x for x in await svc.equipements(ctx) if x.id == eid)
    e.netmiko_type = f.get("netmiko_type") or None
    ctx.journal("config", "type_netmiko_confirme", equipement_id=e.id, details={"type": e.netmiko_type})
    await ctx.db.commit()
    await flash(request, f"Type Netmiko confirmé : {e.netmiko_type}.")
    return redirect(f"/admin/equipements/{eid}", request)


@router.get("/taches/{tid}")
async def tache(request: Request, tid: uuid.UUID, ctx=CtxDep, cible: str = "test", equipement_id: str = "",
                port: str = ""):
    t = await svc.tache(ctx, tid)
    return await render(request, "partials/tache.html", t=t, cible=cible, equipement_id=equipement_id, port=port)


# ---------------------------------------------------------------------------
# Profils constructeurs
# ---------------------------------------------------------------------------
@router.get("/profils")
async def profils(request: Request, ctx=CtxDep):
    ctx.exiger("admin")
    return await render(request, "admin/profils.html", profils=await svc.profils(ctx))


@router.get("/profils/schema.json")
async def profil_schema(request: Request, ctx=CtxDep):
    return Response(json.dumps(profilm.json_schema(), ensure_ascii=False, indent=2), media_type="application/json")


@router.get("/profils/nouveau")
async def profil_nouveau(request: Request, ctx=CtxDep, depuis: uuid.UUID | None = None):
    ctx.exiger("admin")
    data = None
    if depuis:
        src = next((p for p in await svc.profils(ctx) if p.id == depuis), None)
        if src:
            data = {**src.data, "nom": src.data["nom"] + " (copie)"}
    data = data or {"nom": "", "netmiko_type": "hp_procurve", "allumer": ["interface {port}", "power-over-ethernet"],
                    "eteindre": ["interface {port}", "no power-over-ethernet"],
                    "etat": {"commande": "show power-over-ethernet {port}", "expression": r"Power Enable\s*:\s*(\w+)",
                             "allume": "Yes", "eteint": "No"}, "sauvegarder_config": False}
    return await render(request, "admin/profil.html", p=None, data=data, yaml=profilm.to_yaml(data),
                        netmiko_types=profilm.NETMIKO_TYPES, switchs=[e for e in await svc.equipements(ctx, "switch")
                                                                      if e.methode == "ssh"])


@router.get("/profils/{pid}")
async def profil(request: Request, pid: uuid.UUID, ctx=CtxDep):
    ctx.exiger("admin")
    p = next((x for x in await svc.profils(ctx) if x.id == pid), None)
    if p is None:
        return redirect("/admin/profils", request)
    return await render(request, "admin/profil.html", p=p, data=p.data, yaml=profilm.to_yaml(p.data),
                        netmiko_types=profilm.NETMIKO_TYPES,
                        switchs=[e for e in await svc.equipements(ctx, "switch") if e.methode == "ssh"])


def _profil_depuis_form(f: dict) -> dict | str:
    if f.get("mode") == "yaml":
        return f.get("yaml", "")
    lignes = lambda k: [x.strip() for x in (f.get(k) or "").splitlines() if x.strip()]  # noqa: E731
    d: dict = {
        "nom": f.get("nom", ""), "constructeur": f.get("constructeur", ""),
        "modeles": [x.strip() for x in (f.get("modeles") or "").split(",") if x.strip()],
        "netmiko_type": f.get("netmiko_type", ""), "allumer": lignes("allumer"), "eteindre": lignes("eteindre"),
        "etat": {"commande": f.get("etat_commande", ""), "expression": f.get("etat_expression", ""),
                 "allume": f.get("etat_allume", ""), "eteint": f.get("etat_eteint", "")},
        "sauvegarder_config": f.get("sauvegarder_config") == "on",
        "commande_sauvegarde": f.get("commande_sauvegarde") or "write memory",
    }
    if f.get("puissance_expression"):
        d["puissance"] = {"expression": f["puissance_expression"], "commande": f.get("puissance_commande") or None}
    if f.get("liste_commande"):
        d["liste_ports"] = {"commande": f["liste_commande"], "expression": f.get("liste_expression", "")}
    for k in ("prompt", "pagination"):
        if f.get(k):
            d[k] = f[k]
    if f.get("enable") == "on":
        d["enable"] = True
    return d


@router.post("/profils/basculer")
async def profil_basculer(request: Request, ctx=CtxDep):
    """Passe du formulaire au YAML (ou l'inverse) en validant la donnée commune."""
    f = await form_dict(request)
    cible = f.get("cible")
    src = _profil_depuis_form({**f, "mode": "yaml" if cible == "form" else "form"})
    try:
        p = svc.valider_profil(src)
        data, erreurs = p.model_dump(exclude_none=True), []
    except ServiceError as e:
        erreurs = e.message.split("; ")
        if isinstance(src, str):
            try:
                import yaml
                data = yaml.safe_load(src) or {}
            except Exception:
                data = {}
        else:
            data = src
    return await render(request, "partials/profil_editeur.html", data=data, yaml=profilm.to_yaml(data) if data else src,
                        mode=cible, erreurs=erreurs, netmiko_types=profilm.NETMIKO_TYPES)


@router.post("/profils/valider")
async def profil_valider(request: Request, ctx=CtxDep):
    f = await form_dict(request)
    try:
        svc.valider_profil(_profil_depuis_form(f))
        return await render(request, "partials/profil_validation.html", erreurs=[])
    except ServiceError as e:
        return await render(request, "partials/profil_validation.html", erreurs=e.message.split("; "))


@router.post("/profils")
@action("PUT /api/v1/profils/{profil_id}")
async def profil_enregistrer(request: Request, ctx=CtxDep):
    f = await form_dict(request)
    pid = parse_uuid(f.get("id"))
    try:
        p = await svc.enregistrer_profil(ctx, _profil_depuis_form(f), pid,
                                         plateforme=ctx.role == "plateforme" and f.get("portee") == "plateforme")
    except ServiceError as e:
        return toast(e.message)
    await flash(request, f"Profil « {p.nom} » enregistré.")
    return redirect(f"/admin/profils/{p.id}", request)


@router.post("/profils/{pid}/supprimer")
@action("DELETE /api/v1/profils/{profil_id}")
async def profil_supprimer(request: Request, pid: uuid.UUID, ctx=CtxDep):
    try:
        await svc.supprimer_profil(ctx, pid)
    except ServiceError as ex:
        return await _err(request, ex, f"/admin/profils/{pid}")
    await flash(request, "Profil supprimé.")
    return redirect("/admin/profils", request)


@router.get("/profils/{pid}/yaml")
@action("GET /api/v1/profils/{profil_id}")
async def profil_yaml(request: Request, pid: uuid.UUID, ctx=CtxDep):
    p = next((x for x in await svc.profils(ctx) if x.id == pid), None)
    if p is None:
        return Response(status_code=404)
    return Response(profilm.to_yaml(p.data), media_type="application/yaml",
                    headers={"Content-Disposition": f'attachment; filename="profil-{p.nom.replace(" ", "_")}.yaml"'})


@router.post("/profils/importer")
async def profil_importer(request: Request, fichier: UploadFile, ctx=CtxDep):
    try:
        p = await svc.enregistrer_profil(ctx, (await fichier.read(256 * 1024)).decode("utf-8"))
    except (ServiceError, UnicodeDecodeError) as ex:
        return await _err(request, ex, "/admin/profils")
    await flash(request, f"Profil « {p.nom} » importé.")
    return redirect(f"/admin/profils/{p.id}", request)


@router.post("/profils/tester")
@action("POST /api/v1/profils/test")
async def profil_tester(request: Request, ctx=CtxDep):
    f = await form_dict(request)
    try:
        p = svc.valider_profil(_profil_depuis_form(f))
        eid = parse_uuid(f.get("test_switch"))
        if not eid or not f.get("test_port"):
            raise ServiceError("choisissez un switch et un port")
        t = await svc.creer_tache(ctx, "tester_profil", {"equipement_id": str(eid), "port": f["test_port"],
                                                          "action": f.get("test_action", "etat"),
                                                          "profil": p.model_dump(exclude_none=True)})
    except ServiceError as e:
        return toast(e.message)
    return await render(request, "partials/tache.html", t=t, cible="profil")


# ---------------------------------------------------------------------------
# Utilisateurs, groupes, droits
# ---------------------------------------------------------------------------
@router.get("/utilisateurs")
async def utilisateurs(request: Request, ctx=CtxDep, etablissement: uuid.UUID | None = None):
    ctx.exiger("directeur")
    oidc = [p for p in await svc.providers(ctx) if p.type == "oidc" and p.config.get("api_client_credentials")] \
        if ctx.au_moins("admin") else []
    return await render(request, "admin/utilisateurs.html", users=await svc.utilisateurs(ctx, etablissement),
                        etabs=await svc.etablissements(ctx), etab_choisi=etablissement, nouveau_mdp=None, oidc=oidc)


@router.post("/utilisateurs")
@action("POST /api/v1/utilisateurs")
async def creer_utilisateur(request: Request, ctx=CtxDep):
    f = await form_dict(request)
    try:
        u, pw = await svc.creer_utilisateur(ctx, sc.UtilisateurIn(
            login=f.get("login", ""), nom=f.get("nom", ""), email=f.get("email", ""),
            role=f.get("role", "enseignant"), etablissement_id=f.get("etablissement_id") or None,
            mot_de_passe=f.get("mot_de_passe") or None, client_oidc=f.get("client_oidc") or None,
            fournisseur_id=f.get("fournisseur_id") or None))
    except (ServiceError, ValidationError) as ex:
        return await _err(request, ex, "/admin/utilisateurs")
    if pw and en_modale(request):
        return await secret_modale(request, "Compte créé", f"Le compte « {u.login} » est créé. Transmettez-lui son mot de passe initial par un canal sûr.",
                                   [("Mot de passe initial", pw)])
    msg = f"Compte « {u.login} » créé."
    if pw:
        msg += f" Mot de passe initial, à transmettre : {pw}"
    await flash(request, msg)
    return redirect("/admin/utilisateurs", request)


@router.get("/utilisateurs/{uid}")
async def utilisateur(request: Request, uid: uuid.UUID, ctx=CtxDep):
    ctx.exiger("directeur")
    u = next((x for x in await svc.utilisateurs(ctx) if x.id == uid), None)
    if u is None:
        return redirect("/admin/utilisateurs", request)
    ds = [d for d in await svc.droits(ctx) if d.utilisateur_id == uid]
    salles = {s.id: s for s in await svc.salles(ctx)}
    return await render(request, "admin/utilisateur.html", u=u, etabs=await svc.etablissements(ctx), droits=ds,
                        salles=salles, groupes_salles=await svc.groupes_salles(ctx))


@router.post("/utilisateurs/{uid}")
@action("PATCH /api/v1/utilisateurs/{utilisateur_id}")
async def modifier_utilisateur(request: Request, uid: uuid.UUID, ctx=CtxDep):
    f = await form_dict(request)
    data = {k: f[k] for k in ("nom", "email", "role") if k in f}
    if "etablissement_id" in f:
        data["etablissement_id"] = f["etablissement_id"] or None
    data["actif"] = f.get("actif") == "on"
    if f.get("reinit_mdp") == "on":
        data["mot_de_passe"] = f.get("mot_de_passe") or ""
    try:
        _, pw = await svc.modifier_utilisateur(ctx, uid, sc.UtilisateurMaj(**data))
    except (ServiceError, ValidationError) as ex:
        return await _err(request, ex, f"/admin/utilisateurs/{uid}")
    await flash(request, "Utilisateur enregistré." + (f" Nouveau mot de passe : {pw}" if pw else ""))
    return redirect(f"/admin/utilisateurs/{uid}", request)


@router.post("/utilisateurs/{uid}/totp")
@action("DELETE /api/v1/utilisateurs/{utilisateur_id}/totp")
async def reinit_totp(request: Request, uid: uuid.UUID, ctx=CtxDep):
    await svc.reinitialiser_totp(ctx, uid)
    await flash(request, "Double authentification réinitialisée : l'utilisateur la reconfigurera.")
    return redirect(f"/admin/utilisateurs/{uid}", request)


@router.post("/utilisateurs/{uid}/supprimer")
@action("DELETE /api/v1/utilisateurs/{utilisateur_id}")
async def supprimer_utilisateur(request: Request, uid: uuid.UUID, ctx=CtxDep):
    try:
        await svc.supprimer_utilisateur(ctx, uid)
    except ServiceError as ex:
        return await _err(request, ex, f"/admin/utilisateurs/{uid}")
    await flash(request, "Utilisateur supprimé.")
    return redirect("/admin/utilisateurs", request)


@router.get("/droits")
async def droits(request: Request, ctx=CtxDep):
    ctx.exiger("directeur")
    users = await svc.utilisateurs(ctx)
    return await render(request, "admin/droits.html", droits=await svc.droits(ctx),
                        users={u.id: u for u in users}, salles={s.id: s for s in await svc.salles(ctx)},
                        gu=await svc.groupes_utilisateurs(ctx), gs=await svc.groupes_salles(ctx),
                        etabs=await svc.etablissements(ctx))


@router.post("/droits")
@action("POST /api/v1/droits")
async def creer_droit(request: Request, ctx=CtxDep):
    f = await form_dict(request)
    qui, ou = f.get("qui", ""), f.get("ou", "")
    data = {"allumer": f.get("allumer") == "on", "planifier": f.get("planifier") == "on",
            "debut": f.get("debut") or None, "fin": f.get("fin") or None, "motif": f.get("motif", "")}
    if qui.startswith("u:"):
        data["utilisateur_id"] = qui[2:]
    elif qui.startswith("g:"):
        data["groupe_utilisateurs_id"] = qui[2:]
    if ou.startswith("s:"):
        data["salle_id"] = ou[2:]
    elif ou.startswith("g:"):
        data["groupe_salles_id"] = ou[2:]
    try:
        await svc.creer_droit(ctx, sc.DroitIn(**data))
        await flash(request, "Droit attribué.")
    except (ServiceError, ValidationError) as ex:
        return await _err(request, ex, f.get("retour") or "/admin/droits")
    return redirect(f.get("retour") or "/admin/droits", request)


@router.post("/droits/remplacement")
@action("POST /api/v1/droits/remplacement")
async def creer_remplacement(request: Request, ctx=CtxDep):
    f = await form_dict(request)
    try:
        ds = await svc.creer_remplacement(ctx, sc.RemplacementIn(
            remplacant_id=f.get("remplacant_id"), remplace_id=f.get("remplace_id"), debut=f.get("debut") or None,
            fin=f.get("fin") or None, motif=f.get("motif", "")))
        await flash(request, f"Remplacement enregistré : {len(ds)} salle{'s' if len(ds) > 1 else ''}, "
                             "retiré automatiquement après la date de fin.")
    except (ServiceError, ValidationError) as ex:
        return await _err(request, ex, f.get("retour") or "/admin/droits")
    return redirect(f.get("retour") or "/admin/droits", request)


@router.post("/droits/{did}/supprimer")
@action("DELETE /api/v1/droits/{droit_id}")
async def supprimer_droit(request: Request, did: uuid.UUID, ctx=CtxDep):
    f = await form_dict(request)
    await svc.supprimer_droit(ctx, did)
    await flash(request, "Droit retiré.")
    return redirect(f.get("retour") or "/admin/droits", request)


@router.post("/groupes/{kind}")
@action("POST /api/v1/groupes/{kind}")
async def enregistrer_groupe(request: Request, kind: str, ctx=CtxDep):
    f = await form_dict(request)
    if kind not in ("utilisateurs", "salles"):
        return redirect("/admin/droits", request)
    try:
        await svc.enregistrer_groupe(ctx, kind, sc.GroupeIn(etablissement_id=f.get("etablissement_id"),
                                                            nom=f.get("nom", ""), membres=_liste(f.get("membres"))),
                                     parse_uuid(f.get("id")))
        await flash(request, "Groupe enregistré.")
    except (ServiceError, ValidationError) as ex:
        return await _err(request, ex, "/admin/droits")
    return redirect("/admin/droits", request)


@router.post("/groupes/{kind}/{gid}/supprimer")
@action("DELETE /api/v1/groupes/{kind}/{groupe_id}")
async def supprimer_groupe(request: Request, kind: str, gid: uuid.UUID, ctx=CtxDep):
    await svc.supprimer_groupe(ctx, kind, gid)
    await flash(request, "Groupe supprimé.")
    return redirect("/admin/droits", request)


# ---------------------------------------------------------------------------
# Fournisseurs d'authentification
# ---------------------------------------------------------------------------
@router.get("/fournisseurs")
async def fournisseurs(request: Request, ctx=CtxDep):
    ctx.exiger("admin")
    return await render(request, "admin/fournisseurs.html", providers=await svc.providers(ctx))


@router.get("/fournisseurs/{pid}")
async def fournisseur(request: Request, pid: str, ctx=CtxDep, type: str = "ldap"):
    ctx.exiger("admin")
    p = None
    if pid != "nouveau":
        p = next((x for x in await svc.providers(ctx) if str(x.id) == pid), None)
        if p is None:
            return redirect("/admin/fournisseurs", request)
    from ...auth.ldap import LdapConfig
    from ...auth.oidc import OidcConfig
    t = p.type if p else type
    schema = (LdapConfig if t == "ldap" else OidcConfig).model_json_schema() if t in ("ldap", "oidc") else {"properties": {}}
    return await render(request, "admin/fournisseur.html", p=p, type=t, schema=schema,
                        etabs=await svc.etablissements(ctx))


@router.post("/fournisseurs")
@action("POST /api/v1/fournisseurs")
async def enregistrer_fournisseur(request: Request, ctx=CtxDep):
    f = await form_dict(request)
    pid = parse_uuid(f.get("id"))
    config = {k[4:]: v for k, v in f.items() if k.startswith("cfg_")}
    for k in {"ldap": ["verifier_tls"], "oidc": ["verifier_tls", "api_client_credentials"]}.get(f.get("type", ""), []):
        config[k] = f.get(f"cfg_{k}") == "on"
    rm = []
    for val, role, etab in zip(_liste(f.get("rm_valeur")), _liste(f.get("rm_role")), _liste(f.get("rm_etab"))):
        if val.strip():
            rm.append({"valeur": val.strip(), "role": role, **({"etablissement_id": etab} if etab else {})})
    try:
        p = await svc.enregistrer_provider(ctx, sc.ProviderIn(
            type=f.get("type", ""), nom=f.get("nom", ""), slug=f.get("slug", ""), actif=f.get("actif") == "on",
            ordre=int(f.get("ordre") or 0), config=config, role_map=rm), pid, f.get("secret") or None)
    except (ServiceError, ValidationError, ValueError) as ex:
        return await _err(request, ex, f"/admin/fournisseurs/{pid or 'nouveau'}?type={f.get('type', '')}")
    await flash(request, f"Fournisseur « {p.nom} » enregistré.")
    return redirect(f"/admin/fournisseurs/{p.id}", request)


@router.post("/fournisseurs/{pid}/tester")
@action("POST /api/v1/fournisseurs/{fournisseur_id}/test")
async def tester_fournisseur(request: Request, pid: uuid.UUID, ctx=CtxDep):
    try:
        return toast(await svc.tester_provider(ctx, pid), "ok")
    except ServiceError as e:
        return toast(e.message)


@router.post("/fournisseurs/{pid}/supprimer")
@action("DELETE /api/v1/fournisseurs/{fournisseur_id}")
async def supprimer_fournisseur(request: Request, pid: uuid.UUID, ctx=CtxDep):
    try:
        await svc.supprimer_provider(ctx, pid)
    except ServiceError as ex:
        return await _err(request, ex, f"/admin/fournisseurs/{pid}")
    await flash(request, "Fournisseur supprimé.")
    return redirect("/admin/fournisseurs", request)


# ---------------------------------------------------------------------------
# Import / export
# ---------------------------------------------------------------------------
@router.get("/fichiers")
async def page_fichiers(request: Request, ctx=CtxDep):
    ctx.exiger("admin")
    return await render(request, "admin/fichiers.html", rapport=None, colonnes=fichiers.COLONNES)


@router.get("/fichiers/{type_}.{fmt}")
@action("GET /api/v1/exports/{type_}")
async def exporter(request: Request, type_: str, fmt: str, ctx=CtxDep):
    rows = await fichiers.exporter(ctx, type_)
    data, mime = fichiers.ecrire(type_, rows, "xlsx" if fmt == "xlsx" else "csv")
    return Response(data, media_type=mime,
                    headers={"Content-Disposition": f'attachment; filename="quiethive-{type_}.{fmt}"'})


@router.post("/fichiers")
@action("POST /api/v1/imports/{type_}")
async def importer(request: Request, ctx=CtxDep):
    form = await request.form()
    up = form.get("fichier")
    type_ = str(form.get("type"))
    simulation = form.get("confirmer") != "1"
    if up is None or not hasattr(up, "read"):
        await flash(request, "Choisissez un fichier.", "err")
        return redirect("/admin/fichiers", request)
    contenu = await up.read(fichiers.TAILLE_MAX + 1)
    try:
        rapport = await fichiers.importer(ctx, type_, contenu, up.filename or "import.csv", simulation)
    except ServiceError as e:
        await flash(request, e.message, "err")
        return redirect("/admin/fichiers", request)
    import base64
    return await render(request, "admin/fichiers.html", rapport=rapport, colonnes=fichiers.COLONNES, type_=type_,
                        contenu_b64=base64.b64encode(contenu).decode() if simulation else "",
                        nom_fichier=up.filename)


@router.post("/fichiers/confirmer")
async def importer_confirmer(request: Request, ctx=CtxDep):
    import base64
    f = await form_dict(request)
    try:
        rapport = await fichiers.importer(ctx, f["type"], base64.b64decode(f["contenu_b64"]), f.get("nom_fichier", "x.csv"),
                                          simulation=False)
    except ServiceError as e:
        await flash(request, e.message, "err")
        return redirect("/admin/fichiers", request)
    return await render(request, "admin/fichiers.html", rapport=rapport, colonnes=fichiers.COLONNES, type_=f["type"],
                        contenu_b64="")


# ---------------------------------------------------------------------------
# Journal, alertes, statistiques, paramètres, jetons
# ---------------------------------------------------------------------------
def _periode(du: str | None, au: str | None, defaut_jours: int, now) -> tuple[dt.date, dt.date]:
    fin = dt.date.fromisoformat(au) if au else local(now).date()
    debut = dt.date.fromisoformat(du) if du else fin - dt.timedelta(days=defaut_jours - 1)
    return debut, fin


@router.get("/journal")
@action("GET /api/v1/journal")
async def journal(request: Request, ctx=CtxDep, categorie: str = "", du: str = "", au: str = "", format: str = ""):
    d1, d2 = _periode(du, au, 7, ctx.now)
    entries = await svc.journal(ctx, categorie or None, d1, d2, limite=5000 if format == "csv" else 500)
    if format == "csv":
        return Response(("﻿" + await svc.journal_csv(ctx, entries)).encode(), media_type="text/csv; charset=utf-8",
                        headers={"Content-Disposition": f'attachment; filename="journal-{d1}-{d2}.csv"'})
    return await render(request, "admin/journal.html", entries=await journal_texte.lignes(ctx, entries),
                        categories=journal_texte.CATEGORIES, categorie=categorie, du=d1, au=d2,
                        technique=ctx.au_moins("admin"))


@router.get("/alertes")
async def alertes(request: Request, ctx=CtxDep, toutes: bool = False):
    al = await svc.alertes(ctx, not toutes)
    return await render(request, "admin/alertes.html", alertes=al, toutes=toutes,
                        textes=await alertes_texte.rediger_toutes(ctx.db, al))


@router.post("/alertes/{aid}/clore")
@action("POST /api/v1/alertes/{alerte_id}/cloture")
async def clore_alerte(request: Request, aid: uuid.UUID, ctx=CtxDep):
    await svc.clore_alerte(ctx, aid)
    return redirect("/admin/alertes", request)


@router.get("/stats")
@action("GET /api/v1/stats")
async def page_stats(request: Request, ctx=CtxDep, du: str = "", au: str = "", etablissement: str = "",
                     salle: str = "", format: str = ""):
    ctx.exiger("directeur")
    d1, d2 = _periode(du, au, 30, ctx.now)
    etab = parse_uuid(etablissement)
    if not ctx.au_moins("admin"):
        etab = ctx.user.etablissement_id if ctx.user else None
    ind = await stats.indicateurs(ctx.db, ctx.tenant, d1, d2, etablissement_id=etab, salle_id=parse_uuid(salle))
    if format == "csv":
        return Response(("﻿" + stats.csv_indicateurs(ind)).encode(), media_type="text/csv; charset=utf-8",
                        headers={"Content-Disposition": f'attachment; filename="stats-{d1}-{d2}.csv"'})
    m = local(ctx.now).date().replace(day=1)
    mois_rapport = []
    for k in range(12):
        mois_rapport.append((f"{m:%Y-%m}", f"{MOIS[m.month - 1]} {m.year}" + (" (en cours)" if k == 0 else "")))
        m = (m - dt.timedelta(days=1)).replace(day=1)
    return await render(request, "admin/stats.html", ind=ind, semaines=stats.par_semaine(ind.as_dict()["par_jour"]),
                        etabs=await svc.etablissements(ctx), etab_choisi=etab, du=d1, au=d2, mois_rapport=mois_rapport)


@router.get("/rapport")
@action("GET /api/v1/rapport-conformite")
async def rapport_pdf(request: Request, ctx=CtxDep, mois: str = "", etablissement: str = ""):
    """Rapport de conformité du mois (PDF), pour le conseil d'école ou les élus."""
    ctx.exiger("directeur")
    try:
        r = await rapport.construire(ctx, rapport.mois_de(mois, local(ctx.now).date()), parse_uuid(etablissement))
    except ServiceError as ex:
        return await _err(request, ex, "/admin/stats")
    return Response(rapport.pdf(r), media_type="application/pdf",
                    headers={"Content-Disposition": f'inline; filename="{rapport.nom_fichier(r)}"'})


@router.get("/parametres")
async def parametres(request: Request, ctx=CtxDep):
    ctx.exiger("admin")
    sources = await calendrier.etat(ctx.db)
    return await render(request, "admin/parametres.html", academies=await calendrier.academies(ctx.db),
                        zones_feries=calendrier.ZONES_FERIES, maj_calendrier=sources.get("vacances"))


@router.post("/parametres")
@action("PATCH /api/v1/parametres")
async def enregistrer_parametres(request: Request, ctx=CtxDep):
    f = await form_dict(request)
    try:
        await svc.parametres(ctx, sc.TenantParams(
            nom=f.get("nom") or None, totp_politique=f.get("totp_politique") or None,
            prealumage_min=int(f["prealumage_min"]), demarrage_s=int(f["demarrage_s"]),
            duree_max_min=int(f["duree_max_min"]),
            durees_min=sorted({int(x) for x in f.get("durees_min", "").replace(" ", "").split(",") if x}),
            retention_mesures_j=int(f["retention_mesures_j"]), retention_journal_j=int(f["retention_journal_j"]),
            alertes_emails=[x.strip() for x in f.get("alertes_emails", "").split(",") if x.strip()],
            academie=f.get("academie", ""), feries_zone=f.get("feries_zone", ""),
            session_appareil_j=int(f.get("session_appareil_j") or 0),
            rapport_mensuel=f.get("rapport_mensuel") == "1"))
        await flash(request, "Paramètres enregistrés.")
    except (ServiceError, ValidationError, ValueError, KeyError) as ex:
        return await _err(request, ex, "/admin/parametres")
    return redirect("/admin/parametres", request)


@router.get("/jetons")
async def jetons(request: Request, ctx=CtxDep):
    ctx.exiger("admin")
    services = [u for u in await svc.utilisateurs(ctx) if u.role == "service"]
    return await render(request, "admin/jetons.html", jetons=await svc.jetons(ctx), services=services, nouveau=None)


@router.post("/jetons")
@action("POST /api/v1/jetons")
async def creer_jeton(request: Request, ctx=CtxDep):
    f = await form_dict(request)
    try:
        _, full = await svc.creer_jeton(ctx, sc.JetonIn(nom=f.get("nom", ""), portees=_liste(f.get("portees")),
                                                        expire_le=f.get("expire_le") or None,
                                                        utilisateur_id=f.get("utilisateur_id") or None))
    except (ServiceError, ValidationError) as ex:
        return await _err(request, ex, "/admin/jetons")
    if en_modale(request):
        return await secret_modale(request, "Jeton créé", "Le jeton est créé. Il s'utilise dans l'en-tête Authorization: Bearer.",
                                   [("Jeton", full)])
    services = [u for u in await svc.utilisateurs(ctx) if u.role == "service"]
    return await render(request, "admin/jetons.html", jetons=await svc.jetons(ctx), services=services, nouveau=full)


@router.post("/jetons/{jid}/revoquer")
@action("DELETE /api/v1/jetons/{jeton_id}")
async def revoquer_jeton(request: Request, jid: uuid.UUID, ctx=CtxDep):
    try:
        await svc.revoquer_jeton(ctx, jid)
    except Refus as ex:
        return await _err(request, ex, "/admin/jetons")
    await flash(request, "Jeton révoqué.")
    return redirect("/admin/jetons", request)
