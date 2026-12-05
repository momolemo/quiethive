"""Droits sur les salles : un seul modèle pour le primaire et le secondaire."""
from __future__ import annotations

import uuid

from sqlalchemy import or_, select
from sqlalchemy.orm import selectinload

from ..models import (
    Droit, Etablissement, GroupeSallesMembre, GroupeUtilisateursMembre, Salle,
)
from .ctx import Ctx, Introuvable, Refus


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


async def _salles_par_droit(ctx: Ctx, action: str) -> set[uuid.UUID]:
    user = ctx.user
    groupes = select(GroupeUtilisateursMembre.groupe_id).where(GroupeUtilisateursMembre.utilisateur_id == user.id)
    col = Droit.allumer if action == "allumer" else Droit.planifier
    droits = (await ctx.db.scalars(select(Droit).where(
        col.is_(True),
        or_(Droit.utilisateur_id == user.id, Droit.groupe_utilisateurs_id.in_(groupes))))).all()
    ids = {d.salle_id for d in droits if d.salle_id}
    gs = [d.groupe_salles_id for d in droits if d.groupe_salles_id]
    if gs:
        ids |= set((await ctx.db.scalars(select(GroupeSallesMembre.salle_id).where(
            GroupeSallesMembre.groupe_id.in_(gs)))).all())
    return ids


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
