"""Administration d'un tenant : référentiel, équipements, bornes, utilisateurs, droits."""
from __future__ import annotations

import csv
import datetime as dt
import io
import uuid

from pydantic import ValidationError
from sqlalchemy import func, or_, select, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import selectinload

from ..auth.base import fermer_sessions, hash_password, mot_de_passe_aleatoire, nouveau_jeton, politique_mot_de_passe
from ..db import notify
from ..drivers import profil as profilm
from ..drivers import registry
from ..drivers.base import empreinte
from ..models import (
    TACHE_RETIREE, Alerte, AuthProvider, Borne, Creneau, Droit, Equipement, Etablissement, Fermeture, GroupeSalles,
    GroupeSallesMembre, GroupeUtilisateurs, GroupeUtilisateursMembre, JetonApi, JetonIndex, Journal, PlageAutorisee, ProfilConstructeur, Salle,
    SalleBorne, Tache, Utilisateur, code_salle,
)
from ..secrets import auth_path, switch_path, vault
from . import calendrier
from . import droits as droits_mod
from . import schemas as sc
from .ctx import Conflit, Ctx, Introuvable, Invalide, Refus
from .droits import exiger_etablissement
from .temps import local
from .salles import CANAL_RECONCILE

CANAL_TACHE = "qh_tache"


async def _get(ctx: Ctx, model, id_: uuid.UUID, **kw):
    obj = await ctx.db.get(model, id_, **kw)
    if obj is None:
        raise Introuvable(f"{model.__tablename__} introuvable")
    return obj


async def _commit(ctx: Ctx, conflit: str = "cet élément existe déjà") -> None:
    try:
        await ctx.db.commit()
    except IntegrityError as e:
        await ctx.db.rollback()
        raise Conflit(conflit) from e


# ---------------------------------------------------------------------------
# Établissements, salles, plages, fermetures
# ---------------------------------------------------------------------------
async def etablissements(ctx: Ctx) -> list[Etablissement]:
    q = select(Etablissement).order_by(Etablissement.nom)
    if not ctx.au_moins("admin") and ctx.user:
        q = q.where(Etablissement.id == ctx.user.etablissement_id)
    return list((await ctx.db.scalars(q)).all())


def _horaires(d: sc.EtablissementCreation | sc.EtablissementIn) -> list[sc.Horaire]:
    modele = getattr(d, "modele_horaires", None)
    horaires = getattr(d, "horaires", None)
    if modele:
        try:
            return sc.horaires_du_modele(modele)
        except ValueError as ex:
            raise Invalide(str(ex), "modele_horaires") from None
    if horaires is None:
        return sc.horaires_du_modele("college" if d.profil == "secondaire" else "ecole")
    for h in horaires:
        if h.fin <= h.debut:
            raise Invalide("pour chaque plage, la fin doit suivre le début", "horaires")
    return horaires


async def creer_etablissement(ctx: Ctx, d: sc.EtablissementCreation | sc.EtablissementIn) -> Etablissement:
    ctx.exiger("admin", "admin")
    horaires = _horaires(d)
    e = Etablissement(tenant_id=ctx.tenant.id, **sc.EtablissementIn(**d.model_dump(include=set(
        sc.EtablissementIn.model_fields))).model_dump())
    ctx.db.add(e)
    await ctx.db.flush()
    for h in horaires:
        ctx.db.add(PlageAutorisee(tenant_id=ctx.tenant.id, etablissement_id=e.id, jours=h.jours,
                                  debut=h.debut, fin=h.fin))
    ctx.journal("config", "etablissement_cree", details={"nom": e.nom, "plages": len(horaires)})
    await _commit(ctx, "un établissement porte déjà ce nom")
    return e


async def appliquer_modele(ctx: Ctx, etablissement_id: uuid.UUID, modele: str) -> list[PlageAutorisee]:
    """Remplace toutes les plages autorisées d'un établissement par celles d'un modèle."""
    ctx.exiger("admin", "admin")
    e = await _get(ctx, Etablissement, etablissement_id)
    try:
        horaires = sc.horaires_du_modele(modele)
    except ValueError as ex:
        raise Invalide(str(ex), "modele") from None
    for p in (await ctx.db.scalars(select(PlageAutorisee).where(PlageAutorisee.etablissement_id == e.id))).all():
        await ctx.db.delete(p)
    out = [PlageAutorisee(tenant_id=ctx.tenant.id, etablissement_id=e.id, jours=h.jours, debut=h.debut, fin=h.fin)
           for h in horaires]
    ctx.db.add_all(out)
    ctx.journal("config", "modele_horaires_applique", details={"etablissement": e.nom, "modele": modele})
    await notify(ctx.db, CANAL_RECONCILE, str(ctx.tenant.id))
    await ctx.db.commit()
    return out


async def modifier_etablissement(ctx: Ctx, id_: uuid.UUID, d: sc.EtablissementIn) -> Etablissement:
    ctx.exiger("admin", "admin")
    e = await _get(ctx, Etablissement, id_)
    avant = e.calendrier_officiel
    for k, v in d.model_dump().items():
        setattr(e, k, v)
    details = {"nom": e.nom}
    if avant != e.calendrier_officiel:
        details["calendrier_officiel"] = e.calendrier_officiel
        await notify(ctx.db, CANAL_RECONCILE, str(ctx.tenant.id))
    ctx.journal("config", "etablissement_modifie", details=details)
    await _commit(ctx, "un établissement porte déjà ce nom")
    return e


async def supprimer_etablissement(ctx: Ctx, id_: uuid.UUID) -> None:
    ctx.exiger("admin", "admin")
    e = await _get(ctx, Etablissement, id_)
    if await ctx.db.scalar(select(func.count()).select_from(Salle).where(Salle.etablissement_id == id_)):
        raise Conflit("supprimez d'abord les salles de cet établissement")
    ctx.journal("config", "etablissement_supprime", details={"nom": e.nom})
    await ctx.db.delete(e)
    await ctx.db.commit()


async def salles(ctx: Ctx, etablissement_id: uuid.UUID | None = None) -> list[Salle]:
    q = select(Salle).options(selectinload(Salle.bornes).selectinload(Borne.switch),
                              selectinload(Salle.etablissement)).order_by(Salle.nom)
    if etablissement_id:
        q = q.where(Salle.etablissement_id == etablissement_id)
    if not ctx.au_moins("admin") and ctx.user:
        q = q.where(Salle.etablissement_id == ctx.user.etablissement_id)
    return list((await ctx.db.scalars(q)).all())


async def salle(ctx: Ctx, id_: uuid.UUID) -> Salle:
    s = await _get(ctx, Salle, id_, options=[selectinload(Salle.bornes).selectinload(Borne.switch),
                                             selectinload(Salle.bornes).selectinload(Borne.salles),
                                             selectinload(Salle.etablissement)])
    exiger_etablissement(ctx, s.etablissement_id)
    return s


async def renouveler_code(ctx: Ctx, id_: uuid.UUID) -> Salle:
    """Nouvelle adresse courte : les affiches déjà imprimées de la salle ne mènent plus nulle part."""
    ctx.exiger("directeur")
    s = await salle(ctx, id_)
    ancien = s.code
    while True:
        nouveau = code_salle()
        if not await ctx.db.scalar(select(func.count()).select_from(Salle).where(Salle.code == nouveau)):
            break
    s.code = nouveau
    ctx.journal("config", "code_salle_renouvele", salle_id=s.id, details={"salle": s.nom, "ancien": ancien})
    await ctx.db.commit()
    return s


async def creer_salle(ctx: Ctx, d: sc.SalleIn) -> Salle:
    ctx.exiger("admin", "admin")
    await _get(ctx, Etablissement, d.etablissement_id)
    s = Salle(tenant_id=ctx.tenant.id, **d.model_dump())
    ctx.db.add(s)
    ctx.journal("config", "salle_creee", details={"nom": s.nom})
    await _commit(ctx, "une salle porte déjà ce nom dans cet établissement")
    return s


async def modifier_salle(ctx: Ctx, id_: uuid.UUID, d: sc.SalleIn) -> Salle:
    ctx.exiger("admin", "admin")
    s = await _get(ctx, Salle, id_)
    s.nom, s.etablissement_id = d.nom, d.etablissement_id
    ctx.journal("config", "salle_modifiee", salle_id=s.id, details={"nom": s.nom})
    await _commit(ctx, "une salle porte déjà ce nom dans cet établissement")
    return s


async def supprimer_salle(ctx: Ctx, id_: uuid.UUID) -> None:
    ctx.exiger("admin", "admin")
    s = await _get(ctx, Salle, id_)
    ctx.journal("config", "salle_supprimee", salle_id=s.id, details={"nom": s.nom})
    await ctx.db.delete(s)
    await notify(ctx.db, CANAL_RECONCILE, str(ctx.tenant.id))
    await ctx.db.commit()


async def plages(ctx: Ctx, etablissement_id: uuid.UUID) -> list[PlageAutorisee]:
    return list((await ctx.db.scalars(select(PlageAutorisee).where(
        PlageAutorisee.etablissement_id == etablissement_id).order_by(PlageAutorisee.debut))).all())


async def creer_plage(ctx: Ctx, d: sc.PlageIn) -> PlageAutorisee:
    ctx.exiger("admin", "admin")
    if d.fin <= d.debut:
        raise Invalide("la fin doit suivre le début", "fin")
    p = PlageAutorisee(tenant_id=ctx.tenant.id, **d.model_dump())
    ctx.db.add(p)
    etab = await ctx.db.get(Etablissement, d.etablissement_id)
    ctx.journal("config", "plage_creee", details={"etablissement": etab.nom if etab else "", "jours": d.jours,
                                                   "debut": str(d.debut), "fin": str(d.fin)})
    await notify(ctx.db, CANAL_RECONCILE, str(ctx.tenant.id))
    await ctx.db.commit()
    return p


async def supprimer_plage(ctx: Ctx, id_: uuid.UUID) -> None:
    ctx.exiger("admin", "admin")
    p = await _get(ctx, PlageAutorisee, id_)
    etab = await ctx.db.get(Etablissement, p.etablissement_id)
    ctx.journal("config", "plage_supprimee", details={"etablissement": etab.nom if etab else "", "jours": p.jours,
                                                       "debut": str(p.debut), "fin": str(p.fin)})
    await ctx.db.delete(p)
    await notify(ctx.db, CANAL_RECONCILE, str(ctx.tenant.id))
    await ctx.db.commit()


async def fermetures(ctx: Ctx) -> list[Fermeture]:
    return list((await ctx.db.scalars(select(Fermeture).order_by(Fermeture.debut.desc()))).all())


async def creer_fermeture(ctx: Ctx, d: sc.FermetureIn) -> Fermeture:
    ctx.exiger("admin", "admin")
    if d.fin < d.debut:
        raise Invalide("la fin précède le début", "fin")
    f = Fermeture(tenant_id=ctx.tenant.id, **d.model_dump())
    ctx.db.add(f)
    ctx.journal("config", "fermeture_creee", details={"libelle": d.libelle, "debut": str(d.debut), "fin": str(d.fin)})
    await notify(ctx.db, CANAL_RECONCILE, str(ctx.tenant.id))
    await ctx.db.commit()
    return f


async def supprimer_fermeture(ctx: Ctx, id_: uuid.UUID) -> None:
    ctx.exiger("admin", "admin")
    f = await _get(ctx, Fermeture, id_)
    ctx.journal("config", "fermeture_supprimee", details={"libelle": f.libelle})
    await ctx.db.delete(f)
    await ctx.db.commit()


# ---------------------------------------------------------------------------
# Équipements (switchs et contrôleurs) et secrets
# ---------------------------------------------------------------------------
DRIVER_PAR_METHODE = {"snmp": "snmp_rfc3621", "ssh": "ssh_profil"}


async def equipements(ctx: Ctx, type_: str | None = None) -> list[Equipement]:
    ctx.exiger("admin")
    q = select(Equipement).options(selectinload(Equipement.profil)).order_by(Equipement.nom)
    if type_:
        q = q.where(Equipement.type == type_)
    return list((await ctx.db.scalars(q)).all())


def _valider_equipement(d: sc.EquipementIn) -> tuple[str, str]:
    driver = d.driver or DRIVER_PAR_METHODE.get(d.methode)
    if not driver:
        raise Invalide("choisissez le driver de l'API", "driver")
    try:
        cls = registry.get(driver)
    except KeyError as e:
        raise Invalide(str(e), "driver") from e
    if cls.methode != d.methode:
        raise Invalide(f"le driver {driver} utilise la méthode {cls.methode}", "driver")
    try:
        params = cls.Params(**(d.params or {})).model_dump()
    except ValidationError as e:
        raise Invalide("paramètres invalides : " + "; ".join(profilm.erreurs(e)), "params") from e
    d.params = params
    return driver, cls.type


async def creer_equipement(ctx: Ctx, d: sc.EquipementIn, secret: dict | None = None) -> Equipement:
    ctx.exiger("admin", "admin")
    driver, type_ = _valider_equipement(d)
    if d.methode == "ssh" and not d.profil_id:
        raise Invalide("choisissez un profil constructeur (le type pourra être détecté ensuite)", "profil_id")
    if d.profil_id:
        await _get(ctx, ProfilConstructeur, d.profil_id)
    e = Equipement(tenant_id=ctx.tenant.id, nom=d.nom, ip=d.ip, methode=d.methode, driver=driver, type=type_,
                   netmiko_type=d.netmiko_type, profil_id=d.profil_id, params=d.params, max_ops=d.max_ops)
    ctx.db.add(e)
    try:
        await ctx.db.flush()
    except IntegrityError as ex:
        await ctx.db.rollback()
        raise Conflit("un équipement de ce type existe déjà à cette adresse") from ex
    if secret:
        await _ecrire_secret(ctx, e, secret)
    ctx.journal("config", "equipement_cree", equipement_id=e.id,
                details={"nom": e.nom, "ip": e.ip, "methode": e.methode, "driver": driver})
    await _commit(ctx)
    return e


async def modifier_equipement(ctx: Ctx, id_: uuid.UUID, d: sc.EquipementIn) -> Equipement:
    ctx.exiger("admin", "admin")
    e = await _get(ctx, Equipement, id_)
    driver, type_ = _valider_equipement(d)
    if d.profil_id:
        await _get(ctx, ProfilConstructeur, d.profil_id)
    if e.ip != d.ip or (e.params or {}).get("port_tcp") != d.params.get("port_tcp"):
        e.cle_ssh = e.cle_ssh_refusee = ""      # une autre machine : son identité sera retenue à la prochaine connexion
    e.nom, e.ip, e.methode, e.driver, e.type = d.nom, d.ip, d.methode, driver, type_
    e.netmiko_type, e.profil_id, e.params, e.max_ops = d.netmiko_type, d.profil_id, d.params, d.max_ops
    ctx.journal("config", "equipement_modifie", equipement_id=e.id, details={"nom": e.nom, "ip": e.ip})
    await _commit(ctx, "un équipement de ce type existe déjà à cette adresse")
    return e


async def _ecrire_secret(ctx: Ctx, e: Equipement, secret: dict) -> None:
    cls = registry.get(e.driver)
    clean = {k: v for k, v in secret.items() if v not in (None, "")}
    try:
        cls.Secret(**clean)
    except ValidationError as ex:
        raise Invalide("secret invalide : " + "; ".join(profilm.erreurs(ex))) from ex
    path = switch_path(ctx.tenant.id, e.id)
    await vault().write(path, clean)
    e.secret_ref, e.secret_maj_at = path, dt.datetime.now(dt.UTC)


async def remplacer_secret(ctx: Ctx, id_: uuid.UUID, secret: dict) -> None:
    ctx.exiger("admin", "admin")
    e = await _get(ctx, Equipement, id_)
    await _ecrire_secret(ctx, e, secret)
    ctx.journal("config", "secret_remplace", equipement_id=e.id, details={"nom": e.nom})
    await ctx.db.commit()


async def accepter_identite(ctx: Ctx, id_: uuid.UUID, empreinte_vue: str) -> Equipement:
    """Switch remplacé ou réinitialisé : l'admin accepte la nouvelle identité SSH, dont il confirme l'empreinte."""
    ctx.exiger("admin", "admin")
    e = await _get(ctx, Equipement, id_)
    if not e.cle_ssh_refusee or empreinte(e.cle_ssh_refusee) != empreinte_vue.strip():
        raise Conflit("cette identité n'est plus celle que l'équipement présente : rechargez la page")
    ctx.journal("config", "identite_acceptee", equipement_id=e.id,
                details={"nom": e.nom, "avant": empreinte(e.cle_ssh), "empreinte": empreinte(e.cle_ssh_refusee)})
    e.cle_ssh, e.cle_ssh_refusee = e.cle_ssh_refusee, ""
    await notify(ctx.db, CANAL_RECONCILE, str(ctx.tenant.id))
    await ctx.db.commit()
    return e


async def supprimer_equipement(ctx: Ctx, id_: uuid.UUID) -> None:
    ctx.exiger("admin", "admin")
    e = await _get(ctx, Equipement, id_)
    if await ctx.db.scalar(select(func.count()).select_from(Borne).where(
            or_(Borne.switch_id == id_, Borne.controleur_id == id_))):
        raise Conflit("des bornes utilisent encore cet équipement")
    await verifier_ports_eteints(ctx, e)
    if e.secret_ref:
        await vault().delete(e.secret_ref)
    ctx.journal("config", "equipement_supprime", equipement_id=e.id, details={"nom": e.nom, "ip": e.ip})
    await ctx.db.delete(e)
    await ctx.db.commit()


async def creer_tache(ctx: Ctx, type_: str, params: dict) -> Tache:
    ctx.exiger("admin", "admin")
    t = Tache(tenant_id=ctx.tenant.id, type=type_, params=params, auteur_id=ctx.user.id if ctx.user else None)
    ctx.db.add(t)
    await ctx.db.flush()
    await notify(ctx.db, CANAL_TACHE, str(ctx.tenant.id))
    await ctx.db.commit()
    return t


async def tache(ctx: Ctx, id_: uuid.UUID) -> Tache:
    ctx.exiger("admin")
    return await _get(ctx, Tache, id_)


async def derniere_tache(ctx: Ctx, type_: str, cle: str, valeur: str) -> Tache | None:
    return await ctx.db.scalar(select(Tache).where(Tache.type == type_, Tache.params[cle].astext == valeur)
                               .order_by(Tache.created_at.desc()).limit(1))


# ---------------------------------------------------------------------------
# Bornes
# ---------------------------------------------------------------------------
async def bornes(ctx: Ctx) -> list[Borne]:
    ctx.exiger("directeur")
    q = select(Borne).options(selectinload(Borne.switch), selectinload(Borne.controleur),
                              selectinload(Borne.salles).selectinload(Salle.etablissement)).order_by(Borne.libelle)
    if not ctx.au_moins("admin"):
        q = q.where(Borne.id.in_(select(SalleBorne.borne_id).join(Salle, Salle.id == SalleBorne.salle_id)
                                 .where(Salle.etablissement_id == ctx.user.etablissement_id)))
    return list((await ctx.db.scalars(q)).all())


async def _valider_borne(ctx: Ctx, d: sc.BorneIn) -> None:
    if d.pilotage == "poe":
        if not d.switch_id or not d.port:
            raise Invalide("choisissez le switch et le port de la borne", "port")
        sw = await _get(ctx, Equipement, d.switch_id)
        if sw.type != "switch":
            raise Invalide("l'équipement choisi n'est pas un switch", "switch_id")
        autre = await ctx.db.scalar(select(Borne).where(Borne.switch_id == d.switch_id, Borne.port == d.port))
        if autre is not None and autre.libelle != d.libelle:
            raise Conflit(f"le port {d.port} est déjà associé à la borne {autre.libelle}", "port")
    if d.pilotage == "radio" and (not d.controleur_id or not d.ap_ref):
        raise Invalide("le pilotage radio demande un contrôleur et la référence de la borne", "ap_ref")
    if d.controleur_id:
        c = await _get(ctx, Equipement, d.controleur_id)
        if c.type != "controleur":
            raise Invalide("l'équipement choisi n'est pas un contrôleur", "controleur_id")


async def quitter_port(ctx: Ctx, b: Borne) -> None:
    """La borne va cesser d'être pilotée à cet endroit (suppression, autre port) : la boucle éteint l'ancien port
    une dernière fois. Sans effet si le worker ne l'a jamais pilotée."""
    for a in (await ctx.db.scalars(select(Alerte).where(Alerte.borne_id == b.id, Alerte.ouverte.is_(True)))).all():
        a.ouverte, a.resolue_at = False, ctx.now
    if b.etat_reel is None and b.etat_voulu is None:
        return
    if b.pilotage == "poe" and b.switch_id and b.port:
        params = {"equipement_id": str(b.switch_id), "port": b.port, "borne": b.libelle}
    elif b.pilotage == "radio" and b.controleur_id and b.ap_ref:
        params = {"equipement_id": str(b.controleur_id), "ap_ref": b.ap_ref, "borne": b.libelle}
    else:
        return
    ctx.db.add(Tache(tenant_id=ctx.tenant.id, type=TACHE_RETIREE, params=params,
                     auteur_id=ctx.user.id if ctx.user else None))
    await notify(ctx.db, CANAL_RECONCILE, str(ctx.tenant.id))


async def verifier_ports_eteints(ctx: Ctx, e: Equipement) -> None:
    """Un équipement joignable attend l'extinction des bornes qu'on vient d'en retirer avant d'être supprimé."""
    attente = (await ctx.db.scalars(select(Tache).where(
        Tache.type == TACHE_RETIREE, Tache.statut == "attente",
        Tache.params["equipement_id"].astext == str(e.id)))).all()
    if attente and e.etat != "injoignable":
        raise Conflit("des bornes retirées de cet équipement sont en cours d'extinction : réessayez dans une minute")
    for t in attente:
        t.statut, t.erreur, t.finished_at = "erreur", "équipement supprimé", ctx.now


async def creer_borne(ctx: Ctx, d: sc.BorneIn) -> Borne:
    ctx.exiger("admin", "admin")
    await _valider_borne(ctx, d)
    b = Borne(tenant_id=ctx.tenant.id, **d.model_dump(exclude={"salle_ids"}))
    ctx.db.add(b)
    await ctx.db.flush()
    for sid in d.salle_ids:
        await _get(ctx, Salle, sid)
        ctx.db.add(SalleBorne(tenant_id=ctx.tenant.id, salle_id=sid, borne_id=b.id))
    ctx.journal("config", "borne_creee", borne_id=b.id,
                details={"libelle": b.libelle, "port": b.port, "salles": [str(x) for x in d.salle_ids]})
    await notify(ctx.db, CANAL_RECONCILE, str(ctx.tenant.id))
    await _commit(ctx)
    return b


async def modifier_borne(ctx: Ctx, id_: uuid.UUID, d: sc.BorneIn) -> Borne:
    ctx.exiger("admin", "admin")
    b = await _get(ctx, Borne, id_, options=[selectinload(Borne.salles)])
    if (d.switch_id, d.port) != (b.switch_id, b.port):
        await _valider_borne(ctx, d)
    place = ("pilotage", "switch_id", "port") if b.pilotage == "poe" else ("pilotage", "controleur_id", "ap_ref")
    if any(getattr(b, k) != getattr(d, k) for k in place):
        await quitter_port(ctx, b)
        b.etat_reel = b.etat_voulu = None       # rien n'est encore connu du nouvel emplacement
        b.etat = "inconnu"
    for k, v in d.model_dump(exclude={"salle_ids"}).items():
        setattr(b, k, v)
    ctx.journal("config", "borne_modifiee", borne_id=b.id, details={"libelle": b.libelle, "port": b.port})
    await notify(ctx.db, CANAL_RECONCILE, str(ctx.tenant.id))
    await _commit(ctx)
    return b


async def supprimer_borne(ctx: Ctx, id_: uuid.UUID) -> None:
    ctx.exiger("admin", "admin")
    b = await _get(ctx, Borne, id_)
    await quitter_port(ctx, b)
    ctx.journal("config", "borne_supprimee", borne_id=b.id, details={"libelle": b.libelle, "port": b.port})
    await ctx.db.delete(b)
    await ctx.db.commit()


async def associer(ctx: Ctx, salle_id: uuid.UUID, borne_id: uuid.UUID) -> None:
    ctx.exiger("admin", "admin")
    s = await _get(ctx, Salle, salle_id)
    b = await _get(ctx, Borne, borne_id)
    if await ctx.db.get(SalleBorne, (salle_id, borne_id)) is None:
        ctx.db.add(SalleBorne(tenant_id=ctx.tenant.id, salle_id=salle_id, borne_id=borne_id))
        ctx.journal("config", "association", salle_id=s.id, borne_id=b.id,
                    details={"salle": s.nom, "borne": b.libelle})
        await notify(ctx.db, CANAL_RECONCILE, str(ctx.tenant.id))
        await ctx.db.commit()


async def dissocier(ctx: Ctx, salle_id: uuid.UUID, borne_id: uuid.UUID) -> None:
    ctx.exiger("admin", "admin")
    sb = await ctx.db.get(SalleBorne, (salle_id, borne_id))
    if sb is not None:
        await ctx.db.delete(sb)
        s, b = await ctx.db.get(Salle, salle_id), await ctx.db.get(Borne, borne_id)
        ctx.journal("config", "dissociation", salle_id=salle_id, borne_id=borne_id,
                    details={"salle": s.nom if s else "", "borne": b.libelle if b else ""})
        await notify(ctx.db, CANAL_RECONCILE, str(ctx.tenant.id))
        await ctx.db.commit()


async def tester_borne(ctx: Ctx, borne_id: uuid.UUID, secondes: int = 30) -> Borne:
    """Coupe la borne 30 s pour vérifier sur place que c'est la bonne."""
    ctx.exiger("admin", "admin")
    b = await _get(ctx, Borne, borne_id)
    b.test_jusqu_a = ctx.now + dt.timedelta(seconds=secondes)
    ctx.journal("config", "test_borne", borne_id=b.id, origine="test",
                details={"libelle": b.libelle, "secondes": secondes})
    await notify(ctx.db, CANAL_RECONCILE, str(ctx.tenant.id))
    await ctx.db.commit()
    return b


# ---------------------------------------------------------------------------
# Profils constructeurs
# ---------------------------------------------------------------------------
async def profils(ctx: Ctx) -> list[ProfilConstructeur]:
    return list((await ctx.db.scalars(select(ProfilConstructeur).order_by(
        ProfilConstructeur.tenant_id.is_not(None), ProfilConstructeur.nom))).all())


def valider_profil(data: dict | str) -> profilm.ProfilModel:
    try:
        return profilm.from_yaml(data) if isinstance(data, str) else profilm.ProfilModel.model_validate(data)
    except ValidationError as e:
        raise Invalide("; ".join(profilm.erreurs(e))) from e
    except ValueError as e:
        raise Invalide(str(e)) from e


async def enregistrer_profil(ctx: Ctx, data: dict | str, id_: uuid.UUID | None = None,
                             plateforme: bool = False) -> ProfilConstructeur:
    if plateforme:
        if ctx.role != "plateforme":
            raise Refus("seul un admin plateforme crée un profil partagé")
    else:
        ctx.exiger("admin", "admin")
    p = valider_profil(data)
    if id_:
        obj = await _get(ctx, ProfilConstructeur, id_)
        if obj.tenant_id is None and ctx.role != "plateforme":
            raise Refus("ce profil est partagé par la plateforme : dupliquez-le pour l'adapter")
        obj.nom, obj.data = p.nom, p.model_dump(exclude_none=True)
    else:
        obj = ProfilConstructeur(tenant_id=None if plateforme else ctx.tenant.id, nom=p.nom,
                                 data=p.model_dump(exclude_none=True))
        ctx.db.add(obj)
    await ctx.db.flush()
    ctx.journal("config", "profil_enregistre", details={"profil": obj.nom, "id": str(obj.id)})
    await ctx.db.commit()
    return obj


async def supprimer_profil(ctx: Ctx, id_: uuid.UUID) -> None:
    obj = await _get(ctx, ProfilConstructeur, id_)
    if obj.tenant_id is None and ctx.role != "plateforme":
        raise Refus("ce profil est partagé par la plateforme")
    ctx.exiger("admin", "admin")
    if await ctx.db.scalar(select(func.count()).select_from(Equipement).where(Equipement.profil_id == id_)):
        raise Conflit("des switchs utilisent ce profil")
    ctx.journal("config", "profil_supprime", details={"profil": obj.nom})
    await ctx.db.delete(obj)
    await ctx.db.commit()


# ---------------------------------------------------------------------------
# Utilisateurs, groupes, droits
# ---------------------------------------------------------------------------
async def provider_local(ctx: Ctx) -> AuthProvider:
    p = await ctx.db.scalar(select(AuthProvider).where(AuthProvider.type == "local"))
    if p is None:
        p = AuthProvider(tenant_id=ctx.tenant.id, type="local", nom="Comptes locaux", slug="local", ordre=0)
        ctx.db.add(p)
        await ctx.db.flush()
    return p


async def utilisateurs(ctx: Ctx, etablissement_id: uuid.UUID | None = None) -> list[Utilisateur]:
    ctx.exiger("directeur")
    q = select(Utilisateur).options(selectinload(Utilisateur.provider), selectinload(Utilisateur.etablissement)
                                    ).order_by(Utilisateur.role.desc(), Utilisateur.login)
    if not ctx.au_moins("admin"):
        q = q.where(Utilisateur.etablissement_id == ctx.user.etablissement_id)
    elif etablissement_id:
        q = q.where(Utilisateur.etablissement_id == etablissement_id)
    return list((await ctx.db.scalars(q)).all())


async def creer_utilisateur(ctx: Ctx, d: sc.UtilisateurIn) -> tuple[Utilisateur, str | None]:
    """Crée un compte local. Renvoie (utilisateur, mot de passe généré ou None)."""
    ctx.exiger("directeur", "admin")
    if not ctx.au_moins("admin"):
        if d.role != "enseignant" or d.etablissement_id != ctx.user.etablissement_id:
            raise Refus("un directeur crée des comptes enseignants de son établissement")
    genere = None
    if d.client_oidc:
        # Compte de service d'un outil qui s'authentifie auprès de l'IdP (client credentials) : aucun mot de passe.
        if d.role != "service" or not ctx.au_moins("admin"):
            raise Invalide("seul un admin rattache un client OIDC, à un compte de service", "client_oidc")
        p = await _get(ctx, AuthProvider, d.fournisseur_id) if d.fournisseur_id else None
        if p is None or p.type != "oidc" or not p.config.get("api_client_credentials"):
            raise Invalide("choisissez un fournisseur OIDC qui accepte les client credentials", "fournisseur_id")
        u = Utilisateur(tenant_id=ctx.tenant.id, provider_id=p.id, external_id=f"client:{d.client_oidc}",
                        login=d.login.lower(), nom=d.nom or d.client_oidc, email=d.email, role="service",
                        role_force=True, etablissement_id=d.etablissement_id, actif=d.actif)
    else:
        pw = d.mot_de_passe
        if not pw:
            pw = genere = mot_de_passe_aleatoire()
        elif (err := politique_mot_de_passe(pw)):
            raise Invalide(f"mot de passe : {err}", "mot_de_passe")
        p = await provider_local(ctx)
        u = Utilisateur(tenant_id=ctx.tenant.id, provider_id=p.id, external_id=d.login.lower(), login=d.login.lower(),
                        nom=d.nom, email=d.email, role=d.role, role_force=True, etablissement_id=d.etablissement_id,
                        password_hash=hash_password(pw), actif=d.actif)
    ctx.db.add(u)
    try:
        await ctx.db.flush()
    except IntegrityError as e:
        await ctx.db.rollback()
        raise Conflit("cet identifiant existe déjà", "login") from e
    ctx.journal("config", "utilisateur_cree", details={"login": u.login, "nom": u.nom, "role": u.role})
    await ctx.db.commit()
    return u, genere


async def _utilisateur_gere(ctx: Ctx, id_: uuid.UUID) -> Utilisateur:
    u = await _get(ctx, Utilisateur, id_, options=[selectinload(Utilisateur.provider)])
    if not ctx.au_moins("admin"):
        if u.etablissement_id != ctx.user.etablissement_id or u.role != "enseignant":
            raise Refus("cet utilisateur n'est pas un enseignant de votre établissement")
    return u


async def modifier_utilisateur(ctx: Ctx, id_: uuid.UUID, d: sc.UtilisateurMaj) -> tuple[Utilisateur, str | None]:
    ctx.exiger("directeur", "admin")
    u = await _utilisateur_gere(ctx, id_)
    genere = None
    data = d.model_dump(exclude_unset=True)
    if u.secours and (data.get("actif") is False or data.get("role") not in (None, "admin")):
        raise Refus("le compte admin de secours reste toujours actif et admin")
    if not ctx.au_moins("admin") and data.get("role") not in (None, "enseignant"):
        raise Refus("un directeur ne change pas les rôles")
    if not ctx.au_moins("admin") and "etablissement_id" in data and data["etablissement_id"] != ctx.user.etablissement_id:
        raise Refus("un directeur ne rattache un enseignant qu'à son établissement")
    pw = data.pop("mot_de_passe", None)
    for k, v in data.items():
        setattr(u, k, v)
    if "role" in data:
        u.role_force = True
    if pw is not None:
        if u.provider.type != "local":
            raise Invalide("ce compte est géré par un annuaire externe")
        if pw == "":
            pw = genere = mot_de_passe_aleatoire()
        elif (err := politique_mot_de_passe(pw)):
            raise Invalide(f"mot de passe : {err}", "mot_de_passe")
        u.password_hash = hash_password(pw)
    ctx.journal("config", "utilisateur_modifie", details={"login": u.login, "nom": u.nom, "champs": sorted(data) + (["mot_de_passe"] if pw else [])})
    if pw or data.get("actif") is False:
        await fermer_sessions(ctx.db, u.id)        # mot de passe réinitialisé ou compte désactivé : sessions closes
    await ctx.db.commit()
    return u, genere


async def reinitialiser_totp(ctx: Ctx, id_: uuid.UUID) -> None:
    ctx.exiger("directeur", "admin")
    u = await _utilisateur_gere(ctx, id_)
    u.totp_secret_enc, u.totp_actif = None, False
    ctx.journal("auth", "totp_reinitialise", details={"login": u.login, "nom": u.nom})
    await fermer_sessions(ctx.db, u.id)     # appareil perdu : une session ouverte ailleurs ne doit pas survivre
    await ctx.db.commit()


async def supprimer_utilisateur(ctx: Ctx, id_: uuid.UUID) -> None:
    ctx.exiger("admin", "admin")
    u = await _get(ctx, Utilisateur, id_)
    if u.secours:
        raise Refus("le compte admin de secours ne peut pas être supprimé")
    if ctx.user and u.id == ctx.user.id:
        raise Refus("vous ne pouvez pas supprimer votre propre compte")
    ctx.journal("config", "utilisateur_supprime", details={"login": u.login, "nom": u.nom})
    await ctx.db.delete(u)
    await ctx.db.commit()


async def groupes_utilisateurs(ctx: Ctx) -> list[GroupeUtilisateurs]:
    q = select(GroupeUtilisateurs).options(selectinload(GroupeUtilisateurs.membres)).order_by(GroupeUtilisateurs.nom)
    if not ctx.au_moins("admin"):
        q = q.where(GroupeUtilisateurs.etablissement_id == ctx.user.etablissement_id)
    return list((await ctx.db.scalars(q)).all())


async def groupes_salles(ctx: Ctx) -> list[GroupeSalles]:
    q = select(GroupeSalles).options(selectinload(GroupeSalles.salles)).order_by(GroupeSalles.nom)
    if not ctx.au_moins("admin"):
        q = q.where(GroupeSalles.etablissement_id == ctx.user.etablissement_id)
    return list((await ctx.db.scalars(q)).all())


async def _salles_du_groupe(ctx: Ctx, kind: str, d: sc.GroupeIn, etablissement_id: uuid.UUID) -> None:
    """Sans ce contrôle, un directeur donnerait des droits sur les salles d'une autre école par un groupe."""
    if kind == "salles" and d.membres and await ctx.db.scalar(select(func.count()).select_from(Salle).where(
            Salle.id.in_(d.membres), Salle.etablissement_id != etablissement_id)):
        raise Refus("un groupe de salles ne contient que des salles de son établissement")


async def enregistrer_groupe(ctx: Ctx, kind: str, d: sc.GroupeIn, id_: uuid.UUID | None = None):
    ctx.exiger("directeur", "admin")
    exiger_etablissement(ctx, d.etablissement_id)
    model, member_model = (GroupeUtilisateurs, Utilisateur) if kind == "utilisateurs" else (GroupeSalles, Salle)
    attr = "membres" if kind == "utilisateurs" else "salles"
    if id_:
        g = await _get(ctx, model, id_, options=[selectinload(getattr(model, attr))])
        exiger_etablissement(ctx, g.etablissement_id)
        await _salles_du_groupe(ctx, kind, d, g.etablissement_id)
        g.nom = d.nom
    else:
        await _salles_du_groupe(ctx, kind, d, d.etablissement_id)
        g = model(tenant_id=ctx.tenant.id, etablissement_id=d.etablissement_id, nom=d.nom)
        ctx.db.add(g)
        await ctx.db.flush()
        await ctx.db.refresh(g, [attr])
    membres = list((await ctx.db.scalars(select(member_model).where(member_model.id.in_(d.membres)))).all()) if d.membres else []
    setattr(g, attr, membres)
    ctx.journal("config", f"groupe_{kind}_enregistre", details={"nom": g.nom, "membres": len(membres)})
    await ctx.db.commit()
    return g


async def supprimer_groupe(ctx: Ctx, kind: str, id_: uuid.UUID) -> None:
    ctx.exiger("directeur", "admin")
    model = GroupeUtilisateurs if kind == "utilisateurs" else GroupeSalles
    g = await _get(ctx, model, id_)
    exiger_etablissement(ctx, g.etablissement_id)
    ctx.journal("config", f"groupe_{kind}_supprime", details={"nom": g.nom})
    await ctx.db.delete(g)
    await ctx.db.commit()


async def droits(ctx: Ctx) -> list[Droit]:
    ctx.exiger("directeur")
    ds = list((await ctx.db.scalars(select(Droit))).all())
    if ctx.au_moins("admin"):
        return ds
    salles_ok = {s.id for s in await salles(ctx)}
    gs_ok = {g.id for g in await groupes_salles(ctx)}
    return [d for d in ds if d.salle_id in salles_ok or d.groupe_salles_id in gs_ok]


async def _droit_en_clair(ctx: Ctx, dr: Droit) -> dict[str, str]:
    """Bénéficiaire et salles d'un droit, en noms, pour le journal."""
    if dr.utilisateur_id:
        u = await ctx.db.get(Utilisateur, dr.utilisateur_id)
        qui = (u.nom or u.login) if u else ""
    else:
        g = await ctx.db.get(GroupeUtilisateurs, dr.groupe_utilisateurs_id)
        qui = f"le groupe {g.nom}" if g else ""
    if dr.salle_id:
        s = await ctx.db.get(Salle, dr.salle_id)
        sur = s.nom if s else ""
    else:
        gs = await ctx.db.get(GroupeSalles, dr.groupe_salles_id)
        sur = f"le groupe de salles {gs.nom}" if gs else ""
    return {"qui": qui, "sur": sur}


def _periode(ctx: Ctx, debut: dt.date | None, fin: dt.date | None) -> None:
    aujourd_hui = local(ctx.now).date()
    if fin is not None and fin < aujourd_hui:
        raise Invalide("la date de fin est déjà passée")
    if debut is not None and fin is not None and fin < debut:
        raise Invalide("la date de fin est avant la date de début")


def _periode_en_clair(debut: dt.date | None, fin: dt.date | None) -> dict[str, str]:
    out = {}
    if debut:
        out["debut"] = debut.isoformat()
    if fin:
        out["fin"] = fin.isoformat()
    return out


async def creer_droit(ctx: Ctx, d: sc.DroitIn, commit: bool = True) -> Droit:
    ctx.exiger("directeur", "admin")
    _periode(ctx, d.debut, d.fin)
    if bool(d.utilisateur_id) == bool(d.groupe_utilisateurs_id):
        raise Invalide("indiquez un utilisateur ou un groupe d'utilisateurs")
    if bool(d.salle_id) == bool(d.groupe_salles_id):
        raise Invalide("indiquez une salle ou un groupe de salles")
    if d.salle_id:
        s = await _get(ctx, Salle, d.salle_id)
        exiger_etablissement(ctx, s.etablissement_id)
    if d.groupe_salles_id:
        g = await _get(ctx, GroupeSalles, d.groupe_salles_id)
        exiger_etablissement(ctx, g.etablissement_id)
    if d.utilisateur_id:
        await _get(ctx, Utilisateur, d.utilisateur_id)
    if d.groupe_utilisateurs_id:
        await _get(ctx, GroupeUtilisateurs, d.groupe_utilisateurs_id)
    dr = Droit(tenant_id=ctx.tenant.id, **d.model_dump())
    ctx.db.add(dr)
    ctx.journal("config", "droit_cree", details={**{k: str(v) for k, v in d.model_dump().items() if v not in (None, "")},
                                                  **await _droit_en_clair(ctx, dr)})
    if commit:
        await ctx.db.commit()
    return dr


async def creer_remplacement(ctx: Ctx, d: sc.RemplacementIn) -> list[Droit]:
    """Remplaçant : les mêmes salles que l'enseignant remplacé (droits directs et par groupe), pour la période."""
    ctx.exiger("directeur", "admin")
    _periode(ctx, d.debut, d.fin)
    remplacant = await _get(ctx, Utilisateur, d.remplacant_id)
    remplace = await _get(ctx, Utilisateur, d.remplace_id)
    if remplacant.id == remplace.id:
        raise Invalide("choisissez deux personnes différentes")
    jour = max(d.debut or local(ctx.now).date(), local(ctx.now).date())
    par_salle = await droits_mod.droits_par_salle(ctx.db, remplace.id, "allumer", jour)
    par_salle_p = await droits_mod.droits_par_salle(ctx.db, remplace.id, "planifier", jour)
    salles_ = [s for s in await salles(ctx) if s.id in par_salle or s.id in par_salle_p]
    if not salles_:
        raise Invalide(f"{remplace.nom or remplace.login} n'a de droit sur aucune salle que vous gérez")
    motif = d.motif or f"remplacement de {remplace.nom or remplace.login}"
    out = []
    for s in salles_:
        out.append(await creer_droit(ctx, sc.DroitIn(
            utilisateur_id=remplacant.id, salle_id=s.id, allumer=s.id in par_salle, planifier=s.id in par_salle_p,
            debut=d.debut, fin=d.fin, motif=motif), commit=False))
    await ctx.db.commit()
    return out


async def retirer_creneaux_sans_droit(ctx: Ctx, utilisateurs: set[uuid.UUID], salles_ids: set[uuid.UUID]) -> int:
    """Après un droit retiré ou expiré : les créneaux futurs de ces personnes dans des salles où elles n'ont plus
    d'accès sont supprimés (une répétition hebdomadaire s'arrête la veille)."""
    jour = local(ctx.now).date()
    n = 0
    for uid in utilisateurs:
        u = await ctx.db.get(Utilisateur, uid)
        if u is None or u.role in ("directeur", "admin"):
            continue
        restent = set(await droits_mod.droits_par_salle(ctx.db, uid, "planifier", jour))
        cs = (await ctx.db.scalars(select(Creneau).where(Creneau.auteur_id == uid,
                                                         Creneau.salle_id.in_(salles_ids)))).all()
        for c in cs:
            if c.salle_id in restent:
                continue
            s = await ctx.db.get(Salle, c.salle_id)
            if u.etablissement_id == s.etablissement_id:
                e = await ctx.db.get(Etablissement, s.etablissement_id)
                if e.profil == "secondaire":
                    continue
            premier = local(c.debut).date()
            if premier >= jour:
                await ctx.db.delete(c)
            elif c.hebdo and (c.jusqu_au is None or c.jusqu_au >= jour):
                c.jusqu_au = jour - dt.timedelta(days=1)
            else:
                continue
            n += 1
            ctx.journal("pilotage", "creneau_retire_sans_droit", salle_id=s.id,
                        details={"salle": s.nom, "qui": u.nom or u.login, "creneau": str(c.id)})
    return n


async def _concernes(ctx: Ctx, dr: Droit) -> tuple[set[uuid.UUID], set[uuid.UUID]]:
    us = {dr.utilisateur_id} if dr.utilisateur_id else set((await ctx.db.scalars(select(
        GroupeUtilisateursMembre.utilisateur_id).where(
        GroupeUtilisateursMembre.groupe_id == dr.groupe_utilisateurs_id))).all())
    ss = {dr.salle_id} if dr.salle_id else set((await ctx.db.scalars(select(GroupeSallesMembre.salle_id).where(
        GroupeSallesMembre.groupe_id == dr.groupe_salles_id))).all())
    return us, ss


async def expirer_droits(ctx: Ctx) -> int:
    """Travaux de nuit : retire les droits temporaires arrivés à leur fin, et les créneaux qui en dépendaient."""
    jour = local(ctx.now).date()
    expires = (await ctx.db.scalars(select(Droit).where(Droit.fin < jour))).all()
    us: set[uuid.UUID] = set()
    ss: set[uuid.UUID] = set()
    for dr in expires:
        u, s = await _concernes(ctx, dr)
        us |= u
        ss |= s
        ctx.journal("config", "droit_expire", details={"droit": str(dr.id), "fin": dr.fin.isoformat(),
                                                        "motif": dr.motif, **await _droit_en_clair(ctx, dr)})
        await ctx.db.delete(dr)
    await ctx.db.flush()
    if expires:
        await retirer_creneaux_sans_droit(ctx, us, ss)
    await ctx.db.commit()
    return len(expires)


async def supprimer_droit(ctx: Ctx, id_: uuid.UUID) -> None:
    ctx.exiger("directeur", "admin")
    dr = await _get(ctx, Droit, id_)
    if dr.salle_id:
        s = await _get(ctx, Salle, dr.salle_id)
        exiger_etablissement(ctx, s.etablissement_id)
    elif dr.groupe_salles_id:
        g = await _get(ctx, GroupeSalles, dr.groupe_salles_id)
        exiger_etablissement(ctx, g.etablissement_id)
    ctx.journal("config", "droit_supprime", details={"droit": str(dr.id), "allumer": str(dr.allumer),
                                                      "planifier": str(dr.planifier), **await _droit_en_clair(ctx, dr)})
    us, ss = await _concernes(ctx, dr)
    await ctx.db.delete(dr)
    await ctx.db.flush()
    await retirer_creneaux_sans_droit(ctx, us, ss)
    await ctx.db.commit()


# ---------------------------------------------------------------------------
# Fournisseurs d'authentification
# ---------------------------------------------------------------------------
async def providers(ctx: Ctx) -> list[AuthProvider]:
    ctx.exiger("admin")
    return list((await ctx.db.scalars(select(AuthProvider).order_by(AuthProvider.ordre, AuthProvider.nom))).all())


def _valider_config(type_: str, config: dict) -> dict:
    from ..auth.ldap import LdapConfig
    from ..auth.oidc import OidcConfig
    try:
        if type_ == "ldap":
            return LdapConfig(**config).model_dump()
        if type_ == "oidc":
            return OidcConfig(**config).model_dump()
    except ValidationError as e:
        raise Invalide("configuration : " + "; ".join(profilm.erreurs(e))) from e
    return {}


async def enregistrer_provider(ctx: Ctx, d: sc.ProviderIn, id_: uuid.UUID | None = None,
                               secret: str | None = None) -> AuthProvider:
    ctx.exiger("admin", "admin")
    cfg = _valider_config(d.type, d.config)
    for m in d.role_map:
        if m.get("role") not in ("enseignant", "directeur", "admin"):
            raise Invalide("rôle inconnu dans la table de correspondance", "role_map")
    if id_:
        p = await _get(ctx, AuthProvider, id_)
        if p.type == "local" and not d.actif and await ctx.db.scalar(select(func.count()).select_from(Utilisateur).where(
                Utilisateur.provider_id == p.id, Utilisateur.secours.is_(True))):
            raise Refus("les comptes locaux portent le compte admin de secours : ils restent actifs")
        p.nom, p.slug, p.actif, p.ordre, p.config, p.role_map = d.nom, d.slug, d.actif, d.ordre, cfg, d.role_map
    else:
        p = AuthProvider(tenant_id=ctx.tenant.id, type=d.type, nom=d.nom, slug=d.slug, actif=d.actif,
                         ordre=d.ordre, config=cfg, role_map=d.role_map)
        ctx.db.add(p)
        try:
            await ctx.db.flush()
        except IntegrityError as e:
            await ctx.db.rollback()
            raise Conflit("ce code de fournisseur existe déjà", "slug") from e
    if secret:
        path = auth_path(ctx.tenant.id, p.id)
        key = "mot_de_passe" if p.type == "ldap" else "client_secret"
        await vault().write(path, {key: secret})
        p.secret_ref = path
    ctx.journal("config", "fournisseur_enregistre", details={"nom": p.nom, "type": p.type, "secret": bool(secret)})
    await _commit(ctx, "ce code de fournisseur existe déjà")
    return p


async def supprimer_provider(ctx: Ctx, id_: uuid.UUID) -> None:
    ctx.exiger("admin", "admin")
    p = await _get(ctx, AuthProvider, id_)
    if p.type == "local":
        raise Refus("les comptes locaux ne peuvent pas être supprimés (compte de secours)")
    if await ctx.db.scalar(select(func.count()).select_from(Utilisateur).where(Utilisateur.provider_id == id_)):
        raise Conflit("des utilisateurs sont rattachés à ce fournisseur : désactivez-le plutôt")
    if p.secret_ref:
        await vault().delete(p.secret_ref)
    ctx.journal("config", "fournisseur_supprime", details={"nom": p.nom})
    await ctx.db.delete(p)
    await ctx.db.commit()


async def tester_provider(ctx: Ctx, id_: uuid.UUID) -> str:
    ctx.exiger("admin", "admin")
    p = await _get(ctx, AuthProvider, id_)
    try:
        if p.type == "ldap":
            from ..auth import ldap
            pw = (await vault().read(p.secret_ref)).get("mot_de_passe", "") if p.secret_ref else ""
            return await ldap.tester(p.config, pw)
        if p.type == "oidc":
            from ..auth import oidc
            return await oidc.tester(oidc.OidcConfig(**p.config))
    except Exception as e:
        raise Invalide(f"échec du test : {e}") from e
    return "comptes locaux : rien à tester"


# ---------------------------------------------------------------------------
# Jetons d'API
# ---------------------------------------------------------------------------
async def jetons(ctx: Ctx) -> list[JetonApi]:
    q = select(JetonApi).options(selectinload(JetonApi.utilisateur).selectinload(Utilisateur.provider)).order_by(JetonApi.created_at.desc())
    if not ctx.au_moins("admin"):
        q = q.where(JetonApi.utilisateur_id == ctx.user.id)
    return list((await ctx.db.scalars(q)).all())


async def creer_jeton(ctx: Ctx, d: sc.JetonIn) -> tuple[JetonApi, str]:
    if ctx.user is None:
        raise Refus("un jeton appartient à un utilisateur")
    proprio = ctx.user
    if d.utilisateur_id and d.utilisateur_id != ctx.user.id:
        ctx.exiger("admin", "admin")
        proprio = await _get(ctx, Utilisateur, d.utilisateur_id)
        if proprio.role != "service":
            raise Invalide("un jeton pour autrui n'est possible que pour un compte de service")
    elif ctx.canal == "api":
        raise Refus("créez vos jetons depuis l'interface")
    if "admin" in d.portees and proprio.role not in ("admin", "service"):
        raise Refus("la portée admin est réservée aux admins de la collectivité")
    full, prefixe, h = nouveau_jeton()
    exp = dt.datetime.combine(d.expire_le, dt.time(23, 59), tzinfo=dt.UTC) if d.expire_le else None
    j = JetonApi(tenant_id=ctx.tenant.id, utilisateur_id=proprio.id, nom=d.nom, prefixe=prefixe, hash=h,
                 portees=list(d.portees), expire_at=exp)
    ctx.db.add(j)
    ctx.db.add(JetonIndex(prefixe=prefixe, tenant_id=ctx.tenant.id))
    ctx.journal("config", "jeton_cree", details={"nom": d.nom, "portees": d.portees, "proprietaire": proprio.login})
    await ctx.db.commit()
    return j, full


async def revoquer_jeton(ctx: Ctx, id_: uuid.UUID) -> None:
    j = await _get(ctx, JetonApi, id_)
    if not ctx.au_moins("admin") and (ctx.user is None or j.utilisateur_id != ctx.user.id):
        raise Refus("ce jeton n'est pas le vôtre")
    j.revoque_at = ctx.now
    ctx.journal("config", "jeton_revoque", details={"nom": j.nom})
    await ctx.db.commit()


# ---------------------------------------------------------------------------
# Paramètres, alertes, journal
# ---------------------------------------------------------------------------
async def parametres(ctx: Ctx, d: sc.TenantParams) -> None:
    ctx.exiger("admin", "admin")
    data = d.model_dump(exclude_unset=True, exclude_none=True)
    if data.get("academie"):
        if data["academie"] not in {a for a, _ in await calendrier.academies(ctx.db)}:
            raise Invalide("académie inconnue du calendrier officiel", "academie")
        if "feries_zone" not in data and not ctx.tenant.feries_zone:
            data["feries_zone"] = calendrier.feries_par_defaut(data["academie"])
    if data.get("feries_zone") and data["feries_zone"] not in calendrier.ZONES_FERIES:
        raise Invalide("zone de jours fériés inconnue", "feries_zone")
    t = ctx.tenant
    tm = await ctx.db.merge(t)
    if "session_appareil_j" in data and data["session_appareil_j"] < tm.session_appareil_j:
        # durée réduite ou option retirée : les appareils déjà mémorisés suivent tout de suite
        await ctx.db.execute(text(
            "UPDATE web_session SET expire_at = LEAST(expire_at, created_at + make_interval(days => :j)) "
            "WHERE tenant_id = :t AND expire_at IS NOT NULL"), {"j": data["session_appareil_j"], "t": t.id})
    for k, v in data.items():
        setattr(tm, k, v)
    ctx.journal("config", "parametres_modifies", details=data)
    await ctx.db.commit()
    for k, v in data.items():
        setattr(ctx.tenant, k, v)


async def alertes(ctx: Ctx, ouvertes: bool = True) -> list[Alerte]:
    ctx.exiger("directeur")
    q = select(Alerte).order_by(Alerte.created_at.desc()).limit(300)
    if ouvertes:
        q = q.where(Alerte.ouverte.is_(True))
    if not ctx.au_moins("admin"):
        # directeur : alertes des équipements qui servent son établissement (ou sans équipement)
        eqs = select(Borne.switch_id).where(Borne.id.in_(
            select(SalleBorne.borne_id).join(Salle, Salle.id == SalleBorne.salle_id)
            .where(Salle.etablissement_id == ctx.user.etablissement_id))).union(
            select(Borne.controleur_id).where(Borne.id.in_(
                select(SalleBorne.borne_id).join(Salle, Salle.id == SalleBorne.salle_id)
                .where(Salle.etablissement_id == ctx.user.etablissement_id))))
        q = q.where(or_(Alerte.equipement_id.is_(None), Alerte.equipement_id.in_(eqs)))
    return list((await ctx.db.scalars(q)).all())


async def clore_alerte(ctx: Ctx, id_: uuid.UUID) -> None:
    ctx.exiger("admin", "admin")
    a = await _get(ctx, Alerte, id_)
    a.ouverte, a.resolue_at = False, ctx.now
    ctx.journal("alerte", "alerte_close", details={"message": a.message})
    await ctx.db.commit()


async def journal(ctx: Ctx, categorie: str | None = None, du: dt.date | None = None, au: dt.date | None = None,
                  salle_id: uuid.UUID | None = None, limite: int = 500,
                  exclure: tuple[str, ...] = ()) -> list[Journal]:
    ctx.exiger("directeur")
    q = select(Journal).order_by(Journal.ts.desc()).limit(limite)
    if exclure:
        q = q.where(Journal.categorie.not_in(exclure))
    if categorie:
        q = q.where(Journal.categorie == categorie)
    if du:
        q = q.where(Journal.ts >= dt.datetime.combine(du, dt.time(0), tzinfo=dt.UTC) - dt.timedelta(hours=2))
    if au:
        q = q.where(Journal.ts < dt.datetime.combine(au + dt.timedelta(days=1), dt.time(0), tzinfo=dt.UTC))
    if salle_id:
        q = q.where(Journal.salle_id == salle_id)
    if not ctx.au_moins("admin"):
        mes_salles = [s.id for s in await salles(ctx)]
        bornes_ids = select(SalleBorne.borne_id).where(SalleBorne.salle_id.in_(mes_salles))
        q = q.where(or_(Journal.salle_id.in_(mes_salles), Journal.borne_id.in_(bornes_ids)))
    return list((await ctx.db.scalars(q)).all())


async def journal_csv(ctx: Ctx, entries: list[Journal]) -> str:
    """Export lisible (colonnes en clair) suivi des colonnes techniques, conservées pour l'audit."""
    import json

    from .fichiers import cellule
    from .journal_texte import lignes
    from .temps import local
    buf = io.StringIO()
    w = csv.writer(buf, delimiter=";")
    w.writerow(["date", "heure", "type", "evenement", "precision", "par", "comment", "detail_technique",
                "categorie", "action", "origine", "acteur", "salle_id", "borne_id", "equipement_id", "details"])
    for x in await lignes(ctx, entries):
        j, t = x.j, local(x.j.ts)
        w.writerow([cellule(v) for v in [t.strftime("%d/%m/%Y"), t.strftime("%H:%M:%S"), x.type, x.phrase.replace("\u00a0", " "),
                    x.precision.replace("\u00a0", " "), x.qui, x.comment, x.technique,
                    j.categorie, j.action, j.origine, j.acteur, j.salle_id or "", j.borne_id or "",
                    j.equipement_id or "", json.dumps(j.details, ensure_ascii=False)]])
    return buf.getvalue()
