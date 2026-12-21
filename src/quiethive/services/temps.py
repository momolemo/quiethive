"""Calculs de temps : plages autorisées, fermetures, occurrences des créneaux."""
from __future__ import annotations

import datetime as dt
from dataclasses import dataclass
from typing import Iterable

from ..config import settings
from ..models import Creneau, Fermeture, PlageAutorisee

JOURS = ["lundi", "mardi", "mercredi", "jeudi", "vendredi", "samedi", "dimanche"]
JOURS_COURTS = ["lun", "mar", "mer", "jeu", "ven", "sam", "dim"]


def tz():
    return settings().tz


def local(t: dt.datetime) -> dt.datetime:
    return t.astimezone(tz())


def to_utc(d: dt.date, t: dt.time) -> dt.datetime:
    return dt.datetime.combine(d, t, tzinfo=tz()).astimezone(dt.UTC)


@dataclass
class Calendrier:
    """Plages et fermetures d'un établissement (ou de tout le tenant pour les fermetures)."""
    plages: list[PlageAutorisee]
    fermetures: list[Fermeture]

    def ferme(self, jour: dt.date) -> Fermeture | None:
        return next((f for f in self.fermetures if f.debut <= jour <= f.fin), None)

    def fenetres(self, jour: dt.date) -> list[tuple[dt.datetime, dt.datetime]]:
        """Fenêtres autorisées (UTC) d'un jour local, fusionnées."""
        if self.ferme(jour):
            return []
        wd = jour.weekday()
        iv = sorted((to_utc(jour, p.debut), to_utc(jour, p.fin)) for p in self.plages if wd in p.jours and p.fin > p.debut)
        out: list[list[dt.datetime]] = []
        for a, b in iv:
            if out and a <= out[-1][1]:
                out[-1][1] = max(out[-1][1], b)
            else:
                out.append([a, b])
        return [(a, b) for a, b in out]

    def autorise(self, t: dt.datetime) -> bool:
        return self.fenetre(t) is not None

    def fenetre(self, t: dt.datetime) -> tuple[dt.datetime, dt.datetime] | None:
        for a, b in self.fenetres(local(t).date()):
            if a <= t < b:
                return a, b
        return None

    def ouverture(self, t: dt.datetime, jours: int = 62) -> dt.datetime | None:
        """Début de la prochaine fenêtre autorisée après t (None si aucune dans les `jours` à venir)."""
        d = local(t).date()
        for _ in range(jours):
            for a, _b in self.fenetres(d):
                if a > t:
                    return a
            d += dt.timedelta(days=1)
        return None

    def contient(self, debut: dt.datetime, fin: dt.datetime) -> bool:
        """Vrai si [debut, fin] tient dans une seule fenêtre autorisée."""
        w = self.fenetre(debut)
        return w is not None and fin <= w[1]

    def secondes_hors_plage(self, a: dt.datetime, b: dt.datetime, tolerance_s: int = 0) -> int:
        """Durée de [a, b] hors des fenêtres autorisées. Un dépassement d'au plus `tolerance_s` ne compte pas :
        en fin de plage, la boucle éteint la borne à son passage suivant."""
        total, t = 0.0, a
        d = local(a).date()
        while d <= local(b).date():
            for wa, wb in self.fenetres(d):
                if wb <= t or wa >= b:
                    continue
                trou = (wa - t).total_seconds()
                total += trou if trou > tolerance_s else 0
                t = max(t, wb)
            d += dt.timedelta(days=1)
        reste = (b - t).total_seconds()
        return int(total + (reste if reste > tolerance_s else 0))


def occurrences(c: Creneau, start: dt.datetime, end: dt.datetime) -> list[tuple[dt.datetime, dt.datetime]]:
    """Occurrences d'un créneau qui recoupent [start, end), heure locale conservée (changements d'heure)."""
    d0 = local(c.debut)
    duree = c.fin - c.debut
    if not c.hebdo:
        return [(c.debut, c.fin)] if c.debut < end and c.fin > start and d0.date() not in (c.exceptions or []) else []
    out = []
    first = local(start - duree).date()
    # aligner sur le jour de semaine du créneau
    delta = (d0.date().weekday() - first.weekday()) % 7
    jour = max(first + dt.timedelta(days=delta), d0.date())
    if jour < d0.date():
        jour = d0.date()
    limite = c.jusqu_au or (local(end).date() + dt.timedelta(days=1))
    while jour <= limite:
        a = to_utc(jour, d0.time().replace(tzinfo=None))
        b = a + duree
        if a >= end:
            break
        if b > start and jour not in (c.exceptions or []):
            out.append((a, b))
        jour += dt.timedelta(days=7)
    return out


def chevauchent(a: Iterable[tuple[dt.datetime, dt.datetime]], b: Iterable[tuple[dt.datetime, dt.datetime]]) -> bool:
    bl = list(b)
    return any(x0 < y1 and y0 < x1 for x0, x1 in a for y0, y1 in bl)


def fmt_h(t: dt.datetime) -> str:
    lt = local(t)
    # espaces insécables : « 15 h 00 » ne se coupe jamais en fin de ligne
    return f"{lt.hour}\u00a0h\u00a0{lt.minute:02d}" if lt.minute else f"{lt.hour}\u00a0h"


def fmt_plage(a: dt.datetime, b: dt.datetime) -> str:
    return f"{fmt_h(a)} – {fmt_h(b)}"


MOIS = ["janvier", "février", "mars", "avril", "mai", "juin", "juillet", "août", "septembre", "octobre",
        "novembre", "décembre"]


def fmt_quand(t: dt.datetime, now: dt.datetime) -> str:
    """« à 7 h 30 », « demain à 8 h », « lundi à 8 h 15 », « le 5 janvier à 8 h »."""
    lt, ln = local(t), local(now)
    ecart = (lt.date() - ln.date()).days
    h = fmt_h(t)
    if ecart <= 0:
        return f"à {h}"
    if ecart == 1:
        return f"demain à {h}"
    if ecart < 7:
        return f"{JOURS[lt.weekday()]} à {h}"
    return f"le {lt.day}{'er' if lt.day == 1 else ''} {MOIS[lt.month - 1]} à {h}"
