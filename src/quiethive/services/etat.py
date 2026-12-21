"""État voulu des bornes et état affiché des salles.

État voulu : ON si au moins une salle couverte par la borne a un créneau (avec
pré-allumage) ou une demande en cours, et si l'heure est dans une plage
autorisée de son établissement ; OFF sinon. Une plage interdite l'emporte.
"""
from __future__ import annotations

import datetime as dt
import uuid
from dataclasses import dataclass, field

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from ..models import Borne, Creneau, Demande, Etablissement, Fermeture, PlageAutorisee, Salle, Tenant
from . import calendrier
from .temps import Calendrier, local, occurrences


@dataclass
class Activite:
    cause: str                    # clic | api | creneau
    debut: dt.datetime
    fin: dt.datetime
    ref: uuid.UUID
    auteur_id: uuid.UUID | None = None


@dataclass
class EtatSalle:
    salle: Salle
    autorise: bool
    activites: list[Activite] = field(default_factory=list)       # en cours (pré-allumage compris)
    prochain: Activite | None = None                               # prochain créneau du jour
    ouverture: dt.datetime | None = None                           # hors plage : début de la prochaine plage
    fermeture: str | None = None                                   # hors plage : libellé de la fermeture en cours
    fin_plage: dt.datetime | None = None                           # dans une plage : son heure de fin

    @property
    def active(self) -> bool:
        return self.autorise and bool(self.activites)

    @property
    def fin(self) -> dt.datetime | None:
        return max((a.fin for a in self.activites), default=None)


async def calendriers(db: AsyncSession) -> dict[uuid.UUID | None, Calendrier]:
    """Calendrier de chaque établissement : ses plages, ses fermetures et celles de la collectivité, puis le
    calendrier officiel (vacances de l'académie, jours fériés) s'il le suit. Les fermetures saisies passent
    devant : c'est leur libellé qui s'affiche quand deux périodes se recouvrent."""
    plages = (await db.scalars(select(PlageAutorisee))).all()
    fermetures = (await db.scalars(select(Fermeture))).all()
    tid = db.info.get("tenant_id")
    tenant = await db.get(Tenant, tid) if tid else None
    officielles = await calendrier.periodes(db, tenant, depuis=dt.date.today() - dt.timedelta(days=400))
    suivent = dict((await db.execute(select(Etablissement.id, Etablissement.calendrier_officiel))).all())
    communes = [f for f in fermetures if f.etablissement_id is None]
    out: dict[uuid.UUID | None, Calendrier] = {}
    for e, suit in suivent.items():
        out[e] = Calendrier([p for p in plages if p.etablissement_id == e],
                            [f for f in fermetures if f.etablissement_id == e] + communes
                            + (officielles if suit else []))
    out[None] = Calendrier([], communes + officielles)
    return out


def calendrier_de(cals: dict, etablissement_id: uuid.UUID) -> Calendrier:
    return cals.get(etablissement_id) or Calendrier([], cals[None].fermetures)


async def etats_salles(db: AsyncSession, tenant: Tenant, salles: list[Salle], now: dt.datetime) -> dict[uuid.UUID, EtatSalle]:
    if not salles:
        return {}
    ids = [s.id for s in salles]
    cals = await calendriers(db)
    pre = dt.timedelta(minutes=tenant.prealumage_min)
    fin_jour = now + dt.timedelta(hours=18)
    demandes = (await db.scalars(select(Demande).where(
        Demande.salle_id.in_(ids), Demande.terminee_at.is_(None), Demande.fin > now, Demande.debut <= now))).all()
    creneaux = (await db.scalars(select(Creneau).where(Creneau.salle_id.in_(ids)))).all()
    out = {}
    for s in salles:
        cal = calendrier_de(cals, s.etablissement_id)
        fenetre = cal.fenetre(now)
        e = EtatSalle(salle=s, autorise=fenetre is not None, fin_plage=fenetre[1] if fenetre else None)
        if not e.autorise:
            e.ouverture = cal.ouverture(now)
            f = cal.ferme(local(now).date())
            e.fermeture = f.libelle if f else None
        for d in demandes:
            if d.salle_id == s.id:
                e.activites.append(Activite(d.origine, d.debut, d.fin, d.id, d.auteur_id))
        for c in creneaux:
            if c.salle_id != s.id:
                continue
            for a, b in occurrences(c, now - dt.timedelta(days=1), fin_jour):
                if a - pre <= now < b:
                    e.activites.append(Activite("creneau", a, b, c.id, c.auteur_id))
                elif a > now and (e.prochain is None or a < e.prochain.debut):
                    e.prochain = Activite("creneau", a, b, c.id, c.auteur_id)
        out[s.id] = e
    return out


@dataclass
class Voulu:
    on: bool
    cause: str                  # clic | api | creneau | test | plage | fin | aucun
    hors_horaires: bool = False # aucune de ses salles n'est dans ses horaires autorisés en ce moment


async def etat_voulu_bornes(db: AsyncSession, tenant: Tenant, now: dt.datetime) -> dict[uuid.UUID, Voulu]:
    bornes = (await db.scalars(select(Borne).options(selectinload(Borne.salles)))).all()
    salles = {s.id: s for b in bornes for s in b.salles}
    etats = await etats_salles(db, tenant, list(salles.values()), now)
    out = {}
    for b in bornes:
        if not tenant.actif:            # collectivité suspendue : on éteint, puis on ne touche plus à rien
            out[b.id] = Voulu(False, "aucun")
            continue
        if b.test_jusqu_a and b.test_jusqu_a > now:
            out[b.id] = Voulu(False, "test")
            continue
        causes, bloque = [], False
        for s in b.salles:
            e = etats[s.id]
            if e.activites and e.autorise:
                causes.extend(a.cause for a in e.activites)
            elif e.activites:
                bloque = True
        if causes:
            cause = "creneau" if "creneau" in causes else causes[0]
            out[b.id] = Voulu(True, cause)
        else:
            hors = bool(b.salles) and not any(etats[s.id].autorise for s in b.salles)
            out[b.id] = Voulu(False, "plage" if bloque else "aucun", hors_horaires=hors)
    return out
