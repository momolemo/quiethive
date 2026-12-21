"""Rapport de conformité mensuel (PDF) : pour le conseil d'école, les élus, ou l'archivage.

Une page de synthèse lisible par tous (verdict, chiffres clés, heures par jour), puis le détail par salle, les
horaires autorisés, les fermetures du mois et les incidents.
"""
from __future__ import annotations

import calendar
import datetime as dt
import uuid
from dataclasses import dataclass, field
from pathlib import Path

from sqlalchemy import or_, select

from ..models import Alerte, Borne, Etablissement, Fermeture, PlageAutorisee, SalleBorne, Salle
from . import alertes_texte, calendrier, stats
from .ctx import Ctx, Invalide
from .temps import JOURS, MOIS, local

POLICES = Path(__file__).parent / "polices"
BLEU_NUIT, MIEL, GRIS, GRIS_CLAIR = (20, 33, 61), (242, 169, 0), (91, 102, 125), (227, 230, 236)
VERT, ORANGE = (47, 133, 90), (196, 92, 0)
COUVERTURE_MIN = 99         # % du temps contrôlé en dessous duquel le rapport ne conclut pas « conforme »
LOI = ("Loi n° 2015-136 du 9 février 2015, article 7 : dans les classes des écoles primaires, l'accès sans fil "
       "à internet est désactivé lorsqu'il n'est pas utilisé pour des activités numériques pédagogiques.")


@dataclass
class EtabRapport:
    nom: str
    plages: list[str]
    officiel: bool


@dataclass
class Rapport:
    collectivite: str
    perimetre: str
    du: dt.date
    au: dt.date
    arrete_au: dt.date | None           # mois en cours : chiffres arrêtés à cette date
    ind: stats.Indicateurs
    etabs: list[EtabRapport]
    fermetures: list[tuple[str, dt.date, dt.date, str]]
    incidents: list[dict] = field(default_factory=list)
    genere_le: dt.datetime = field(default_factory=lambda: dt.datetime.now(dt.UTC))

    @property
    def titre_mois(self) -> str:
        return f"{MOIS[self.du.month - 1]} {self.du.year}"

    @property
    def conforme(self) -> bool:
        return self.ind.hors_plage_s < 60 and self.complet

    @property
    def complet(self) -> bool:
        """Le Wi-Fi a-t-il été assez surveillé pour affirmer quelque chose ?"""
        d = self.ind.disponibilite
        return d is not None and d >= COUVERTURE_MIN

    @property
    def verdict(self) -> tuple[str, str]:
        """(titre, explication) : une émission hors horaires d'abord, puis ce qu'on n'a pas pu contrôler."""
        d = self.ind.disponibilite
        if self.ind.hors_plage_s >= 60:
            return (f"À examiner : {_h(self.ind.hors_plage_s / 3600)} d'émission hors des horaires autorisés",
                    "Voir le détail par salle et les incidents : une borne a émis alors que le Wi-Fi n'était pas autorisé.")
        if d is None:
            return ("Aucun relevé sur la période", "Aucune borne n'était suivie : ce rapport ne permet pas de conclure.")
        if not self.complet:
            return ("Relevés incomplets : aucune émission constatée hors des horaires",
                    f"L'état des bornes n'a été contrôlé que {_n(d)} % du temps (matériel injoignable ou pilotage arrêté).")
        return ("Conforme : aucune émission hors des horaires autorisés",
                "Le Wi-Fi ne s'est allumé que sur demande d'un enseignant ou pour un créneau planifié, "
                "dans les horaires fixés.")


def mois_de(texte: str | None, aujourd_hui: dt.date) -> dt.date:
    """« 2026-11 » → 1er novembre 2026 ; vide : le mois précédent (le dernier mois complet)."""
    if not texte:
        prec = aujourd_hui.replace(day=1) - dt.timedelta(days=1)
        return prec.replace(day=1)
    try:
        a, m = texte.split("-")[:2]
        d = dt.date(int(a), int(m), 1)
    except (ValueError, TypeError):
        raise Invalide("mois attendu au format AAAA-MM", "mois") from None
    if d > aujourd_hui:
        raise Invalide("ce mois n'a pas encore commencé", "mois")
    return d


def _plage(p: PlageAutorisee) -> str:
    jours = sorted(p.jours)
    if jours == list(range(jours[0], jours[-1] + 1)) and len(jours) > 2:
        j = f"du {JOURS[jours[0]]} au {JOURS[jours[-1]]}"
    else:
        j = ", ".join(JOURS[x] for x in jours)
    return f"{j[0].upper()}{j[1:]}, de {_heure(p.debut)} à {_heure(p.fin)}"


def _heure(t: dt.time) -> str:
    return f"{t.hour} h {t.minute:02d}" if t.minute else f"{t.hour} h"


def _n(x: float) -> str:
    """Nombre à la française : 42,8."""
    return f"{x:g}".replace(".", ",")


async def construire(ctx: Ctx, mois: dt.date, etablissement_id: uuid.UUID | None = None,
                     systeme: bool = False) -> Rapport:
    """`systeme` : envoi mensuel par le worker (pas d'utilisateur connecté)."""
    if not systeme:
        ctx.exiger("directeur")
    if not systeme and not ctx.au_moins("admin"):
        etablissement_id = ctx.user.etablissement_id if ctx.user else None
        if etablissement_id is None:
            raise Invalide("aucun établissement rattaché à votre compte")
    aujourd_hui = local(ctx.now).date()
    du = mois.replace(day=1)
    au = du.replace(day=calendar.monthrange(du.year, du.month)[1])
    arrete = aujourd_hui if au >= aujourd_hui else None
    ind = await stats.indicateurs(ctx.db, ctx.tenant, du, au, etablissement_id=etablissement_id)

    q = select(Etablissement).order_by(Etablissement.nom)
    if etablissement_id:
        q = q.where(Etablissement.id == etablissement_id)
    etabs = list((await ctx.db.scalars(q)).all())
    if etablissement_id and not etabs:
        raise Invalide("établissement introuvable")
    ids = [e.id for e in etabs]
    plages = (await ctx.db.scalars(select(PlageAutorisee).where(PlageAutorisee.etablissement_id.in_(ids))
                                   .order_by(PlageAutorisee.debut))).all() if ids else []
    lignes = [EtabRapport(e.nom, [_plage(p) for p in plages if p.etablissement_id == e.id], e.calendrier_officiel)
              for e in etabs]

    noms = {e.id: e.nom for e in etabs}
    fermetures = [(f.libelle, max(f.debut, du), min(f.fin, au), noms.get(f.etablissement_id, "tous les établissements"))
                  for f in (await ctx.db.scalars(select(Fermeture).where(
                      Fermeture.debut <= au, Fermeture.fin >= du,
                      or_(Fermeture.etablissement_id.is_(None), Fermeture.etablissement_id.in_(ids))))).all()]
    if any(e.calendrier_officiel for e in etabs):
        qui = "calendrier officiel" if all(e.calendrier_officiel for e in etabs) else \
            ", ".join(e.nom for e in etabs if e.calendrier_officiel)
        fermetures += [(p.libelle, max(p.debut, du), min(p.fin, au), qui)
                       for p in await calendrier.periodes(ctx.db, ctx.tenant, du) if p.debut <= au]
    fermetures.sort(key=lambda x: x[1])

    # incidents : alertes ouvertes pendant le mois, sur les équipements et bornes du périmètre
    q = select(Alerte).where(Alerte.created_at >= _debut_utc(du), Alerte.created_at < _debut_utc(au + dt.timedelta(1)))
    if etablissement_id:
        bornes = select(SalleBorne.borne_id).join(Salle, Salle.id == SalleBorne.salle_id) \
            .where(Salle.etablissement_id == etablissement_id)
        eqs = select(Borne.switch_id).where(Borne.id.in_(bornes)).union(
            select(Borne.controleur_id).where(Borne.id.in_(bornes)))
        q = q.where(or_(Alerte.borne_id.in_(bornes), Alerte.equipement_id.in_(eqs)))
    al = list((await ctx.db.scalars(q.order_by(Alerte.created_at))).all())
    tx = await alertes_texte.rediger_toutes(ctx.db, al)
    incidents = [{"debut": local(a.created_at), "fin": local(a.resolue_at) if a.resolue_at else None,
                  "titre": tx[a.id].titre, "lieu": tx[a.id].lieu, "type": a.type} for a in al]

    perimetre = etabs[0].nom if etablissement_id else (
        "tous les établissements" if len(etabs) != 1 else etabs[0].nom)
    return Rapport(ctx.tenant.nom, perimetre, du, au, arrete, ind, lignes, fermetures, incidents)


def _debut_utc(jour: dt.date) -> dt.datetime:
    from .temps import to_utc
    return to_utc(jour, dt.time(0))


# ---------------------------------------------------------------------------
# Mise en page
# ---------------------------------------------------------------------------
def _h(heures: float) -> str:
    """12.5 → « 12 h 30 » ; 0.2 → « 12 min »."""
    m = int(round(heures * 60))
    if m < 60:
        return f"{m} min"
    return f"{m // 60} h {m % 60:02d}" if m % 60 else f"{m // 60} h"


def _date(d: dt.date) -> str:
    return f"{d.day}{'er' if d.day == 1 else ''} {MOIS[d.month - 1]}"


def nom_fichier(r: Rapport) -> str:
    import re
    import unicodedata
    base = unicodedata.normalize("NFKD", f"{r.collectivite} {r.perimetre}").encode("ascii", "ignore").decode()
    return f"rapport-wifi-{r.du:%Y-%m}-" + re.sub(r"[^a-z0-9]+", "-", base.lower()).strip("-")[:60] + ".pdf"


def pdf(r: Rapport) -> bytes:
    from fpdf import FPDF
    from fpdf.enums import XPos, YPos

    class Doc(FPDF):
        def footer(self):
            self.set_y(-14)
            self.set_font("inter", size=7)
            self.set_text_color(*GRIS)
            self.multi_cell(0, 3.2, LOI, align="L")
            self.set_y(-6)
            self.cell(0, 3, f"QuietHive · {r.collectivite} · généré le {local(r.genere_le):%d/%m/%Y à %H:%M}"
                      f" · page {self.page_no()}/{{nb}}", align="R")

    doc = Doc(format="A4")
    doc.set_title(f"Rapport de conformité Wi-Fi, {r.titre_mois} — {r.collectivite}")
    doc.set_author("QuietHive")
    doc.set_creator("QuietHive")
    doc.add_font("inter", "", POLICES / "Inter-Regular.ttf")
    doc.add_font("inter", "B", POLICES / "Inter-Bold.ttf")
    doc.add_font("grotesk", "B", POLICES / "SpaceGrotesk-Bold.ttf")
    doc.set_margins(16, 16, 16)
    doc.set_auto_page_break(True, margin=20)
    doc.alias_nb_pages()
    doc.add_page()
    W = doc.w - doc.l_margin - doc.r_margin
    nl = dict(new_x=XPos.LMARGIN, new_y=YPos.NEXT)

    # --- en-tête : marque, titre ---------------------------------------------------------
    _logo(doc, doc.l_margin, 15, 9)
    doc.set_xy(doc.l_margin + 11, 16.2)
    doc.set_font("grotesk", "B", 13)
    doc.set_text_color(*BLEU_NUIT)
    doc.cell(0, 6, "QuietHive", **nl)
    doc.ln(6)
    doc.set_font("inter", "B", 9)
    doc.set_text_color(*GRIS)
    doc.cell(0, 5, f"{r.collectivite.upper()} · {r.perimetre.upper()}", **nl)
    doc.set_font("grotesk", "B", 22)
    doc.set_text_color(*BLEU_NUIT)
    doc.cell(0, 11, f"Rapport de conformité Wi-Fi — {r.titre_mois}", **nl)
    doc.set_font("inter", "", 9.5)
    doc.set_text_color(*GRIS)
    periode = f"Du {_date(r.du)} au {_date(r.au)} {r.au.year}"
    if r.arrete_au:
        periode += f" · mois en cours, chiffres arrêtés au {_date(r.arrete_au)}"
    doc.cell(0, 5, periode, **nl)
    doc.ln(4)

    # --- verdict -----------------------------------------------------------------------------
    i = r.ind
    couleur = VERT if r.conforme else ORANGE
    y = doc.get_y()
    doc.set_fill_color(*couleur)
    doc.rect(doc.l_margin, y, 1.6, 17, "F")
    doc.set_fill_color(*(c + (255 - c) * 9 // 10 for c in couleur))
    doc.rect(doc.l_margin + 1.6, y, W - 1.6, 17, "F")
    doc.set_xy(doc.l_margin + 6, y + 2.6)
    doc.set_font("inter", "B", 12)
    doc.set_text_color(*couleur)
    doc.cell(0, 6, r.verdict[0], **nl)
    doc.set_x(doc.l_margin + 6)
    doc.set_font("inter", "", 9)
    doc.set_text_color(*BLEU_NUIT)
    doc.cell(0, 5, r.verdict[1], **nl)
    doc.set_y(y + 22)

    # --- chiffres clés -------------------------------------------------------------------------
    clic, cren = i.allumages.get("clic", 0), i.allumages.get("creneau", 0)
    tuiles = [
        (_h(i.emission_s / 3600), "d'émission au total", f"{i.nb_bornes} borne{'s' if i.nb_bornes > 1 else ''}"),
        (str(clic + cren + i.allumages.get("autres", 0)), "allumages",
         f"{clic} à la demande, {cren} planifié{'s' if cren > 1 else ''}"),
        (f"{_n(i.duree_moyenne_min)} min" if i.duree_moyenne_min else "—", "par allumage en moyenne",
         f"{i.sessions_vides} sans appareil connecté" if i.sessions else ""),
        (f"{_n(i.disponibilite)} %" if i.disponibilite is not None else "—", "du temps contrôlé",
         f"{_n(i.energie_evitee_kwh)} kWh non consommés" if i.energie_evitee_kwh else ""),
    ]
    larg = (W - 3 * 4) / 4
    y = doc.get_y()
    for k, (val, lib, sous) in enumerate(tuiles):
        x = doc.l_margin + k * (larg + 4)
        doc.set_draw_color(*GRIS_CLAIR)
        doc.rect(x, y, larg, 22, "D")
        doc.set_xy(x + 3, y + 3)
        doc.set_font("grotesk", "B", 15)
        doc.set_text_color(*BLEU_NUIT)
        doc.cell(larg - 6, 7, val)
        doc.set_xy(x + 3, y + 11)
        doc.set_font("inter", "B", 7.5)
        doc.cell(larg - 6, 4, lib)
        doc.set_xy(x + 3, y + 15.5)
        doc.set_font("inter", "", 7)
        doc.set_text_color(*GRIS)
        doc.cell(larg - 6, 4, sous)
    doc.set_y(y + 28)

    # --- heures d'émission par jour ------------------------------------------------------------
    _titre(doc, "Heures d'émission par jour")
    _barres(doc, r, W)

    # --- par salle -------------------------------------------------------------------------------
    _titre(doc, "Par salle")
    if not i.par_salle:
        _texte(doc, "Aucune émission ce mois-ci.")
    else:
        plusieurs = len({s["etablissement"] for s in i.par_salle}) > 1
        cols = ([("Établissement", 0.31)] if plusieurs else []) + [
            ("Salle", 0.24 if plusieurs else 0.45), ("Émission", 0.14), ("Allumages", 0.14), ("Hors horaires", 0.17)]
        cols = [(n, f * W / sum(x for _, x in cols)) for n, f in cols]
        lignes = [([s["etablissement"]] if plusieurs else []) + [
            s["salle"], _h(s["heures_emission"]) if s["heures_emission"] * 60 >= 1 else "—", str(s["allumages"]),
            "—" if s.get("heures_hors_plage", 0) * 60 < 1 else _h(s["heures_hors_plage"])] for s in i.par_salle]
        _tableau(doc, cols, lignes, alerte_col=len(cols) - 1)

    # --- horaires et fermetures ------------------------------------------------------------------
    _titre(doc, "Horaires autorisés")
    doc.set_font("inter", "", 7.5)
    doc.set_text_color(*GRIS)
    doc.cell(0, 4, f"En fin de plage, une extinction dans les {stats.TOLERANCE_S // 60} minutes n'est pas comptée "
             "comme une émission hors horaires (délai normal).", **nl)
    for e in r.etabs:
        doc.set_font("inter", "B", 8.5)
        doc.set_text_color(*BLEU_NUIT)
        doc.cell(0, 5, e.nom + ("" if e.officiel else " (ne suit pas le calendrier officiel des vacances)"), **nl)
        doc.set_font("inter", "", 8.5)
        doc.set_text_color(*GRIS)
        for p in e.plages or ["Aucune plage : le Wi-Fi ne peut pas s'allumer."]:
            doc.cell(0, 4.5, f"   {p}", **nl)
    doc.ln(1)
    _titre(doc, "Vacances, jours fériés et fermetures du mois")
    if not r.fermetures:
        _texte(doc, "Aucune.")
    else:
        _tableau(doc, [("Période", W * 0.28), ("Motif", W * 0.44), ("Concerne", W * 0.28)],
                 [[_date(d) if d == f else f"{_date(d)} au {_date(f)}", lib, qui] for lib, d, f, qui in r.fermetures])

    # --- incidents ---------------------------------------------------------------------------------
    _titre(doc, "Incidents")
    if not r.incidents:
        _texte(doc, "Aucun incident ce mois-ci.")
    else:
        _tableau(doc, [("Depuis", W * 0.17), ("Incident", W * 0.48), ("Où", W * 0.22), ("Résolu", W * 0.13)],
                 [[f"{x['debut']:%d/%m %H:%M}", x["titre"], x["lieu"] or "—",
                   f"{x['fin']:%d/%m %H:%M}" if x["fin"] else "en cours"] for x in r.incidents[:40]])
        if len(r.incidents) > 40:
            _texte(doc, f"… et {len(r.incidents) - 40} autres : voir la page Alertes de QuietHive.")
    return bytes(doc.output())


def _titre(doc, texte: str) -> None:
    if doc.get_y() > doc.h - 40:
        doc.add_page()
    doc.ln(2)
    doc.set_font("grotesk", "B", 11.5)
    doc.set_text_color(*BLEU_NUIT)
    doc.cell(0, 7, texte, new_x="LMARGIN", new_y="NEXT")
    doc.set_draw_color(*MIEL)
    doc.set_line_width(0.6)
    doc.line(doc.l_margin, doc.get_y(), doc.l_margin + 12, doc.get_y())
    doc.set_line_width(0.2)
    doc.ln(2.5)


def _texte(doc, texte: str) -> None:
    doc.set_font("inter", "", 8.5)
    doc.set_text_color(*GRIS)
    doc.multi_cell(0, 4.5, texte, new_x="LMARGIN", new_y="NEXT")
    doc.ln(1)


def _tableau(doc, cols: list[tuple[str, float]], lignes: list[list[str]], alerte_col: int | None = None) -> None:
    doc.set_font("inter", "B", 7.5)
    doc.set_text_color(*GRIS)
    doc.set_fill_color(245, 246, 249)
    for nom, w in cols:
        doc.cell(w, 6, nom.upper(), fill=True)
    doc.ln(6)
    doc.set_font("inter", "", 8.5)
    doc.set_draw_color(*GRIS_CLAIR)
    for ligne in lignes:
        if doc.get_y() > doc.h - 26:
            doc.add_page()
        y0 = doc.get_y()
        hauteur = 5.5
        # hauteur de la ligne : la cellule la plus longue
        for (nom, w), v in zip(cols, ligne):
            n = len(doc.multi_cell(w - 1, 4.4, v, align="L", dry_run=True, output="LINES"))
            hauteur = max(hauteur, n * 4.4 + 1.2)
        x = doc.l_margin
        for k, ((nom, w), v) in enumerate(zip(cols, ligne)):
            doc.set_xy(x, y0 + 0.6)
            doc.set_text_color(*(ORANGE if k == alerte_col and v not in ("—", "") else BLEU_NUIT))
            doc.multi_cell(w - 1, 4.4, v, align="L")
            x += w
        doc.set_y(y0 + hauteur)
        doc.line(doc.l_margin, doc.get_y(), doc.l_margin + sum(w for _, w in cols), doc.get_y())
    doc.ln(2)


def _barres(doc, r: Rapport, W: float) -> None:
    jours = r.ind.par_jour
    h_max = max([j["heures_emission"] for j in jours] + [1])
    pas = 2 if h_max <= 8 else (5 if h_max <= 25 else 10 * (int(h_max / 40) + 1))
    haut_max = -(-h_max // pas) * pas
    x0, y0, hauteur = doc.l_margin + 8, doc.get_y(), 34
    largeur = W - 8
    bw = largeur / len(jours)
    doc.set_font("inter", "", 6.5)
    doc.set_text_color(*GRIS)
    doc.set_draw_color(*GRIS_CLAIR)
    v = 0.0
    while v <= haut_max:
        y = y0 + hauteur - hauteur * v / haut_max
        doc.line(x0, y, x0 + largeur, y)
        doc.set_xy(doc.l_margin - 1, y - 1.6)
        doc.cell(8, 3.2, f"{v:g} h", align="R")
        v += pas
    fermes = {d for _, a, b, _ in r.fermetures for d in _jours_entre(a, b)}
    for k, j in enumerate(jours):
        d = dt.date.fromisoformat(j["jour"])
        x = x0 + k * bw
        if d.weekday() >= 5 or d in fermes:          # week-end, vacances : fond grisé
            doc.set_fill_color(246, 247, 250)
            doc.rect(x, y0, bw, hauteur, "F")
        hb = hauteur * j["heures_emission"] / haut_max
        if hb > 0:
            doc.set_fill_color(*MIEL)
            doc.rect(x + bw * 0.18, y0 + hauteur - hb, bw * 0.64, hb, "F")
        if d.day == 1 or d.day % 5 == 0:
            doc.set_xy(x - 2, y0 + hauteur + 0.8)
            doc.cell(bw + 4, 3, str(d.day), align="C")
    doc.set_y(y0 + hauteur + 5)
    doc.set_font("inter", "", 7)
    doc.cell(0, 3.5, "Fond grisé : week-end, vacances et fermetures.", new_x="LMARGIN", new_y="NEXT")
    doc.ln(1)


def _jours_entre(a: dt.date, b: dt.date):
    d = a
    while d <= b:
        yield d
        d += dt.timedelta(days=1)


def _logo(doc, x: float, y: float, cote: float) -> None:
    """Symbole QuietHive : hexagone miel, ondes et point bleu nuit (dessin vectoriel, d'après le favicon)."""
    import math
    k = cote / 100
    hexa = [(50, 6), (88.1, 28), (88.1, 72), (50, 94), (11.9, 72), (11.9, 28)]
    doc.set_fill_color(*MIEL)
    doc.polygon([(x + px * k, y + py * k) for px, py in hexa], style="F")
    doc.set_draw_color(*BLEU_NUIT)
    doc.set_line_width(8 * k)
    for rayon in (28, 15):
        pts = [(x + (50 + rayon * math.cos(math.radians(a))) * k, y + (60 + rayon * math.sin(math.radians(a))) * k)
               for a in range(225, 316, 5)]
        doc.polyline(pts)
    doc.set_fill_color(*BLEU_NUIT)
    doc.ellipse(x + (50 - 6.5) * k, y + (60 - 6.5) * k, 13 * k, 13 * k, style="F")
    doc.set_line_width(0.2)
