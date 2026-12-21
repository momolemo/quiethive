"""Droits sur les salles : un seul modèle pour le primaire et le secondaire."""
from __future__ import annotations

import datetime as dt
import uuid

from sqlalchemy import or_, select
from sqlalchemy.orm import selectinload

from ..models import (
    Droit, Etablissement, GroupeSalles, GroupeSallesMembre, GroupeUtilisateursMembre, Salle,
)
from .ctx import Ctx, Introuvable, Refus
from .temps import local


async def salles_visibles(ctx: Ctx, action: str = "allumer", etablissement_id: uuid.UUID | None = None) -> list[Salle]:
    """Salles sur lesquelles l'acteur a le droit `action` (allumer | planifier)."""
    q = select(Salle).options(selectinload(Salle.bornes), selectinload(Salle.etablissement)).order_by(Salle.nom)
    if etablissement_id:
        q = q.where(Salle.etablissement_id == etablissement_id)
    if ctx.au_moins("admin"):
        return list((await ctx.db.scalars(q)).all())
    user = ctx.user
    if user is None:
        return []
    if ctx.role == "directeur":
        return list((await ctx.db.scalars(q.where(Salle.etablissement_id == user.etablissement_id))).all())
    ids = await _salles_par_droit(ctx, action)
    conds = [Salle.id.in_(ids)] if ids else []
    if user.etablissement_id:
        etab = await ctx.db.get(Etablissement, user.etablissement_id)
        if etab and etab.profil == "secondaire":
            conds.append(Salle.etablissement_id == etab.id)
    if not conds:
        return []
    return list((await ctx.db.scalars(q.where(or_(*conds)))).all())


async def droits_par_salle(db, utilisateur_id: uuid.UUID, action: str, jour: dt.date) -> dict[uuid.UUID, list[Droit]]:
    """Droits valables ce jour-là pour un utilisateur (directs ou par ses groupes), salle par salle."""
    groupes = select(GroupeUtilisateursMembre.groupe_id).where(GroupeUtilisateursMembre.utilisateur_id == utilisateur_id)
    col = Droit.allumer if action == "allumer" else Droit.planifier
    droits = [d for d in (await db.scalars(select(Droit).where(
        col.is_(True),
        or_(Droit.utilisateur_id == utilisateur_id, Droit.groupe_utilisateurs_id.in_(groupes))))).all()
        if d.valable(jour)]
    out: dict[uuid.UUID, list[Droit]] = {}
    for d in droits:
        if d.salle_id:
            out.setdefault(d.salle_id, []).append(d)
    gs: dict[uuid.UUID, list[Droit]] = {}
    for d in droits:
        if d.groupe_salles_id:
            gs.setdefault(d.groupe_salles_id, []).append(d)
    if gs:
        # une salle passée dans un autre établissement ne suit plus les droits donnés par le groupe de l'ancien
        for gid, sid in (await db.execute(
                select(GroupeSallesMembre.groupe_id, GroupeSallesMembre.salle_id)
                .join(GroupeSalles, GroupeSalles.id == GroupeSallesMembre.groupe_id)
                .join(Salle, Salle.id == GroupeSallesMembre.salle_id)
                .where(GroupeSallesMembre.groupe_id.in_(list(gs)),
                       Salle.etablissement_id == GroupeSalles.etablissement_id))).all():
            out.setdefault(sid, []).extend(gs[gid])
    return out


async def _salles_par_droit(ctx: Ctx, action: str) -> set[uuid.UUID]:
    return set(await droits_par_salle(ctx.db, ctx.user.id, action, local(ctx.now).date()))


async def fins_des_droits(ctx: Ctx, salles: list[Salle], action: str = "allumer") -> dict[uuid.UUID, dt.date]:
    """Salles auxquelles l'acteur n'a qu'un accès temporaire : dernier jour d'accès (absentes : sans limite)."""
    if ctx.au_moins("directeur") or ctx.user is None or not salles:
        return {}
    secondaire = None
    if ctx.user.etablissement_id:
        etab = await ctx.db.get(Etablissement, ctx.user.etablissement_id)
        if etab and etab.profil == "secondaire":
            secondaire = etab.id
    dp = await droits_par_salle(ctx.db, ctx.user.id, action, local(ctx.now).date())
    out = {}
    for s in salles:
        ds = dp.get(s.id)
        if ds and s.etablissement_id != secondaire and all(d.fin for d in ds):
            out[s.id] = max(d.fin for d in ds)
    return out


async def fin_des_droits(ctx: Ctx, salle: Salle, action: str = "allumer") -> dt.date | None:
    """Dernier jour où l'acteur a accès à la salle, si son accès n'est que temporaire ; None : sans limite."""
    return (await fins_des_droits(ctx, [salle], action)).get(salle.id)


async def peut(ctx: Ctx, salle: Salle, action: str) -> bool:
    if ctx.au_moins("admin"):
        return True
    if ctx.user is None:
        return False
    if ctx.role == "directeur":
        return salle.etablissement_id == ctx.user.etablissement_id
    if ctx.user.etablissement_id == salle.etablissement_id:
        etab = await ctx.db.get(Etablissement, salle.etablissement_id)
        if etab and etab.profil == "secondaire":
            return True
    return salle.id in await _salles_par_droit(ctx, action)


async def salle_autorisee(ctx: Ctx, salle_id: uuid.UUID, action: str) -> Salle:
    # populate_existing : la salle peut déjà être dans la session sans ses bornes (chargement paresseux interdit en async)
    salle = await ctx.db.get(Salle, salle_id, options=[selectinload(Salle.bornes), selectinload(Salle.etablissement)],
                             populate_existing=True)
    if salle is None:
        raise Introuvable("salle introuvable")
    if not await peut(ctx, salle, action):
        raise Refus("vous n'avez pas de droit sur cette salle")
    return salle


def exiger_etablissement(ctx: Ctx, etablissement_id: uuid.UUID) -> None:
    """Directeur : limité à son établissement ; admin : tout le tenant."""
    if ctx.au_moins("admin"):
        return
    if ctx.role == "directeur" and ctx.user and ctx.user.etablissement_id == etablissement_id:
        return
    raise Refus("cet établissement n'est pas le vôtre")
