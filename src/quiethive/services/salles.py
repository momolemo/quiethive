"""Actions enseignant : cartes des salles, allumer, éteindre, planifier."""
from __future__ import annotations

import datetime as dt
import uuid
from dataclasses import dataclass

from sqlalchemy import select

from ..db import notify
from ..models import Creneau, Demande, Salle
from . import droits
from .ctx import Conflit, Ctx, Introuvable, Invalide, Refus
from .etat import EtatSalle, calendrier_de, calendriers, etats_salles
from .temps import chevauchent, fmt_h, fmt_plage, fmt_quand, local, occurrences, to_utc

CANAL_RECONCILE = "qh_reconcile"
AVERTISSEMENT_MIN = 5       # la carte prévient quand l'extinction approche…
PROLONGATION_MIN = 15       # … et propose de prolonger d'autant


@dataclass
class Carte:
    salle: Salle
    etat: str              # eteint | demarrage | actif | planifie | injoignable | hors_plage | sans_borne
    texte: str
    clients: int | None
    fin: dt.datetime | None
    prochain: tuple[dt.datetime, dt.datetime] | None
    peut_allumer: bool
    peut_planifier: bool
    activite_ids: list[uuid.UUID]
    autorise: bool = True                   # l'heure permet-elle d'allumer ? (plages et fermetures)
    ouverture: dt.datetime | None = None    # sinon : début de la prochaine plage autorisée
    motif: str | None = None                # sinon : explication pour l'enseignant
    reste_min: int | None = None            # actif et extinction proche : minutes restantes (arrondi au-dessus)
    peut_prolonger: bool = False            # la plage autorisée laisse le temps de prolonger
    fin_plage: dt.datetime | None = None
    acces_jusqu_au: dt.date | None = None   # droit temporaire (remplaçant) : dernier jour d'accès

    def as_dict(self) -> dict:
        return {
            "id": str(self.salle.id), "nom": self.salle.nom, "etablissement": self.salle.etablissement.nom,
            "etablissement_id": str(self.salle.etablissement_id),
            "etat": self.etat, "texte": self.texte, "appareils": self.clients,
            "jusqu_a": self.fin.isoformat() if self.fin else None,
            "prochain_creneau": [self.prochain[0].isoformat(), self.prochain[1].isoformat()] if self.prochain else None,
            "autorise": self.autorise, "autorise_a_partir_de": self.ouverture.isoformat() if self.ouverture else None,
            "extinction_dans_min": self.reste_min, "prolongeable": self.peut_prolonger,
            "acces_jusqu_au": self.acces_jusqu_au.isoformat() if self.acces_jusqu_au else None,
            "bornes": [{"id": str(b.id), "libelle": b.libelle, "etat": b.etat, "clients": b.clients}
                       for b in self.salle.bornes],
        }


def _motif(e: EtatSalle, now: dt.datetime) -> str | None:
    if e.autorise:
        return None
    if e.ouverture is None:
        return "Aucune plage autorisée à venir : contactez votre administrateur."
    quand = fmt_quand(e.ouverture, now)
    if e.fermeture:
        return f"{e.fermeture} : le Wi-Fi pourra s'allumer {quand}."
    return f"Wi-Fi non autorisé à cette heure. Possible {quand}."


def _avertissement(e: EtatSalle, now: dt.datetime) -> dict:
    """Extinction dans moins de AVERTISSEMENT_MIN minutes : combien de temps reste-t-il, peut-on prolonger ?"""
    if not e.fin or e.fin - now > dt.timedelta(minutes=AVERTISSEMENT_MIN):
        return {}
    reste = max(1, -(-int((e.fin - now).total_seconds()) // 60))
    return {"reste_min": reste, "fin_plage": e.fin_plage,
            "peut_prolonger": bool(e.fin_plage and e.fin_plage - e.fin >= dt.timedelta(minutes=1))}


def _carte(e: EtatSalle, peut_allumer: bool, peut_planifier: bool, now: dt.datetime) -> Carte:
    s = e.salle
    bornes = s.bornes
    clients = None
    if any(b.clients is not None for b in bornes):
        clients = sum(b.clients or 0 for b in bornes)
    prochain = (e.prochain.debut, e.prochain.fin) if e.prochain else None
    ids = [a.ref for a in e.activites]
    base = dict(salle=s, clients=clients, fin=e.fin, prochain=prochain, peut_allumer=peut_allumer,
                peut_planifier=peut_planifier, activite_ids=ids,
                autorise=e.autorise, ouverture=e.ouverture, motif=_motif(e, now))
    if not bornes:
        return Carte(etat="sans_borne", texte="Aucune borne associée", **base)
    if any(b.etat == "injoignable" for b in bornes):
        return Carte(etat="injoignable", texte="Injoignable", **base)
    if e.active:
        base.update(_avertissement(e, now))
        if any(b.etat in ("demarrage", "eteint", "inconnu") for b in bornes):
            return Carte(etat="demarrage", texte="Démarrage…", **base)
        parts = ["Actif"]
        if clients is not None:
            parts.append(f"{clients} appareil{'s' if clients > 1 else ''}")
        if e.fin:
            parts.append(f"jusqu'à {fmt_h(e.fin)}")
        return Carte(etat="actif", texte=" · ".join(parts), **base)
    if e.activites and not e.autorise:
        return Carte(etat="hors_plage", texte="En attente des horaires autorisés", **base)
    if any(b.etat in ("actif", "demarrage") for b in bornes):
        return Carte(etat="eteint", texte="Extinction…", **base)
    if prochain:
        return Carte(etat="planifie", texte=f"Planifié {fmt_plage(*prochain)}", **base)
    return Carte(etat="eteint", texte="Éteint", **base)


async def cartes(ctx: Ctx, etablissement_id: uuid.UUID | None = None) -> list[Carte]:
    salles = await droits.salles_visibles(ctx, "allumer", etablissement_id)
    planif = {s.id for s in await droits.salles_visibles(ctx, "planifier", etablissement_id)}
    etats = await etats_salles(ctx.db, ctx.tenant, salles, ctx.now)
    fins = await droits.fins_des_droits(ctx, salles)
    out = [_carte(etats[s.id], True, s.id in planif, ctx.now) for s in salles]
    for c in out:
        c.acces_jusqu_au = fins.get(c.salle.id)
    return out


async def carte(ctx: Ctx, salle_id: uuid.UUID) -> Carte:
    s = await droits.salle_autorisee(ctx, salle_id, "allumer")
    e = (await etats_salles(ctx.db, ctx.tenant, [s], ctx.now))[s.id]
    c = _carte(e, True, await droits.peut(ctx, s, "planifier"), ctx.now)
    c.acces_jusqu_au = await droits.fin_des_droits(ctx, s)
    return c


async def _reconcilier(ctx: Ctx) -> None:
    await notify(ctx.db, CANAL_RECONCILE, str(ctx.tenant.id))


async def allumer(ctx: Ctx, salle_id: uuid.UUID, duree_min: int) -> Carte:
    ctx.exiger_portee("pilotage")
    s = await droits.salle_autorisee(ctx, salle_id, "allumer")
    if duree_min <= 0:
        raise Invalide("la durée doit être positive", "duree_min")
    if duree_min > ctx.tenant.duree_max_min:
        raise Invalide(f"durée maximale : {ctx.tenant.duree_max_min} min", "duree_min")
    if not s.bornes:
        raise Invalide("aucune borne n'est associée à cette salle")
    cal = calendrier_de(await calendriers(ctx.db), s.etablissement_id)
    now = ctx.now
    w = cal.fenetre(now)
    if w is None:
        raise Refus("le Wi-Fi n'est pas autorisé à cette heure dans cet établissement")
    fin = min(now + dt.timedelta(minutes=duree_min), w[1])
    # une nouvelle demande remplace la précédente de la même salle
    for d in (await ctx.db.scalars(select(Demande).where(
            Demande.salle_id == s.id, Demande.terminee_at.is_(None), Demande.fin > now))).all():
        d.terminee_at = now
    ctx.db.add(Demande(tenant_id=ctx.tenant.id, salle_id=s.id, debut=now, fin=fin,
                       auteur_id=ctx.user.id if ctx.user else None,
                       origine="api" if ctx.canal == "api" else "clic"))
    ctx.journal("pilotage", "allumage_demande", salle_id=s.id,
                details={"salle": s.nom, "duree_min": duree_min, "jusqu_a": fin.isoformat()})
    await _reconcilier(ctx)
    await ctx.db.commit()
    return await carte(ctx, s.id)


async def prolonger(ctx: Ctx, salle_id: uuid.UUID, minutes: int = PROLONGATION_MIN) -> Carte:
    """Repousse l'extinction d'une salle allumée (clic ou créneau), dans la limite de la plage autorisée."""
    ctx.exiger_portee("pilotage")
    s = await droits.salle_autorisee(ctx, salle_id, "allumer")
    if not 1 <= minutes <= ctx.tenant.duree_max_min:
        raise Invalide(f"prolongation de 1 à {ctx.tenant.duree_max_min} min", "minutes")
    now = ctx.now
    e = (await etats_salles(ctx.db, ctx.tenant, [s], now))[s.id]
    if not e.active or e.fin is None:
        raise Invalide("le Wi-Fi n'est pas allumé dans cette salle : utilisez « Allumer »")
    if e.fin_plage is None or e.fin_plage <= e.fin:
        raise Refus(f"les horaires autorisés se terminent à {fmt_h(e.fin_plage or e.fin)} : impossible de prolonger")
    fin = min(e.fin + dt.timedelta(minutes=minutes), e.fin_plage, now + dt.timedelta(minutes=ctx.tenant.duree_max_min))
    if fin <= e.fin:
        raise Invalide(f"durée maximale : {ctx.tenant.duree_max_min} min à partir de maintenant")
    d = (await ctx.db.scalars(select(Demande).where(
        Demande.salle_id == s.id, Demande.terminee_at.is_(None), Demande.debut <= now, Demande.fin > now)
        .order_by(Demande.fin.desc()))).first()
    if d is not None:
        d.fin = fin
    else:       # allumée par un créneau : une demande prend le relais jusqu'à la nouvelle heure
        ctx.db.add(Demande(tenant_id=ctx.tenant.id, salle_id=s.id, debut=now, fin=fin,
                           auteur_id=ctx.user.id if ctx.user else None,
                           origine="api" if ctx.canal == "api" else "clic"))
    ctx.journal("pilotage", "prolongation", salle_id=s.id,
                details={"salle": s.nom, "minutes": round((fin - e.fin).total_seconds() / 60),
                         "jusqu_a": fin.isoformat()})
    await _reconcilier(ctx)
    await ctx.db.commit()
    return await carte(ctx, s.id)


async def eteindre(ctx: Ctx, salle_id: uuid.UUID) -> Carte:
    ctx.exiger_portee("pilotage")
    s = await droits.salle_autorisee(ctx, salle_id, "allumer")
    now = ctx.now
    n = 0
    for d in (await ctx.db.scalars(select(Demande).where(
            Demande.salle_id == s.id, Demande.terminee_at.is_(None), Demande.fin > now))).all():
        d.terminee_at = now
        n += 1
    pre = dt.timedelta(minutes=ctx.tenant.prealumage_min)
    for c in (await ctx.db.scalars(select(Creneau).where(Creneau.salle_id == s.id))).all():
        for a, b in occurrences(c, now - dt.timedelta(days=1), now + pre + dt.timedelta(minutes=1)):
            if a - pre <= now < b:
                if c.hebdo:
                    c.exceptions = [*(c.exceptions or []), local(a).date()]
                elif a <= now:
                    c.fin = now
                else:
                    c.exceptions = [local(a).date()]
                n += 1
    ctx.journal("pilotage", "extinction_demande", salle_id=s.id, details={"salle": s.nom, "activites": n})
    await _reconcilier(ctx)
    await ctx.db.commit()
    return await carte(ctx, s.id)


# ---------------------------------------------------------------------------
# Créneaux
# ---------------------------------------------------------------------------
async def _valider_creneau(ctx: Ctx, s: Salle, debut: dt.datetime, fin: dt.datetime, hebdo: bool,
                           jusqu_au: dt.date | None, ignorer: uuid.UUID | None = None) -> None:
    if fin <= debut:
        raise Invalide("l'heure de fin doit suivre l'heure de début", "fin")
    if local(debut).date() != local(fin).date():
        raise Invalide("un créneau tient dans une seule journée", "fin")
    if fin <= ctx.now:
        raise Invalide("ce créneau est déjà passé", "debut")
    if hebdo and jusqu_au is None:
        raise Invalide("indiquez une date de fin pour un créneau hebdomadaire", "jusqu_au")
    if hebdo and jusqu_au and jusqu_au < local(debut).date():
        raise Invalide("la date de fin précède le premier créneau", "jusqu_au")
    if hebdo and jusqu_au and (jusqu_au - local(debut).date()).days > 366:
        raise Invalide("une récurrence ne dépasse pas un an", "jusqu_au")
    cal = calendrier_de(await calendriers(ctx.db), s.etablissement_id)
    tmp = Creneau(debut=debut, fin=fin, hebdo=hebdo, jusqu_au=jusqu_au, exceptions=[])
    horizon = to_utc(jusqu_au, dt.time(23, 59)) if hebdo and jusqu_au else fin
    occs = occurrences(tmp, debut - dt.timedelta(seconds=1), horizon + dt.timedelta(days=1))
    for a, b in occs:
        if cal.ferme(local(a).date()):
            continue          # la fermeture l'emporte : l'occurrence sera simplement ignorée
        if not cal.contient(a, b):
            raise Invalide(f"le créneau du {local(a):%d/%m} sort des plages autorisées", "debut")
    autres = (await ctx.db.scalars(select(Creneau).where(Creneau.salle_id == s.id))).all()
    for c in autres:
        if c.id == ignorer:
            continue
        if chevauchent(occs, occurrences(c, debut - dt.timedelta(days=1), horizon + dt.timedelta(days=1))):
            raise Conflit(f"chevauche un créneau existant ({fmt_plage(c.debut, c.fin)}"
                          f"{', chaque semaine' if c.hebdo else ''})", "debut")


async def _limite_du_droit(ctx: Ctx, s: Salle, debut: dt.datetime, hebdo: bool,
                           jusqu_au: dt.date | None) -> dt.date | None:
    """Droit temporaire : pas de créneau après sa fin ; une répétition hebdomadaire s'arrête au dernier jour."""
    fin_droit = await droits.fin_des_droits(ctx, s, "planifier")
    if fin_droit is None:
        return jusqu_au
    if local(debut).date() > fin_droit:
        raise Invalide(f"votre accès à {s.nom} s'arrête le {fin_droit.strftime('%d/%m/%Y')} : "
                       "planifiez avant cette date")
    if hebdo and (jusqu_au is None or jusqu_au > fin_droit):
        return fin_droit
    return jusqu_au


async def planifier(ctx: Ctx, salle_id: uuid.UUID, debut: dt.datetime, fin: dt.datetime, hebdo: bool = False,
                    jusqu_au: dt.date | None = None, commentaire: str = "") -> Creneau:
    ctx.exiger_portee("pilotage")
    s = await droits.salle_autorisee(ctx, salle_id, "planifier")
    if not s.bornes:
        raise Invalide("aucune borne n'est associée à cette salle")
    jusqu_au = await _limite_du_droit(ctx, s, debut, hebdo, jusqu_au)
    await _valider_creneau(ctx, s, debut, fin, hebdo, jusqu_au)
    c = Creneau(tenant_id=ctx.tenant.id, salle_id=s.id, debut=debut, fin=fin, hebdo=hebdo,
                jusqu_au=jusqu_au if hebdo else None, exceptions=[], commentaire=commentaire[:200],
                auteur_id=ctx.user.id if ctx.user else None)
    ctx.db.add(c)
    await ctx.db.flush()
    ctx.journal("pilotage", "creneau_cree", salle_id=s.id,
                details={"salle": s.nom, "creneau": str(c.id), "debut": debut.isoformat(), "fin": fin.isoformat(),
                         "hebdo": hebdo, "jusqu_au": jusqu_au.isoformat() if jusqu_au else None})
    await _reconcilier(ctx)
    await ctx.db.commit()
    return c


async def get_creneau(ctx: Ctx, creneau_id: uuid.UUID, modifier: bool = False) -> Creneau:
    c = await ctx.db.get(Creneau, creneau_id)
    if c is None:
        raise Introuvable("créneau introuvable")
    s = await droits.salle_autorisee(ctx, c.salle_id, "planifier" if modifier else "allumer")
    if modifier and not (ctx.au_moins("directeur") or (ctx.user and c.auteur_id == ctx.user.id)):
        if not await droits.peut(ctx, s, "planifier"):
            raise Refus("seul l'auteur, le directeur ou l'admin peut modifier ce créneau")
        if c.auteur_id and ctx.user and c.auteur_id != ctx.user.id:
            raise Refus("seul l'auteur, le directeur ou l'admin peut modifier ce créneau")
    return c


async def modifier_creneau(ctx: Ctx, creneau_id: uuid.UUID, debut: dt.datetime, fin: dt.datetime,
                           hebdo: bool, jusqu_au: dt.date | None, commentaire: str = "") -> Creneau:
    ctx.exiger_portee("pilotage")
    c = await get_creneau(ctx, creneau_id, modifier=True)
    s = await ctx.db.get(Salle, c.salle_id)
    jusqu_au = await _limite_du_droit(ctx, s, debut, hebdo, jusqu_au)
    await _valider_creneau(ctx, s, debut, fin, hebdo, jusqu_au, ignorer=c.id)
    c.debut, c.fin, c.hebdo, c.jusqu_au, c.commentaire = debut, fin, hebdo, jusqu_au if hebdo else None, commentaire[:200]
    ctx.journal("pilotage", "creneau_modifie", salle_id=c.salle_id,
                details={"salle": s.nom, "creneau": str(c.id), "debut": debut.isoformat(), "fin": fin.isoformat(),
                         "hebdo": hebdo, "jusqu_au": jusqu_au.isoformat() if hebdo and jusqu_au else None})
    await _reconcilier(ctx)
    await ctx.db.commit()
    return c


async def annuler_creneau(ctx: Ctx, creneau_id: uuid.UUID, occurrence: dt.date | None = None) -> None:
    ctx.exiger_portee("pilotage")
    c = await get_creneau(ctx, creneau_id, modifier=True)
    s = await ctx.db.get(Salle, c.salle_id)
    nom_salle = s.nom if s else ""
    if occurrence and c.hebdo:
        c.exceptions = sorted({*(c.exceptions or []), occurrence})
        ctx.journal("pilotage", "occurrence_annulee", salle_id=c.salle_id,
                    details={"salle": nom_salle, "creneau": str(c.id), "date": occurrence.isoformat()})
    else:
        ctx.journal("pilotage", "creneau_supprime", salle_id=c.salle_id,
                    details={"salle": nom_salle, "creneau": str(c.id), "debut": c.debut.isoformat(),
                             "fin": c.fin.isoformat(), "hebdo": c.hebdo})
        await ctx.db.delete(c)
    await _reconcilier(ctx)
    await ctx.db.commit()


async def creneaux(ctx: Ctx, salle_id: uuid.UUID | None = None, jours: int = 14) -> list[dict]:
    """Occurrences à venir des créneaux visibles (pour l'agenda et l'API)."""
    salles = await droits.salles_visibles(ctx, "allumer")
    ids = [s.id for s in salles if salle_id in (None, s.id)]
    if salle_id and salle_id not in ids:
        raise Refus("vous n'avez pas de droit sur cette salle")
    noms = {s.id: s.nom for s in salles}
    now = ctx.now
    out = []
    for c in (await ctx.db.scalars(select(Creneau).where(Creneau.salle_id.in_(ids)))).all():
        for a, b in occurrences(c, now, now + dt.timedelta(days=jours)):
            out.append({"id": c.id, "salle_id": c.salle_id, "salle": noms[c.salle_id], "debut": a, "fin": b,
                        "hebdo": c.hebdo, "jusqu_au": c.jusqu_au, "commentaire": c.commentaire,
                        "auteur_id": c.auteur_id,
                        "modifiable": ctx.au_moins("directeur") or (ctx.user is not None and c.auteur_id == ctx.user.id)})
    return sorted(out, key=lambda x: x["debut"])
