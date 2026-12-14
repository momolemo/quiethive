"""Affiches QR des salles : QR code avec le logo au centre, en SVG (impression, téléchargement) et en PNG.

L'adresse encodée est courte et en majuscules (`HTTPS://BEAULIEU.EXEMPLE.FR/S/K7P2QX`) : tout tient dans le mode
alphanumérique du QR code, donc moins de modules, une lecture plus sûre en petit et avec un logo au milieu.
La correction d'erreur « H » (30 %) absorbe la zone masquée par le logo (environ 7 % de la surface).
L'adresse ne donne aucun droit : il faut toujours se connecter.
"""
from __future__ import annotations

import io
import math
from functools import lru_cache

import qrcode
from qrcode.constants import ERROR_CORRECT_H

from ..web.site import url_tenant

MARGE = 4                   # zone de silence, en modules (norme)
PART_LOGO = 0.24            # côté du logo / côté du QR code
BLEU_NUIT, MIEL = "#14213D", "#F2A900"


def adresse(slug: str, code: str) -> str:
    return f"{url_tenant(slug)}/S/{code}".upper()


def adresse_lisible(slug: str, code: str) -> str:
    """À imprimer sous le QR code, pour la taper à la main."""
    return f"{url_tenant(slug).split('://', 1)[-1]}/s/{code}"


@lru_cache(maxsize=512)
def _matrice(texte: str) -> tuple[tuple[bool, ...], ...]:
    qr = qrcode.QRCode(error_correction=ERROR_CORRECT_H, border=0)
    qr.add_data(texte)
    qr.make(fit=True)
    m = [list(r) for r in qr.get_matrix()]
    n = len(m)
    # zone du logo : modules effacés (carré centré, un module de marge autour du logo)
    cote = int(round(n * PART_LOGO)) | 1
    debut = (n - cote) // 2 - 1
    for y in range(debut, debut + cote + 2):
        for x in range(debut, debut + cote + 2):
            m[y][x] = False
    return tuple(tuple(r) for r in m)


def _logo_svg(x: float, y: float, cote: float, noir_blanc: bool) -> str:
    """Marque QuietHive (hexagone et ondes), d'après le favicon de la charte."""
    fond, trait = ("#000000", "#FFFFFF") if noir_blanc else (MIEL, BLEU_NUIT)
    return (f'<svg x="{x:g}" y="{y:g}" width="{cote:g}" height="{cote:g}" viewBox="0 0 100 100">'
            f'<polygon points="50,6 88.1,28 88.1,72 50,94 11.9,72 11.9,28" fill="{fond}" stroke="{fond}" '
            f'stroke-width="6" stroke-linejoin="round"/>'
            f'<path d="M30.2 40.2 A28 28 0 0 1 69.8 40.2 M39.4 49.4 A15 15 0 0 1 60.6 49.4" fill="none" '
            f'stroke="{trait}" stroke-width="8" stroke-linecap="round"/>'
            f'<circle cx="50" cy="60" r="6.5" fill="{trait}"/></svg>')


def svg(texte: str, taille_mm: float | None = None, noir_blanc: bool = False, titre: str = "") -> str:
    """QR code vectoriel ; sans taille, il remplit son conteneur (CSS)."""
    m = _matrice(texte)
    n = len(m)
    d = []
    for y, ligne in enumerate(m):
        x = 0
        while x < n:
            if ligne[x]:
                debut = x
                while x < n and ligne[x]:
                    x += 1
                d.append(f"M{debut} {y}h{x - debut}v1h{debut - x}z")
            else:
                x += 1
    couleur = "#000000" if noir_blanc else BLEU_NUIT
    cote = n * PART_LOGO
    pos = (n - cote) / 2
    dim = f' width="{taille_mm:g}mm" height="{taille_mm:g}mm"' if taille_mm else ""
    lib = f'<title>{_esc(titre)}</title>' if titre else ""
    return (f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="{-MARGE} {-MARGE} {n + 2 * MARGE} {n + 2 * MARGE}"'
            f'{dim} shape-rendering="crispEdges" role="img"{" aria-label=" + chr(34) + _esc(titre) + chr(34) if titre else ""}>'
            f'{lib}<rect x="{-MARGE}" y="{-MARGE}" width="{n + 2 * MARGE}" height="{n + 2 * MARGE}" fill="#FFFFFF"/>'
            f'<path fill="{couleur}" d="{"".join(d)}"/>'
            f'<g shape-rendering="geometricPrecision">{_logo_svg(pos, pos, cote, noir_blanc)}</g></svg>')


def png(texte: str, taille_mm: float, dpi: int = 300, noir_blanc: bool = False) -> bytes:
    """QR code en PNG à la taille d'impression demandée (300 ppp par défaut)."""
    from PIL import Image, ImageDraw
    m = _matrice(texte)
    n = len(m)
    total = n + 2 * MARGE
    px = max(total * 2, int(round(taille_mm / 25.4 * dpi)))
    module = px / total
    img = Image.new("RGB", (px, px), "white")
    dr = ImageDraw.Draw(img)
    couleur = (0, 0, 0) if noir_blanc else _rgb(BLEU_NUIT)
    for y, ligne in enumerate(m):
        for x, v in enumerate(ligne):
            if v:
                x0, y0 = (x + MARGE) * module, (y + MARGE) * module
                dr.rectangle([round(x0), round(y0), round(x0 + module) - 1, round(y0 + module) - 1], fill=couleur)
    cote = n * PART_LOGO * module
    logo = _logo_png(int(round(cote)), noir_blanc)
    pos = int(round((px - logo.width) / 2))
    img.paste(logo, (pos, pos), logo)
    buf = io.BytesIO()
    img.save(buf, "PNG", dpi=(dpi, dpi), optimize=True)
    return buf.getvalue()


def _logo_png(cote: int, noir_blanc: bool):
    """Même dessin que _logo_svg, suréchantillonné 4× puis réduit (bords lissés)."""
    from PIL import Image, ImageDraw
    k = 4 * max(cote, 8) / 100
    img = Image.new("RGBA", (int(100 * k), int(100 * k)), (0, 0, 0, 0))
    dr = ImageDraw.Draw(img)
    fond, trait = ((0, 0, 0), (255, 255, 255)) if noir_blanc else (_rgb(MIEL), _rgb(BLEU_NUIT))
    hexa = [(50, 6), (88.1, 28), (88.1, 72), (50, 94), (11.9, 72), (11.9, 28)]
    dr.polygon([(x * k, y * k) for x, y in hexa], fill=fond)
    dr.line([(x * k, y * k) for x, y in hexa + hexa[:1]], fill=fond, width=int(6 * k), joint="curve")
    for r in (28, 15):          # ondes : arcs de 225° à 315° autour de (50, 60), bouts arrondis
        boite = [(50 - r) * k, (60 - r) * k, (50 + r) * k, (60 + r) * k]
        dr.arc(boite, 225, 315, fill=trait, width=int(8 * k))
        for a in (225, 315):
            cx, cy = 50 + r * math.cos(math.radians(a)), 60 + r * math.sin(math.radians(a))
            dr.ellipse([(cx - 4) * k, (cy - 4) * k, (cx + 4) * k, (cy + 4) * k], fill=trait)
    dr.ellipse([(50 - 6.5) * k, (60 - 6.5) * k, (50 + 6.5) * k, (60 + 6.5) * k], fill=trait)
    return img.resize((cote, cote), Image.LANCZOS)


def _rgb(h: str) -> tuple[int, int, int]:
    return int(h[1:3], 16), int(h[3:5], 16), int(h[5:7], 16)


def _esc(s: str) -> str:
    return s.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;").replace('"', "&quot;")
