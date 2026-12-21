"""Statistiques : durées d'émission depuis le journal, clients et puissance depuis les mesures.

Les jours passés sont lus dans agregat_jour (calculé chaque nuit) ; le jour
courant est calculé à la volée avec la même fonction.
"""
from __future__ import annotations

import csv
import datetime as dt
import io
import uuid
from collections import defaultdict
from dataclasses import dataclass, field

from sqlalchemy import delete, func, select
from sqlalchemy.dialects.postgresql import distinct_on
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from ..models import AgregatJour, Borne, Journal, Salle, Tenant, mesure
from . import releves
from .etat import calendrier_de, calendriers
from .temps import local, to_utc

CHAMPS = ["emission_s", "hors_plage_s", "allumages_clic", "allumages_creneau", "allumages_autres", "sessions",
          "sessions_vides", "energie_evitee_wh", "indisponible_s", "ecarts_corriges"]
TOLERANCE_S = 120           # extinction en fin de plage : délai normal de la boucle (un passage par minute)
RATTRAPAGE_J = 62           # jours sans agrégat calculés à la volée (travaux de nuit pas encore passés)


def bornes_jour(jour: dt.date) -> tuple[dt.datetime, dt.datetime]:
    return to_utc(jour, dt.time(0)), to_utc(jour + dt.timedelta(days=1), dt.time(0))


def _intervalles(events: list[tuple[dt.datetime, bool]], etat0: bool, a: dt.datetime, b: dt.datetime):
    out, on, since = [], etat0, a
    for t, st in events:
        if st == on:
            continue
        if on:
            out.append((since, t))
        on, since = st, t
    if on:
        out.append((since, b))
    return [(x, y) for x, y in out if y > x]


async def calcul_jour(s: AsyncSession, tenant: Tenant, jour: dt.date, now: dt.datetime | None = None) -> list[AgregatJour]:
    now = now or dt.datetime.now(dt.UTC)
    a, b = bornes_jour(jour)
    if a >= now:
        return []
    b = min(b, now)
    bornes = (await s.scalars(select(Borne).options(selectinload(Borne.salles)))).all()
    if not bornes:
        return []
    ids = [x.id for x in bornes]
    cals = await calendriers(s)
    # état initial : dernier changement avant le début du jour
    prev = (await s.execute(
        select(Journal.borne_id, Journal.action).ext(distinct_on(Journal.borne_id))
        .where(Journal.categorie == "etat", Journal.borne_id.in_(ids), Journal.ts < a,
               Journal.action.in_(["allumage", "extinction"]))
        .order_by(Journal.borne_id, Journal.ts.desc()))).all()
    etat0 = {r.borne_id: r.action == "allumage" for r in prev}
    evs = (await s.execute(
        select(Journal.borne_id, Journal.ts, Journal.action, Journal.origine)
        .where(Journal.categorie == "etat", Journal.borne_id.in_(ids), Journal.ts >= a, Journal.ts < b,
               Journal.action.in_(["allumage", "extinction"])).order_by(Journal.ts))).all()
    par_borne: dict[uuid.UUID, list] = defaultdict(list)
    for r in evs:
        par_borne[r.borne_id].append(r)
    # disponibilité de l'équipement
    eq_ids = list({x.switch_id or x.controleur_id for x in bornes if x.switch_id or x.controleur_id})
    eq_prev = (await s.execute(
        select(Journal.equipement_id, Journal.action).ext(distinct_on(Journal.equipement_id))
        .where(Journal.equipement_id.in_(eq_ids), Journal.ts < a,
               Journal.action.in_(["equipement_injoignable", "equipement_joignable"]))
        .order_by(Journal.equipement_id, Journal.ts.desc()))).all()
    eq_evs = (await s.execute(
        select(Journal.equipement_id, Journal.ts, Journal.action)
        .where(Journal.equipement_id.in_(eq_ids), Journal.ts >= a, Journal.ts < b,
               Journal.action.in_(["equipement_injoignable", "equipement_joignable"])).order_by(Journal.ts))).all()
    # sans relevé : équipement injoignable, ou worker arrêté
    sans_releve = await releves.interruptions(s, a, now)
    for eid in eq_ids:
        ev = [(r.ts, r.action == "equipement_injoignable") for r in eq_evs if r.equipement_id == eid]
        e0 = next((r.action == "equipement_injoignable" for r in eq_prev if r.equipement_id == eid), False)
        sans_releve.setdefault(eid, []).extend(_intervalles(ev, e0, a, b))
    mes = (await s.execute(select(mesure.c.borne_id, mesure.c.ts, mesure.c.clients, mesure.c.puissance_w)
                           .where(mesure.c.borne_id.in_(ids), mesure.c.ts >= a, mesure.c.ts < b))).all()
    mes_b: dict[uuid.UUID, list] = defaultdict(list)
    for r in mes:
        mes_b[r.borne_id].append(r)

    out = []
    for br in bornes:
        evb = par_borne.get(br.id, [])
        iv = _intervalles([(r.ts, r.action == "allumage") for r in evb], etat0.get(br.id, False), a, b)
        emission = sum((y - x).total_seconds() for x, y in iv)
        cal = calendrier_de(cals, br.salles[0].etablissement_id) if br.salles else None
        hors = sum(cal.secondes_hors_plage(x, y, TOLERANCE_S) for x, y in iv) if cal else 0
        ms = mes_b.get(br.id, [])
        cl = [m.clients for m in ms if m.clients is not None]
        pw = [m.puissance_w for m in ms if m.puissance_w]
        puissance = br.puissance_w or (sum(pw) / len(pw) if pw else None)
        vides = 0
        for x, y in iv:
            dans = [m.clients for m in ms if x <= m.ts <= y and m.clients is not None]
            if dans and max(dans) == 0:
                vides += 1
        ag = AgregatJour(
            tenant_id=tenant.id, borne_id=br.id, jour=jour, emission_s=int(emission), hors_plage_s=int(hors),
            allumages_clic=sum(1 for r in evb if r.action == "allumage" and r.origine in ("clic", "api")),
            allumages_creneau=sum(1 for r in evb if r.action == "allumage" and r.origine == "creneau"),
            allumages_autres=sum(1 for r in evb if r.action == "allumage" and r.origine not in ("clic", "api", "creneau")),
            sessions=len(iv), sessions_vides=vides,
            clients_moy=round(sum(cl) / len(cl), 1) if cl else None, clients_pic=max(cl) if cl else None,
            energie_evitee_wh=round(((b - a).total_seconds() - emission) / 3600 * puissance, 1) if puissance else 0.0,
            indisponible_s=releves.duree_union(sans_releve.get(br.switch_id or br.controleur_id, []),
                                               max(a, br.created_at), b),
            ecarts_corriges=sum(1 for r in evb if r.origine == "boucle"),
        )
        out.append(ag)
    return out


async def enregistrer_jour(s: AsyncSession, tenant: Tenant, jour: dt.date) -> int:
    ags = await calcul_jour(s, tenant, jour)
    await s.execute(delete(AgregatJour).where(AgregatJour.jour == jour))
    for ag in ags:
        s.add(ag)
    await s.commit()
    return len(ags)


@dataclass
class Indicateurs:
    du: dt.date
    au: dt.date
    emission_s: int = 0
    hors_plage_s: int = 0
    allumages: dict[str, int] = field(default_factory=lambda: {"clic": 0, "creneau": 0, "autres": 0})
    sessions: int = 0
    sessions_vides: int = 0
    clients_moy: float | None = None
    clients_pic: int | None = None
    energie_evitee_kwh: float = 0.0
    indisponible_s: int = 0
    a_relever_s: int = 0            # temps écoulé × bornes, depuis leur ajout : ce qui aurait dû être relevé
    ecarts_corriges: int = 0
    nb_bornes: int = 0
    par_jour: list[dict] = field(default_factory=list)
    par_salle: list[dict] = field(default_factory=list)

    @property
    def duree_moyenne_min(self) -> float | None:
        return round(self.emission_s / self.sessions / 60, 1) if self.sessions else None

    @property
    def disponibilite(self) -> float | None:
        """Part du temps où l'état des bornes a vraiment été relevé ; None si rien ne pouvait l'être."""
        if self.a_relever_s <= 0:
            return None
        return round(100 * max(0.0, 1 - self.indisponible_s / self.a_relever_s), 2)

    def as_dict(self) -> dict:
        return {
            "du": self.du.isoformat(), "au": self.au.isoformat(),
            "heures_emission": round(self.emission_s / 3600, 2),
            "heures_hors_plage": round(self.hors_plage_s / 3600, 2),
            "allumages": self.allumages, "sessions": self.sessions, "sessions_vides": self.sessions_vides,
            "duree_moyenne_session_min": self.duree_moyenne_min,
            "appareils_moyenne": self.clients_moy, "appareils_pic": self.clients_pic,
            "energie_evitee_kwh": self.energie_evitee_kwh, "disponibilite_pct": self.disponibilite,
            "ecarts_corriges": self.ecarts_corriges, "bornes": self.nb_bornes,
            "par_jour": self.par_jour, "par_salle": self.par_salle,
        }


async def indicateurs(s: AsyncSession, tenant: Tenant, du: dt.date, au: dt.date,
                      etablissement_id: uuid.UUID | None = None, salle_id: uuid.UUID | None = None,
                      borne_id: uuid.UUID | None = None) -> Indicateurs:
    bornes = (await s.scalars(select(Borne).options(selectinload(Borne.salles).selectinload(Salle.etablissement)))).all()

    def garde(b: Borne) -> bool:
        if borne_id and b.id != borne_id:
            return False
        if salle_id and salle_id not in {x.id for x in b.salles}:
            return False
        if etablissement_id and etablissement_id not in {x.etablissement_id for x in b.salles}:
            return False
        return True

    sel = {b.id: b for b in bornes if garde(b)}
    ind = Indicateurs(du=du, au=au, nb_bornes=len(sel))
    if not sel:
        return ind
    now = dt.datetime.now(dt.UTC)
    today = local(now).date()
    debut, fin = bornes_jour(du)[0], min(bornes_jour(au)[1], now)
    ind.a_relever_s = int(sum(max(0.0, (fin - max(debut, b.created_at)).total_seconds()) for b in sel.values()))
    rows = list((await s.scalars(select(AgregatJour).where(
        AgregatJour.borne_id.in_(sel), AgregatJour.jour >= du, AgregatJour.jour <= min(au, today - dt.timedelta(days=1))))).all())
    # jours passés que les travaux de nuit n'ont pas encore agrégés (worker arrêté)
    dernier = await s.scalar(select(func.max(AgregatJour.jour)))
    hier = min(au, today - dt.timedelta(days=1))
    j = max(du, dernier + dt.timedelta(days=1) if dernier else local(tenant.created_at).date(),
            hier - dt.timedelta(days=RATTRAPAGE_J))
    while j <= hier:
        rows += [r for r in await calcul_jour(s, tenant, j) if r.borne_id in sel]
        j += dt.timedelta(days=1)
    if du <= today <= au:
        rows += [r for r in await calcul_jour(s, tenant, today) if r.borne_id in sel]
    jours: dict[dt.date, int] = defaultdict(int)
    salles: dict[str, dict] = {}
    cl_sum = cl_n = 0.0
    for r in rows:
        ind.emission_s += r.emission_s
        ind.hors_plage_s += r.hors_plage_s
        ind.allumages["clic"] += r.allumages_clic
        ind.allumages["creneau"] += r.allumages_creneau
        ind.allumages["autres"] += r.allumages_autres
        ind.sessions += r.sessions
        ind.sessions_vides += r.sessions_vides
        ind.energie_evitee_kwh += r.energie_evitee_wh / 1000
        ind.indisponible_s += r.indisponible_s
        ind.ecarts_corriges += r.ecarts_corriges
        if r.clients_moy is not None:
            cl_sum += r.clients_moy
            cl_n += 1
            ind.clients_pic = max(ind.clients_pic or 0, r.clients_pic or 0)
        jours[r.jour] += r.emission_s
        b = sel[r.borne_id]
        for sa in b.salles:
            d = salles.setdefault(str(sa.id), {"salle_id": str(sa.id), "salle": sa.nom,
                                               "etablissement": sa.etablissement.nom, "heures_emission": 0.0,
                                               "heures_hors_plage": 0.0, "sessions": 0, "allumages": 0})
            d["heures_emission"] += r.emission_s / 3600 / len(b.salles)
            d["heures_hors_plage"] += r.hors_plage_s / 3600 / len(b.salles)
            d["sessions"] += r.sessions
            d["allumages"] += r.allumages_clic + r.allumages_creneau + r.allumages_autres
    ind.clients_moy = round(cl_sum / cl_n, 1) if cl_n else None
    ind.energie_evitee_kwh = round(ind.energie_evitee_kwh, 2)
    d = du
    while d <= au:
        ind.par_jour.append({"jour": d.isoformat(), "heures_emission": round(jours.get(d, 0) / 3600, 2)})
        d += dt.timedelta(days=1)
    for v in salles.values():
        v["heures_emission"] = round(v["heures_emission"], 2)
        v["heures_hors_plage"] = round(v["heures_hors_plage"], 2)
    ind.par_salle = sorted(salles.values(), key=lambda x: -x["heures_emission"])
    return ind


def par_semaine(par_jour: list[dict]) -> list[dict]:
    sem: dict[str, float] = defaultdict(float)
    for j in par_jour:
        d = dt.date.fromisoformat(j["jour"])
        y, w, _ = d.isocalendar()
        sem[f"{y}-S{w:02d}"] += j["heures_emission"]
    return [{"semaine": k, "heures_emission": round(v, 2)} for k, v in sorted(sem.items())]


def csv_indicateurs(ind: Indicateurs) -> str:
    buf = io.StringIO()
    w = csv.writer(buf, delimiter=";")
    d = ind.as_dict()
    w.writerow(["indicateur", "valeur"])
    for k in ["du", "au", "heures_emission", "heures_hors_plage", "sessions", "sessions_vides",
              "duree_moyenne_session_min", "appareils_moyenne", "appareils_pic", "energie_evitee_kwh",
              "disponibilite_pct", "ecarts_corriges", "bornes"]:
        w.writerow([k, d[k]])
    for k, v in d["allumages"].items():
        w.writerow([f"allumages_{k}", v])
    w.writerow([])
    w.writerow(["jour", "heures_emission"])
    for j in d["par_jour"]:
        w.writerow([j["jour"], j["heures_emission"]])
    w.writerow([])
    w.writerow(["etablissement", "salle", "heures_emission", "sessions", "allumages"])
    for x in d["par_salle"]:
        w.writerow([x["etablissement"], x["salle"], x["heures_emission"], x["sessions"], x["allumages"]])
    return buf.getvalue()
