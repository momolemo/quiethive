"""Calendrier : occurrences hebdomadaires à heure locale constante malgré le changement d'heure."""
import datetime as dt
import uuid

from quiethive.models import Creneau
from quiethive.services.temps import chevauchent, local, occurrences, to_utc


def _cr(debut, fin, **kw):
    return Creneau(id=uuid.uuid4(), tenant_id=uuid.uuid4(), salle_id=uuid.uuid4(), debut=debut, fin=fin, **kw)


def test_hebdo_traverse_changement_d_heure():
    debut = to_utc(dt.date(2027, 3, 22), dt.time(8, 30))      # lundi avant le passage à l'heure d'été (28/03)
    c = _cr(debut, debut + dt.timedelta(hours=1), hebdo=True, jusqu_au=dt.date(2027, 4, 12), exceptions=[])
    occ = occurrences(c, debut - dt.timedelta(days=1), debut + dt.timedelta(days=30))
    assert [local(a).strftime("%d/%m %H:%M") for a, _ in occ] == ["22/03 08:30", "29/03 08:30", "05/04 08:30", "12/04 08:30"]
    assert occ[0][0].utcoffset() == dt.timedelta(0) and occ[0][0].hour == 7 and occ[1][0].hour == 6


def test_exception_retire_une_occurrence():
    debut = to_utc(dt.date(2027, 1, 4), dt.time(10, 0))
    c = _cr(debut, debut + dt.timedelta(hours=1), hebdo=True, jusqu_au=dt.date(2027, 1, 25),
            exceptions=[dt.date(2027, 1, 11)])
    jours = [local(a).date().day for a, _ in occurrences(c, debut, debut + dt.timedelta(days=30))]
    assert jours == [4, 18, 25]


def test_chevauchement():
    t = to_utc(dt.date(2027, 1, 4), dt.time(10, 0))
    h = dt.timedelta(hours=1)
    assert chevauchent([(t, t + h)], [(t + h / 2, t + 2 * h)])
    assert not chevauchent([(t, t + h)], [(t + h, t + 2 * h)])   # bornes jointives : pas de chevauchement
