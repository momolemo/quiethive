"""Droits temporaires : remplaçant, période de validité, expiration la nuit et créneaux qui en dépendaient."""
import datetime as dt

import pytest
from sqlalchemy import select

from quiethive.models import Creneau, Droit, Journal, Salle, Utilisateur
from quiethive.services import admin, droits, salles
from quiethive.services import schemas as sc
from quiethive.services.ctx import Ctx, Invalide, Refus
from quiethive.services.temps import to_utc

LUNDI = dt.date(2027, 1, 11)          # semaine de classe


@pytest.fixture(autouse=True)
async def _nettoyage(demo):
    """La base de démonstration est partagée : on retire ce que chaque test ajoute à M. Durand."""
    yield
    from quiethive import db as dbm
    async with dbm.session(demo["beaulieu"].id) as s:
        durand = await s.scalar(select(Utilisateur.id).where(Utilisateur.login == "m.durand"))
        s02 = await s.scalar(select(Salle.id).where(Salle.nom == "Salle 02"))
        for x in (await s.scalars(select(Droit).where(Droit.utilisateur_id == durand, Droit.salle_id != s02))).all():
            await s.delete(x)
        for x in (await s.scalars(select(Creneau).where(Creneau.auteur_id == durand))).all():
            await s.delete(x)
        await s.commit()


def _t(jour: dt.date, h: int, m: int = 0) -> dt.datetime:
    return to_utc(jour, dt.time(h, m))


async def _ids(ctx, *logins):
    return [await ctx.db.scalar(select(Utilisateur.id).where(Utilisateur.login == x)) for x in logins]


async def test_remplacement_puis_expiration(ctx_de):
    d = await ctx_de("beaulieu", "dir.jaures", horloge=_t(LUNDI, 8))
    martin, durand = await _ids(d, "mme.martin", "m.durand")
    bcd = await d.db.scalar(select(Salle).where(Salle.nom == "BCD"))

    ds = await admin.creer_remplacement(d, sc.RemplacementIn(remplacant_id=durand, remplace_id=martin,
                                                             fin=LUNDI + dt.timedelta(days=4)))
    assert {x.salle_id for x in ds} >= {bcd.id} and all(x.fin == LUNDI + dt.timedelta(days=4) for x in ds)
    assert ds[0].motif == "remplacement de Mme Martin"

    # pendant le remplacement : M. Durand voit la BCD, avec la date de fin, et planifie au plus jusqu'à vendredi
    e = await ctx_de("beaulieu", "m.durand", horloge=_t(LUNDI, 9))
    c = await salles.carte(e, bcd.id)
    assert c.acces_jusqu_au == LUNDI + dt.timedelta(days=4)
    cr = await salles.planifier(e, bcd.id, _t(LUNDI + dt.timedelta(days=1), 10), _t(LUNDI + dt.timedelta(days=1), 11),
                                hebdo=True)
    assert cr.jusqu_au == LUNDI + dt.timedelta(days=4)              # la répétition s'arrête avec le droit
    with pytest.raises(Invalide, match="s'arrête le"):
        await salles.planifier(e, bcd.id, _t(LUNDI + dt.timedelta(days=7), 10), _t(LUNDI + dt.timedelta(days=7), 11))
    plus_tard = await salles.planifier(e, bcd.id, _t(LUNDI + dt.timedelta(days=3), 14),
                                       _t(LUNDI + dt.timedelta(days=3), 15))

    # le lundi suivant, plus d'accès, même sans le passage de nuit
    apres = await ctx_de("beaulieu", "m.durand", horloge=_t(LUNDI + dt.timedelta(days=7), 9))
    with pytest.raises(Refus):
        await salles.carte(apres, bcd.id)

    # passage de nuit le samedi : droits retirés et journalisés, créneau futur supprimé
    nuit = Ctx(db=d.db, tenant=d.tenant, canal="worker", horloge=_t(LUNDI + dt.timedelta(days=5), 1))
    assert await admin.expirer_droits(nuit) == len(ds)
    assert not (await d.db.scalars(select(Droit).where(Droit.utilisateur_id == durand, Droit.fin.isnot(None)))).all()
    j = (await d.db.scalars(select(Journal).where(Journal.action == "droit_expire"))).all()
    assert len(j) == len(ds) and j[0].acteur == "worker"
    restants = {x.id for x in (await d.db.scalars(select(Creneau).where(Creneau.auteur_id == durand))).all()}
    assert cr.id in restants and plus_tard.id in restants          # passés : gardés (historique)


async def test_creneaux_futurs_retires_avec_le_droit(ctx_de):
    d = await ctx_de("beaulieu", "dir.jaures", horloge=_t(LUNDI, 8))
    _, durand = await _ids(d, "mme.martin", "m.durand")
    s01 = await d.db.scalar(select(Salle).where(Salle.nom == "Salle 01"))
    dr = await admin.creer_droit(d, sc.DroitIn(utilisateur_id=durand, salle_id=s01.id))
    e = await ctx_de("beaulieu", "m.durand", horloge=_t(LUNDI, 9))
    futur = await salles.planifier(e, s01.id, _t(LUNDI + dt.timedelta(days=2), 10), _t(LUNDI + dt.timedelta(days=2), 11))
    hebdo = await salles.planifier(e, s01.id, _t(LUNDI, 14), _t(LUNDI, 15), hebdo=True,
                                   jusqu_au=LUNDI + dt.timedelta(days=60))
    d2 = await ctx_de("beaulieu", "dir.jaures", horloge=_t(LUNDI + dt.timedelta(days=1), 8))
    await admin.supprimer_droit(d2, dr.id)
    assert await d2.db.get(Creneau, futur.id) is None
    h = await d2.db.get(Creneau, hebdo.id)
    await d2.db.refresh(h)
    assert h.jusqu_au == LUNDI                                       # la répétition s'arrête la veille


async def test_periode_validee_et_droit_a_venir(ctx_de):
    d = await ctx_de("beaulieu", "dir.jaures", horloge=_t(LUNDI, 8))
    _, durand = await _ids(d, "mme.martin", "m.durand")
    s01 = await d.db.scalar(select(Salle).where(Salle.nom == "Salle 01"))
    with pytest.raises(Invalide, match="déjà passée"):
        await admin.creer_droit(d, sc.DroitIn(utilisateur_id=durand, salle_id=s01.id, fin=LUNDI - dt.timedelta(days=1)))
    with pytest.raises(Invalide, match="avant la date de début"):
        await admin.creer_droit(d, sc.DroitIn(utilisateur_id=durand, salle_id=s01.id,
                                              debut=LUNDI + dt.timedelta(days=3), fin=LUNDI + dt.timedelta(days=2)))
    await admin.creer_droit(d, sc.DroitIn(utilisateur_id=durand, salle_id=s01.id, debut=LUNDI + dt.timedelta(days=2),
                                          fin=LUNDI + dt.timedelta(days=3)))
    avant = await ctx_de("beaulieu", "m.durand", horloge=_t(LUNDI + dt.timedelta(days=1), 9))
    assert not await droits.peut(avant, s01, "allumer")
    pendant = await ctx_de("beaulieu", "m.durand", horloge=_t(LUNDI + dt.timedelta(days=2), 9))
    assert await droits.peut(pendant, s01, "allumer")


async def test_remplacement_hors_de_son_ecole(ctx_de):
    d = await ctx_de("beaulieu", "dir.jaures", horloge=_t(LUNDI, 8))
    roux, durand = await _ids(d, "mme.roux", "m.durand")
    with pytest.raises(Invalide, match="aucune salle"):         # Mme Roux enseigne dans une autre école
        await admin.creer_remplacement(d, sc.RemplacementIn(remplacant_id=durand, remplace_id=roux,
                                                            fin=LUNDI + dt.timedelta(days=1)))
