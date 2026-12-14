"""Parcourt toutes les pages accessibles depuis les menus, pour chaque rôle : aucune erreur de rendu."""
import re
from html.parser import HTMLParser

import httpx
import pyotp
import pytest

from quiethive.web.app import create_app

APP = create_app()
MDP = "Demo-QuietHive-2026"
EXCLUS = ("/deconnexion", "/api/", "/static/", "format=csv", ".csv", ".xlsx", "/yaml", "?theme=")


class Liens(HTMLParser):
    def __init__(self):
        super().__init__()
        self.liens: set[str] = set()

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        for k in ("href", "hx-get"):
            v = a.get(k)
            if v and v.startswith("/") and not v.startswith(EXCLUS) and not any(x in v for x in EXCLUS):
                self.liens.add(v.split("#")[0])


async def _parcourir(c, depart: str, limite: int = 120) -> dict[str, int]:
    vus, a_voir = {}, [depart]
    while a_voir and len(vus) < limite:
        url = a_voir.pop()
        if url in vus:
            continue
        r = await c.get(url, headers={"HX-Request": "true"} if "/salles/" in url and url.endswith(("allumer", "planifier")) else {})
        vus[url] = r.status_code
        assert r.status_code < 500, f"{url} → {r.status_code}"
        assert "Traceback" not in r.text and "UndefinedError" not in r.text, url
        if r.headers.get("content-type", "").startswith("text/html"):
            p = Liens()
            p.feed(r.text)
            a_voir.extend(sorted(p.liens - vus.keys()))
    return vus


async def _client(hote: str):
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=APP), base_url=f"http://{hote}", follow_redirects=True)


async def _login(c, login):
    r = await c.get("/connexion")
    csrf = re.search(r'name="csrf" content="([^"]+)"', r.text).group(1)
    return await c.post("/connexion", data={"csrf": csrf, "login": login, "mot_de_passe": MDP})


@pytest.mark.parametrize("hote,login,minimum", [
    ("beaulieu.quiethive.test", "admin", 40),
    ("beaulieu.quiethive.test", "dir.jaures", 8),
    ("beaulieu.quiethive.test", "mme.martin", 3),
    ("valdeloire.quiethive.test", "prof.dupont", 3),
])
async def test_pages_par_role(demo, hote, login, minimum):
    async with await _client(hote) as c:
        await _login(c, login)
        vus = await _parcourir(c, "/")
        ok = [u for u, s in vus.items() if s == 200]
        print(login, len(vus), "pages,", len(ok), "en 200")
        assert len(ok) >= minimum, vus


async def test_pages_plateforme(demo):
    async with await _client("admin.quiethive.test") as c:
        r = await _login(c, "operateur")
        if "/connexion/totp/activer" in str(r.url):
            secret = re.search(r'user-select-all">([A-Z2-7]+)<', r.text).group(1)
            csrf = re.search(r'name="csrf" content="([^"]+)"', r.text).group(1)
            r = await c.post("/connexion/totp/activer", data={"csrf": csrf, "code": pyotp.TOTP(secret).now()})
        else:
            pytest.skip("TOTP déjà activé pour operateur dans cette base")
        vus = await _parcourir(c, "/plateforme")
        assert sum(1 for s in vus.values() if s == 200) >= 5, vus
        # entrer dans une collectivité depuis l'adresse d'administration
        r = await c.get("/plateforme")
        csrf = re.search(r'name="csrf" content="([^"]+)"', r.text).group(1)
        tid = re.search(r'/plateforme/tenants/([0-9a-f-]{36})/entrer', r.text).group(1)
        r = await c.post(f"/plateforme/tenants/{tid}/entrer", data={"csrf": csrf})
        assert r.status_code == 200 and "admin plateforme" in r.text
        vus = await _parcourir(c, "/admin", limite=40)
        assert sum(1 for s in vus.values() if s == 200) >= 10, vus
