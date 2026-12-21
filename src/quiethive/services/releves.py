"""Le pilotage tourne-t-il ? Dernier passage du worker sur chaque équipement, et périodes sans relevé.

Le worker renouvelle à chaque passage un bail sur chaque équipement : son échéance dit quand il est passé pour la
dernière fois. Le web peut donc signaler un worker arrêté, et le rapport de conformité ne prétend pas avoir
contrôlé le Wi-Fi pendant une panne.
"""
from __future__ import annotations

import datetime as dt
import uuid

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from ..config import settings
from ..models import Bail, Equipement, Journal

SEUIL_ARRET = dt.timedelta(minutes=5)       # un passage par minute : au-delà, le pilotage est interrompu
Intervalle = tuple[dt.datetime, dt.datetime]


async def derniers_passages(s: AsyncSession) -> dict[uuid.UUID, dt.datetime]:
    """Dernier passage du worker sur chaque équipement (jamais vu : sa date de création)."""
    out = {}
    for eid, cree, vu, expire, worker in (await s.execute(
            select(Equipement.id, Equipement.created_at, Equipement.derniere_vue, Bail.expire, Bail.worker_id)
            .outerjoin(Bail, Bail.equipement_id == Equipement.id))).all():
        if expire is None or expire.year < 2000:
            # pas de bail, ou rendu sans date par la version 1.1.0 : la dernière lecture réussie fait foi
            out[eid] = vu or cree
        else:       # bail rendu à l'arrêt du worker : son échéance est l'heure de l'arrêt
            out[eid] = expire if worker is None else expire - dt.timedelta(seconds=settings().qh_lease_seconds)
    return out


async def arret_du_pilotage(s: AsyncSession, now: dt.datetime | None = None) -> dt.datetime | None:
    """Depuis quand plus aucun équipement n'est visité ; None si le pilotage tourne (ou s'il n'y a rien à piloter)."""
    now = now or dt.datetime.now(dt.UTC)
    dernier = max((await derniers_passages(s)).values(), default=None)
    return dernier if dernier is not None and now - dernier > SEUIL_ARRET else None


def noter_reprise(s: AsyncSession, tenant_id: uuid.UUID, avant: dict[uuid.UUID, dt.datetime],
                  repris: set[uuid.UUID], now: dt.datetime) -> None:
    """Le worker reprend des équipements qu'il ne visitait plus : la période sans relevé va au journal."""
    trous = {str(e): t.isoformat() for e, t in avant.items() if e in repris and now - t > SEUIL_ARRET}
    if trous:
        s.add(Journal(tenant_id=tenant_id, ts=now, categorie="etat", action="pilotage_interrompu", origine="boucle",
                      acteur="worker", details={"debut": min(trous.values()), "fin": now.isoformat(),
                                                "equipements": trous}))


async def interruptions(s: AsyncSession, a: dt.datetime, now: dt.datetime) -> dict[uuid.UUID, list[Intervalle]]:
    """Périodes sans passage du worker, terminées après `a` ou en cours, par équipement."""
    out: dict[uuid.UUID, list[Intervalle]] = {}
    for ts, details in (await s.execute(select(Journal.ts, Journal.details).where(
            Journal.action == "pilotage_interrompu", Journal.ts >= a))).all():
        for eid, debut in (details.get("equipements") or {}).items():
            out.setdefault(uuid.UUID(eid), []).append((dt.datetime.fromisoformat(debut), ts))
    for eid, dernier in (await derniers_passages(s)).items():
        if now - dernier > SEUIL_ARRET:
            out.setdefault(eid, []).append((dernier, now))
    return out


def duree_union(intervalles: list[Intervalle], a: dt.datetime, b: dt.datetime) -> int:
    """Durée couverte par des intervalles qui peuvent se recouvrir, limitée à [a, b]."""
    total, fin = 0.0, a
    for x, y in sorted(intervalles):
        x, y = max(x, fin), min(y, b)
        if y > x:
            total += (y - x).total_seconds()
            fin = y
    return int(total)
