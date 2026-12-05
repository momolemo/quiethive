"""Droits par profil d'établissement, allumage, plages autorisées et état voulu des bornes."""
import datetime as dt

import pytest
from sqlalchemy import select

from quiethive.models import Borne, Salle
from quiethive.services import droits, salles
from quiethive.services.ctx import Refus
from quiethive.services.etat import etat_voulu_bornes
from quiethive.services.temps import to_utc

MARDI_10H = to_utc(dt.date(2027, 1, 5), dt.time(10, 0))
SAMEDI_10H = to_utc(dt.date(2027, 1, 9), dt.time(10, 0))
NOEL = to_utc(dt.date(2026, 12, 22), dt.time(10, 0))


async def _noms(ctx):
    return sorted(s.nom for s in await droits.salles_visibles(ctx))


async def test_primaire_seulement_les_salles_attribuees(ctx_de):
    assert await _noms(await ctx_de("beaulieu", "mme.martin")) == ["BCD", "Salle 01"]
    assert await _noms(await ctx_de("beaulieu", "m.durand")) == ["Salle 02"]


async def test_secondaire_toutes_les_salles_de_l_etablissement(ctx_de):
    assert await _noms(await ctx_de("valdeloire", "prof.dupont")) == ["CDI", "Salle 101", "Salle 102", "Salle 103"]


async def test_directeur_voit_son_etablissement(ctx_de):
    noms = await _noms(await ctx_de("beaulieu", "dir.jaures"))
    assert "BCD" in noms and "CP" not in noms and len(noms) == 7


async def test_salle_d_un_collegue_refusee(ctx_de):
    ctx = await ctx_de("beaulieu", "m.durand", horloge=MARDI_10H)
    s01 = await ctx.db.scalar(select(Salle).where(Salle.nom == "Salle 01"))
    with pytest.raises(Refus):
        await salles.allumer(ctx, s01.id, 30)


async def test_allumage_puis_etat_voulu_puis_extinction(ctx_de, demo):
    ctx = await ctx_de("beaulieu", "mme.martin", horloge=MARDI_10H)
    s01 = await ctx.db.scalar(select(Salle).where(Salle.nom == "Salle 01"))
    carte = await salles.allumer(ctx, s01.id, 30)
    assert carte.etat in ("demarrage", "actif")
    b = await ctx.db.scalar(select(Borne).where(Borne.libelle == "AP-JAU-S01"))
    v = await etat_voulu_bornes(ctx.db, demo["beaulieu"], MARDI_10H + dt.timedelta(minutes=10))
    assert v[b.id].on and v[b.id].cause == "clic"
    v = await etat_voulu_bornes(ctx.db, demo["beaulieu"], MARDI_10H + dt.timedelta(minutes=31))
    assert not v[b.id].on                                  # extinction automatique à la fin de la durée
    await salles.eteindre(ctx, s01.id)
    v = await etat_voulu_bornes(ctx.db, demo["beaulieu"], MARDI_10H + dt.timedelta(minutes=10))
    assert not v[b.id].on


async def test_hors_plage_refuse(ctx_de):
    ctx = await ctx_de("valdeloire", "m.leroy", horloge=SAMEDI_10H)    # école du Moulin : pas le samedi
    c1 = await ctx.db.scalar(select(Salle).where(Salle.nom == "Classe 1"))
    with pytest.raises(Refus):
        await salles.allumer(ctx, c1.id, 30)


async def test_creneau_avec_prealumage(ctx_de, demo):
    ctx = await ctx_de("valdeloire", "m.leroy", horloge=MARDI_10H)
    c1 = await ctx.db.scalar(select(Salle).where(Salle.nom == "Classe 1"))
    debut = to_utc(dt.date(2027, 1, 7), dt.time(9, 0))
    await salles.planifier(ctx, c1.id, debut, debut + dt.timedelta(hours=1), hebdo=True, jusqu_au=dt.date(2027, 1, 28))
    b = await ctx.db.scalar(select(Borne).where(Borne.libelle == "AP-MOU-CLASSE1"))
    t = demo["valdeloire"]
    assert not (await etat_voulu_bornes(ctx.db, t, debut - dt.timedelta(minutes=10)))[b.id].on
    v = await etat_voulu_bornes(ctx.db, t, debut - dt.timedelta(minutes=3))         # pré-allumage de 5 min
    assert v[b.id].on and v[b.id].cause == "creneau"
    assert (await etat_voulu_bornes(ctx.db, t, debut + dt.timedelta(days=7, minutes=30)))[b.id].on
    assert not (await etat_voulu_bornes(ctx.db, t, debut + dt.timedelta(minutes=61)))[b.id].on


async def test_creneau_qui_chevauche_refuse(ctx_de):
    ctx = await ctx_de("valdeloire", "m.leroy", horloge=MARDI_10H)
    c1 = await ctx.db.scalar(select(Salle).where(Salle.nom == "Classe 1"))
    debut = to_utc(dt.date(2027, 1, 14), dt.time(9, 30))                 # recoupe l'occurrence du 14/01 9 h–10 h
    from quiethive.services.ctx import ServiceError
    with pytest.raises(ServiceError):
        await salles.planifier(ctx, c1.id, debut, debut + dt.timedelta(hours=1))


async def test_fermeture_eteint(ctx_de, demo):
    ctx = await ctx_de("beaulieu", "mme.martin", horloge=MARDI_10H)
    from quiethive.services import admin
    from quiethive.services import schemas as sc
    adm = await ctx_de("beaulieu", "admin", horloge=MARDI_10H)
    await admin.creer_fermeture(adm, sc.FermetureIn(libelle="Vacances de Noël", debut=dt.date(2026, 12, 19),
                                                    fin=dt.date(2027, 1, 3)))
    ctx.horloge = NOEL
    s01 = await ctx.db.scalar(select(Salle).where(Salle.nom == "Salle 01"))
    with pytest.raises(Refus):
        await salles.allumer(ctx, s01.id, 30)
