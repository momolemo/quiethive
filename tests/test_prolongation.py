"""Avant l'extinction : la carte prévient 5 min avant et propose « + 15 min », dans la limite des plages."""
import datetime as dt

import pytest
from sqlalchemy import select

from quiethive.models import Demande, Journal, Salle
from quiethive.services import salles
from quiethive.services.ctx import Invalide, Refus
from quiethive.services.journal_texte import lignes
from quiethive.services.temps import to_utc

JOUR = dt.date(2027, 1, 12)          # un mardi, hors vacances ; plage de démo de Beaulieu : 7 h - 23 h 30


def _t(h, m=0):
    return to_utc(JOUR, dt.time(h, m))


async def _bcd(ctx):
    return await ctx.db.scalar(select(Salle).where(Salle.nom == "BCD"))


async def test_avertissement_puis_prolongation(ctx_de):
    ctx = await ctx_de("beaulieu", "mme.martin", horloge=_t(10))
    s = await _bcd(ctx)
    await salles.allumer(ctx, s.id, 30)

    c = await salles.carte(await ctx_de("beaulieu", "mme.martin", horloge=_t(10, 20)), s.id)
    assert c.reste_min is None                                   # 10 min restantes : pas encore
    ctx = await ctx_de("beaulieu", "mme.martin", horloge=_t(10, 26))
    c = await salles.carte(ctx, s.id)
    assert (c.reste_min, c.peut_prolonger) == (4, True)
    assert c.as_dict()["extinction_dans_min"] == 4

    c = await salles.prolonger(ctx, s.id)
    assert c.fin == _t(10, 45) and c.reste_min is None
    ouvertes = (await ctx.db.scalars(select(Demande).where(Demande.salle_id == s.id, Demande.terminee_at.is_(None),
                                                            Demande.fin > _t(10, 26)))).all()
    assert len(ouvertes) == 1                                    # la demande est prolongée, pas dupliquée
    adm = await ctx_de("beaulieu", "admin")
    j = await adm.db.scalar(select(Journal).where(Journal.action == "prolongation").order_by(Journal.ts.desc()))
    x = (await lignes(adm, [j]))[0]
    assert x.phrase.replace(" ", " ") == "Wi-Fi prolongé de 15 min pour BCD, jusqu'à 10 h 45."
    await salles.eteindre(ctx, s.id)


async def test_pas_de_prolongation_au_dela_des_horaires(ctx_de):
    ctx = await ctx_de("beaulieu", "mme.martin", horloge=_t(23))
    s = await _bcd(ctx)
    await salles.allumer(ctx, s.id, 60)                          # coupé à 23 h 30, fin de la plage
    ctx = await ctx_de("beaulieu", "mme.martin", horloge=_t(23, 27))
    c = await salles.carte(ctx, s.id)
    assert c.reste_min == 3 and not c.peut_prolonger
    with pytest.raises(Refus):
        await salles.prolonger(ctx, s.id)
    await salles.eteindre(ctx, s.id)


async def test_prolonger_jusqu_a_la_fin_de_plage(ctx_de):
    ctx = await ctx_de("beaulieu", "mme.martin", horloge=_t(22, 50))
    s = await _bcd(ctx)
    await salles.allumer(ctx, s.id, 30)                          # jusqu'à 23 h 20
    ctx = await ctx_de("beaulieu", "mme.martin", horloge=_t(23, 17))
    c = await salles.prolonger(ctx, s.id)
    assert c.fin == _t(23, 30)                                   # 10 min seulement : la plage s'arrête là
    await salles.eteindre(ctx, s.id)


async def test_prolonger_un_creneau(ctx_de):
    ctx = await ctx_de("beaulieu", "mme.martin", horloge=_t(8))
    s = await _bcd(ctx)
    await salles.planifier(ctx, s.id, _t(14), _t(15))
    ctx = await ctx_de("beaulieu", "mme.martin", horloge=_t(14, 56))
    c = await salles.carte(ctx, s.id)
    assert c.reste_min == 4 and c.peut_prolonger
    c = await salles.prolonger(ctx, s.id)
    assert c.fin == _t(15, 15)                                   # une demande prend le relais du créneau
    await salles.eteindre(ctx, s.id)


async def test_prolonger_une_salle_eteinte(ctx_de):
    ctx = await ctx_de("beaulieu", "mme.martin", horloge=_t(9))
    with pytest.raises(Invalide):
        await salles.prolonger(ctx, (await _bcd(ctx)).id)
    m = await ctx_de("beaulieu", "m.durand", horloge=_t(9))
    with pytest.raises(Refus):                                   # pas sa salle
        await salles.prolonger(m, (await _bcd(m)).id)
