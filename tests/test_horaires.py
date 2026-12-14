"""Horaires autorisés choisis à la création d'un établissement (modèles, personnalisé, aucun)."""
import datetime as dt

import pytest
from sqlalchemy import select

from quiethive.models import Etablissement, PlageAutorisee
from quiethive.services import admin
from quiethive.services import schemas as sc
from quiethive.services.ctx import Invalide


async def _plages(ctx, e):
    return sorted([(p.jours, p.debut, p.fin) for p in (await ctx.db.scalars(
        select(PlageAutorisee).where(PlageAutorisee.etablissement_id == e.id))).all()], key=lambda x: x[1])


async def _nettoyer(ctx, *etabs):
    for e in etabs:
        await ctx.db.delete(await ctx.db.get(Etablissement, e.id))
    await ctx.db.commit()


async def test_modeles_a_la_creation(ctx_de):
    a = await ctx_de("valdeloire", "admin")
    defaut = await admin.creer_etablissement(a, sc.EtablissementCreation(nom="École test défaut"))
    assert await _plages(a, defaut) == [([0, 1, 3, 4], dt.time(8), dt.time(17))]            # 4 jours
    college = await admin.creer_etablissement(a, sc.EtablissementCreation(nom="Collège test", profil="secondaire"))
    assert [p[0] for p in await _plages(a, college)] == [[0, 1, 3, 4], [2]]
    merc = await admin.creer_etablissement(a, sc.EtablissementCreation(nom="École test mercredi",
                                                                      modele_horaires="ecole_mercredi"))
    assert ([2], dt.time(8), dt.time(12)) in await _plages(a, merc)
    perso = await admin.creer_etablissement(a, sc.EtablissementCreation(
        nom="École test perso", horaires=[sc.Horaire(jours=[4, 0], debut=dt.time(9), fin=dt.time(12))]))
    assert await _plages(a, perso) == [([0, 4], dt.time(9), dt.time(12))]
    vide = await admin.creer_etablissement(a, sc.EtablissementCreation(nom="École test vide", horaires=[]))
    assert await _plages(a, vide) == []
    with pytest.raises(Invalide):
        await admin.creer_etablissement(a, sc.EtablissementCreation(
            nom="École test invalide", horaires=[sc.Horaire(jours=[0], debut=dt.time(12), fin=dt.time(9))]))
    # remplacer par un modèle
    await admin.appliquer_modele(a, perso.id, "ecole")
    assert await _plages(a, perso) == [([0, 1, 3, 4], dt.time(8), dt.time(17))]
    with pytest.raises(Invalide):
        await admin.appliquer_modele(a, perso.id, "inconnu")
    await _nettoyer(a, defaut, college, merc, perso, vide)


async def test_demo_sans_plage_en_double(ctx_de):
    a = await ctx_de("valdeloire", "admin")
    moulin = await a.db.scalar(select(Etablissement).where(Etablissement.nom == "École du Moulin"))
    assert len(await _plages(a, moulin)) == 1
