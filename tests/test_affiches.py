"""Affiches QR des salles : adresse courte, retour à la salle après la connexion, page de la salle seule,
« rester connecté sur cet appareil », déconnexion partout, impression et téléchargements."""
import datetime as dt
import re

import httpx
import pytest
from sqlalchemy import select

from quiethive import db as dbm
from quiethive.auth import base as ab
from quiethive.models import Salle, Tenant, WebSession
from quiethive.services import admin, affiches
from quiethive.services import schemas as sc
from quiethive.services.ctx import Ctx, Refus
from quiethive.services.temps import to_utc
from quiethive.web.app import create_app
from quiethive.web.ui.auth import suite_sure

APP = create_app()
MDP = "Demo-QuietHive-2026"
BL = "http://beaulieu.quiethive.test"


def _client():
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=APP), base_url=BL)


async def _csrf(c, url="/connexion"):
    r = await c.get(url, follow_redirects=True)
    return re.search(r'name="csrf" content="([^"]+)"', r.text).group(1), r


async def _salle(nom="BCD"):
    async with dbm.session() as s:
        t = await s.scalar(select(Tenant).where(Tenant.slug == "beaulieu"))
    async with dbm.session(t.id) as s:
        return await s.scalar(select(Salle).where(Salle.nom == nom)), t


def test_qr_code_avec_logo():
    url = affiches.adresse("beaulieu", "K7P2QX")
    assert url == "HTTP://BEAULIEU.QUIETHIVE.TEST/S/K7P2QX"         # majuscules : mode alphanumérique, QR plus petit
    m = affiches._matrice(url)
    n = len(m)
    assert n <= 37                                                    # version 5 au plus
    c = n // 2
    assert not any(m[y][x] for y in range(c - 2, c + 3) for x in range(c - 2, c + 3))   # place du logo
    svg = affiches.svg(url, 70, titre="QR code de BCD")
    assert 'width="70mm"' in svg and "<polygon" in svg and "QR code de BCD" in svg and "#F2A900" in svg
    assert "#F2A900" not in affiches.svg(url, noir_blanc=True)
    png = affiches.png(url, 40)
    assert png[:8] == b"\x89PNG\r\n\x1a\n"
    from PIL import Image
    import io
    im = Image.open(io.BytesIO(png))
    assert abs(im.width - 472) <= 2                                   # 4 cm à 300 ppp


def test_retour_apres_connexion_seulement_vers_l_application():
    assert suite_sure("/s/K7P2QX") == "/s/K7P2QX"
    assert suite_sure("/admin/journal?categorie=etat") == "/admin/journal?categorie=etat"
    for mauvais in ("//exemple.org", "https://exemple.org", "/\\exemple.org", "exemple.org", "/connexion",
                    "/api/v1/moi", "/a\r\nSet-Cookie: x", ""):
        assert suite_sure(mauvais) is None


async def test_scan_connexion_puis_salle(demo, monkeypatch):
    t = to_utc(dt.date(2027, 1, 12), dt.time(9))                  # mardi de classe, plage ouverte
    monkeypatch.setattr(Ctx, "now", property(lambda self: self.horloge or t))
    s, _ = await _salle()
    async with _client() as c:
        r = await c.get(f"/S/{s.code}")
        assert r.status_code == 303 and r.headers["location"] == f"/connexion?suite=/S/{s.code}"
        csrf, r = await _csrf(c, r.headers["location"])
        r = await c.post("/connexion", data={"csrf": csrf, "login": "mme.martin", "mot_de_passe": MDP})
        assert r.headers["location"] == f"/S/{s.code}"
        r = await c.get(r.headers["location"])
        assert r.headers["location"] == f"/salle/{s.id}"
        r = await c.get(f"/salle/{s.id}")
        assert "Allumer pour" in r.text and r.text.count('hx-post="/salles/') >= 2      # les durées, sans fenêtre
        # une action faite depuis cette page renvoie la carte de la page (durées en ligne)
        r = await c.get(f"/salles/{s.id}/carte", headers={"HX-Request": "true", "HX-Current-URL": f"{BL}/salle/{s.id}"})
        assert "carte-seule" in r.text
        r = await c.get(f"/salles/{s.id}/carte", headers={"HX-Request": "true", "HX-Current-URL": f"{BL}/"})
        assert "carte-seule" not in r.text
        r = await c.get("/s/ZZZZZZ")
        assert r.status_code == 404 and "aucune salle" in r.text


async def test_salle_sans_droit(demo):
    s, _ = await _salle("Salle 01")
    async with _client() as c:
        csrf, _ = await _csrf(c)
        await c.post("/connexion", data={"csrf": csrf, "login": "m.durand", "mot_de_passe": MDP})
        r = await c.get(f"/salle/{s.id}")
        assert r.status_code == 403 and "pas de droit sur la salle Salle 01" in r.text


async def test_rester_connecte_sur_cet_appareil(ctx_de):
    async with _client() as c:
        csrf, r = await _csrf(c)
        assert 'name="souvenir"' in r.text and "30 jours" in r.text
        r = await c.post("/connexion", data={"csrf": csrf, "login": "mme.martin", "mot_de_passe": MDP, "souvenir": "1"})
        assert "Max-Age=2592000" in r.headers["set-cookie"]
        tok = c.cookies.get("qh_session")
    async with dbm.session() as s:
        ws = await s.get(WebSession, ab.sha256(tok))
        assert ws.expire_at and ws.expire_at - dt.datetime.now(dt.UTC) > dt.timedelta(days=29)
        ws.last_seen = dt.datetime.now(dt.UTC) - dt.timedelta(days=3)    # trois jours sans venir : toujours valable
        await s.commit()
        assert await ab.lire_session(s, tok) is not None

    # la collectivité réduit la durée : les appareils mémorisés suivent ; à 0, la case disparaît
    adm = await ctx_de("beaulieu", "admin")
    await admin.parametres(adm, sc.TenantParams(session_appareil_j=0))
    async with dbm.session() as s:
        assert await ab.lire_session(s, tok) is None
    async with _client() as c:
        csrf, r = await _csrf(c)
        assert 'name="souvenir"' not in r.text
        r = await c.post("/connexion", data={"csrf": csrf, "login": "mme.martin", "mot_de_passe": MDP, "souvenir": "1"})
        assert "Max-Age=43200" in r.headers["set-cookie"]
    await admin.parametres(adm, sc.TenantParams(session_appareil_j=30))


async def test_se_deconnecter_partout(demo):
    async with _client() as c1, _client() as c2:
        for c in (c1, c2):
            csrf, _ = await _csrf(c)
            await c.post("/connexion", data={"csrf": csrf, "login": "m.durand", "mot_de_passe": MDP})
        csrf, r = await _csrf(c1, "/compte")
        assert int(re.search(r"(\d+) sessions ouvertes", r.text).group(1)) >= 2
        await c1.post("/compte/sessions/fermer", data={"csrf": csrf})
        r = await c2.get("/compte")
        assert r.status_code == 303 and r.headers["location"].startswith("/connexion")


async def test_affiches_et_renouvellement(ctx_de):
    d = await ctx_de("beaulieu", "dir.jaures")
    s = await d.db.scalar(select(Salle).where(Salle.nom == "BCD"))
    ancien = s.code
    async with _client() as c:
        csrf, _ = await _csrf(c)
        await c.post("/connexion", data={"csrf": csrf, "login": "dir.jaures", "mot_de_passe": MDP})
        r = await c.get("/admin/affiches", params={"taille": "4", "mise": "planche"})
        assert r.status_code == 200 and "BCD" in r.text and 'width="40mm"' in r.text and "Jules-Ferry" not in r.text
        r = await c.get("/admin/affiches", params=[("salles", str(s.id)), ("taille", "99")])
        assert r.text.count("<section class=\"feuille affiche") == 1 and 'width="150mm"' in r.text   # taille bornée
        r = await c.get(f"/admin/salles/{s.id}/qr.png", params={"taille": "5", "couleur": "nb"})
        assert r.headers["content-type"] == "image/png" and "qr-ecole-elementaire" in r.headers["content-disposition"]
    s = await admin.renouveler_code(d, s.id)
    assert s.code != ancien
    autre = await ctx_de("beaulieu", "dir.jaures")
    cp = await autre.db.scalar(select(Salle).where(Salle.nom == "CP"))
    with pytest.raises(Refus):                                         # pas son école
        await admin.renouveler_code(autre, cp.id)
