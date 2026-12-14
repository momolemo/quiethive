"""Calendrier scolaire officiel : vacances par académie (data.education.gouv.fr) et jours fériés (calendrier.api.gouv.fr).

Le worker télécharge les deux sources une fois par jour dans `periode_officielle`, commune à la plateforme. Chaque
collectivité choisit son académie et sa zone de jours fériés ; ces périodes s'ajoutent alors à ses fermetures,
sauf pour les établissements qui ne suivent pas le calendrier (accueil de loisirs ouvert pendant les vacances).

Règle de prudence : une fermeture empêche le Wi-Fi de s'allumer. Dans le doute (fin de période inconnue,
sous-populations aux dates différentes), on ne ferme pas : l'admin garde ses fermetures manuelles.
"""
from __future__ import annotations

import datetime as dt
import logging
from collections import defaultdict
from dataclasses import dataclass
from zoneinfo import ZoneInfo

import httpx
from sqlalchemy import delete, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from .. import db as dbm
from ..models import PeriodeOfficielle, SourceExterne, Tenant

log = logging.getLogger("quiethive.calendrier")

URL_VACANCES = ("https://data.education.gouv.fr/api/explore/v2.1/catalog/datasets/"
                "fr-en-calendrier-scolaire/exports/json")
URL_FERIES = "https://calendrier.api.gouv.fr/jours-feries/{zone}.json"
PARIS = ZoneInfo("Europe/Paris")        # les dates du jeu de données sont des minuits de Paris, DOM compris

ZONES_FERIES = {
    "metropole": "Métropole",
    "alsace-moselle": "Alsace-Moselle",
    "guadeloupe": "Guadeloupe",
    "guyane": "Guyane",
    "la-reunion": "La Réunion",
    "martinique": "Martinique",
    "mayotte": "Mayotte",
    "nouvelle-caledonie": "Nouvelle-Calédonie",
    "polynesie-francaise": "Polynésie française",
    "saint-barthelemy": "Saint-Barthélemy",
    "saint-martin": "Saint-Martin",
    "saint-pierre-et-miquelon": "Saint-Pierre-et-Miquelon",
    "wallis-et-futuna": "Wallis-et-Futuna",
}
FERIES_PAR_ACADEMIE = {
    "Strasbourg": "alsace-moselle", "Guadeloupe": "guadeloupe", "Guyane": "guyane", "Martinique": "martinique",
    "Mayotte": "mayotte", "Réunion": "la-reunion", "Nouvelle Calédonie": "nouvelle-caledonie",
    "Polynésie": "polynesie-francaise", "Saint Pierre et Miquelon": "saint-pierre-et-miquelon",
    "Wallis et Futuna": "wallis-et-futuna",
}


def feries_par_defaut(academie: str) -> str:
    return FERIES_PAR_ACADEMIE.get(academie, "metropole") if academie else ""


@dataclass(frozen=True)
class Periode:
    """Même forme qu'une Fermeture pour le calendrier (libelle, debut, fin inclus)."""
    libelle: str
    debut: dt.date
    fin: dt.date
    source: str = "vacances"
    etablissement_id: None = None
    officielle: bool = True


# ---------------------------------------------------------------------------
# Lecture des sources
# ---------------------------------------------------------------------------
def _jour(iso: str) -> dt.date:
    return dt.datetime.fromisoformat(iso).astimezone(PARIS).date()


PROPRES = ("Noël", "Toussaint", "Pâques", "Ascension", "Pentecôte", "Carnaval")


def _libelle(description: str) -> str:
    """« Vacances d'Hiver » → « Vacances d'hiver » ; les fêtes gardent leur majuscule."""
    mots = description.split()
    return " ".join(mots[:1] + [m if any(p in m for p in PROPRES) else m.lower() for m in mots[1:]])


def _plages(jours: set[dt.date]) -> list[tuple[dt.date, dt.date]]:
    out: list[list[dt.date]] = []
    for j in sorted(jours):
        if out and j == out[-1][1] + dt.timedelta(days=1):
            out[-1][1] = j
        else:
            out.append([j, j])
    return [(a, b) for a, b in out]


def periodes_vacances(enregistrements: list[dict]) -> list[tuple[str, str, str, dt.date, dt.date]]:
    """(académie, zone, libellé, début, fin incluse) à partir des enregistrements du ministère.

    - la fin est le jour de la reprise (exclue) ; début = fin : un seul jour ;
    - « Début des … » (date de fin pas encore publiée) : ignoré ;
    - plusieurs populations (élèves / enseignants, 1er / 2nd degré) : on ne garde que les jours communs à
      toutes, pour ne jamais fermer un jour où une partie des écoles travaille ;
    - une partie du territoire seulement (Saint-Martin…) : ignoré, à saisir en fermeture manuelle.
    """
    groupes: dict[tuple[str, str, str], dict[str, set[dt.date]]] = defaultdict(lambda: defaultdict(set))
    zones: dict[str, str] = {}
    for r in enregistrements:
        desc, lieu = " ".join((r.get("description") or "").split()), (r.get("location") or "").strip()
        if not desc or not lieu or desc.lower().startswith("début") or not r.get("start_date"):
            continue
        population = (r.get("population") or "-").strip()
        if population != "-" and not any(m in population.lower() for m in ("élève", "enseignant", "degré", "collège")):
            continue            # une partie du territoire seulement (Saint-Martin, Saint-Barthélemy…)
        debut = _jour(r["start_date"])
        reprise = _jour(r.get("end_date") or r["start_date"])
        fin = debut if reprise <= debut else reprise - dt.timedelta(days=1)
        if (fin - debut).days > 120:
            continue            # enregistrement aberrant : on ne ferme pas quatre mois sur une erreur de saisie
        jours = groupes[(lieu, desc, r.get("annee_scolaire") or "")][population]
        jours.update(debut + dt.timedelta(days=k) for k in range((fin - debut).days + 1))
        zones[lieu] = (r.get("zones") or "").strip()
    out = set()
    for (lieu, desc, _annee), pops in groupes.items():
        for debut, fin in _plages(set.intersection(*pops.values())):
            out.add((lieu, zones[lieu], _libelle(desc), debut, fin))
    return sorted(out, key=lambda p: (p[0], p[3]))


def periodes_feries(donnees: dict[str, str]) -> list[tuple[str, dt.date]]:
    return sorted((f"{nom} (jour férié)", dt.date.fromisoformat(j)) for j, nom in donnees.items())


async def _telecharger(client: httpx.AsyncClient, depuis: dt.date) -> tuple[list[dict], dict[str, dict[str, str]]]:
    r = await client.get(URL_VACANCES, params={"where": f"end_date>=date'{depuis.isoformat()}'"})
    r.raise_for_status()
    vacances = r.json()
    if not isinstance(vacances, list) or not vacances:
        raise ValueError("calendrier scolaire vide ou illisible")
    feries = {}
    for zone in ZONES_FERIES:
        r = await client.get(URL_FERIES.format(zone=zone))
        r.raise_for_status()
        d = r.json()
        if not isinstance(d, dict):
            raise ValueError(f"jours fériés {zone} illisibles")
        feries[zone] = {k: str(v) for k, v in d.items()}
    return vacances, feries


async def synchroniser(client: httpx.AsyncClient | None = None, aujourd_hui: dt.date | None = None) -> dict[str, int]:
    """Télécharge les deux sources et remplace leur contenu ; en cas d'échec, l'ancien contenu reste en place."""
    aujourd_hui = aujourd_hui or dt.date.today()
    depuis = aujourd_hui - dt.timedelta(days=400)      # un an d'historique : statistiques et journal relus
    maintenant = dt.datetime.now(dt.UTC)
    try:
        if client is None:
            async with httpx.AsyncClient(timeout=30, follow_redirects=False,
                                         headers={"User-Agent": "QuietHive (calendrier scolaire)"}) as c:
                vacances, feries = await _telecharger(c, depuis)
        else:
            vacances, feries = await _telecharger(client, depuis)
        lignes_v = periodes_vacances(vacances)
        if not lignes_v:
            raise ValueError("aucune période de vacances reconnue")
    except Exception as e:
        async with dbm.session(platform=True) as s:
            for nom in ("vacances", "feries"):
                src = await s.get(SourceExterne, nom) or SourceExterne(nom=nom, nb=0)
                src.essai_at, src.erreur = maintenant, str(e)[:500]
                s.add(src)
            await s.commit()
        raise
    async with dbm.session(platform=True) as s:
        await s.execute(delete(PeriodeOfficielle))
        s.add_all(PeriodeOfficielle(source="vacances", cle=a, zone=z, libelle=lib[:200], debut=d, fin=f)
                  for a, z, lib, d, f in lignes_v)
        nb_f = 0
        for zone, donnees in feries.items():
            for lib, j in periodes_feries(donnees):
                if j >= depuis:
                    s.add(PeriodeOfficielle(source="feries", cle=zone, zone=ZONES_FERIES[zone], libelle=lib, debut=j, fin=j))
                    nb_f += 1
        for nom, nb in (("vacances", len(lignes_v)), ("feries", nb_f)):
            src = await s.get(SourceExterne, nom) or SourceExterne(nom=nom)
            src.essai_at, src.ok_at, src.nb, src.erreur = maintenant, maintenant, nb, ""
            s.add(src)
        await s.commit()
    log.info("calendrier officiel : %d périodes de vacances, %d jours fériés", len(lignes_v), nb_f)
    return {"vacances": len(lignes_v), "feries": nb_f}


# ---------------------------------------------------------------------------
# Lecture par l'application
# ---------------------------------------------------------------------------
async def periodes(db: AsyncSession, tenant: Tenant | None, depuis: dt.date | None = None) -> list[Periode]:
    """Vacances de l'académie et jours fériés de la zone de la collectivité."""
    if tenant is None or not (tenant.academie or tenant.feries_zone):
        return []
    q = select(PeriodeOfficielle).where(or_(
        (PeriodeOfficielle.source == "vacances") & (PeriodeOfficielle.cle == (tenant.academie or "—")),
        (PeriodeOfficielle.source == "feries") & (PeriodeOfficielle.cle == (tenant.feries_zone or "—"))))
    if depuis:
        q = q.where(PeriodeOfficielle.fin >= depuis)
    return [Periode(p.libelle, p.debut, p.fin, p.source)
            for p in (await db.scalars(q.order_by(PeriodeOfficielle.debut))).all()]


async def academies(db: AsyncSession) -> list[tuple[str, str]]:
    """(académie, zone) dont le calendrier est connu."""
    rows = (await db.execute(select(PeriodeOfficielle.cle, PeriodeOfficielle.zone)
                             .where(PeriodeOfficielle.source == "vacances").distinct()
                             .order_by(PeriodeOfficielle.cle))).all()
    return [(a, z) for a, z in rows]


async def etat(db: AsyncSession) -> dict[str, SourceExterne]:
    return {s.nom: s for s in (await db.scalars(select(SourceExterne))).all()}
