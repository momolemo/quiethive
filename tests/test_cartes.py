"""Cartes des salles grisées hors des plages autorisées : motif et prochaine ouverture."""
import datetime as dt

from sqlalchemy import select

from quiethive.models import Salle
from quiethive.services import salles
from quiethive.services.temps import fmt_quand as _fmt_quand, local, to_utc


def fmt_quand(t, now):
    return _fmt_quand(t, now).replace("\u00a0", " ")

# École du Moulin (valdeloire) : plage par défaut du lundi au vendredi, 8 h – 17 h (plus 8 h 20 – 16 h 40).
def _t(jour, h, m=0):
    return to_utc(dt.date(2027, 1, jour), dt.time(h, m))


async def _carte(ctx_de, horloge, nom="Classe 1"):
    ctx = await ctx_de("valdeloire", "m.leroy", horloge=horloge)
    s = await ctx.db.scalar(select(Salle).where(Salle.nom == nom))
    c = await salles.carte(ctx, s.id)
    c.motif = c.motif and c.motif.replace("\u00a0", " ")
    return c


async def test_dans_la_plage_la_carte_est_allumable(ctx_de):
    c = await _carte(ctx_de, _t(5, 10))                     # mardi 10 h
    assert c.autorise and c.motif is None and c.as_dict()["autorise"] is True


async def test_samedi_grisee_jusqu_a_lundi(ctx_de):
    c = await _carte(ctx_de, _t(9, 10))                     # samedi 10 h
    assert not c.autorise
    assert local(c.ouverture) == dt.datetime(2027, 1, 11, 8, 20, tzinfo=local(c.ouverture).tzinfo)
    assert c.motif == "Wi-Fi non autorisé à cette heure. Possible lundi à 8 h 20."
    assert c.as_dict()["autorise_a_partir_de"].startswith("2027-01-11T07:20")


async def test_le_soir_ouverture_le_lendemain(ctx_de):
    c = await _carte(ctx_de, _t(5, 18))                     # mardi 18 h
    assert not c.autorise and c.motif.endswith("Possible jeudi à 8 h 20.")    # pas d'école le mercredi
    c = await _carte(ctx_de, _t(5, 7, 30))                  # mardi 7 h 30
    assert c.motif.endswith("Possible à 8 h 20.")


async def test_fermeture_donne_son_libelle(ctx_de):
    from quiethive.services import admin
    from quiethive.services import schemas as sc
    adm = await ctx_de("valdeloire", "admin", horloge=_t(5, 10))
    await admin.creer_fermeture(adm, sc.FermetureIn(libelle="Pont de l'Ascension",
                                                    debut=dt.date(2027, 5, 6), fin=dt.date(2027, 5, 7)))
    c = await _carte(ctx_de, to_utc(dt.date(2027, 5, 6), dt.time(10, 0)))   # jeudi de l'Ascension, 10 h
    assert not c.autorise
    assert c.motif == "Pont de l'Ascension : le Wi-Fi pourra s'allumer lundi à 8 h 20."


def test_fmt_quand():
    now = _t(5, 7)                                          # mardi 5 janvier, 7 h
    assert fmt_quand(_t(5, 8, 20), now) == "à 8 h 20"
    assert fmt_quand(_t(6, 8), now) == "demain à 8 h"
    assert fmt_quand(_t(8, 8, 20), now) == "vendredi à 8 h 20"
    assert fmt_quand(to_utc(dt.date(2027, 2, 1), dt.time(8, 0)), now) == "le 1er février à 8 h"
