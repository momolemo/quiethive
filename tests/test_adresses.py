"""Une adresse par collectivité : rien à choisir à la connexion, aucune fuite de la liste des clients."""
import re

import httpx
import pytest

from quiethive.services import schemas as sc
from quiethive.web.app import create_app

APP = create_app()
MDP = "Demo-QuietHive-2026"


@pytest.fixture
async def c(demo):
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=APP), base_url="http://quiethive.test",
                                 follow_redirects=True) as c:
        yield c


async def _login(c, hote, login, pw=MDP):
    c.base_url = f"http://{hote}"
    r = await c.get("/connexion")
    csrf = re.search(r'name="csrf" content="([^"]+)"', r.text).group(1)
    return await c.post("/connexion", data={"csrf": csrf, "login": login, "mot_de_passe": pw})


async def test_adresse_nue_neutre_sans_liste_de_clients(c):
    for url in ("http://quiethive.test/", "http://10.0.0.1/"):
        r = await c.get(url)
        assert r.status_code == 200
        assert "Beaulieu" not in r.text and "Val" not in r.text and "<select" not in r.text
    assert (await c.get("http://quiethive.test/connexion")).status_code == 404
    assert (await c.get("http://quiethive.test/api/v1/salles")).status_code == 404


async def test_page_de_connexion_de_la_collectivite(c):
    r = await c.get("http://beaulieu.quiethive.test/connexion")
    assert r.status_code == 200 and "Beaulieu" in r.text
    assert "Val" not in r.text and "<select" not in r.text and "plateforme" not in r.text.lower()


async def test_sous_domaine_inconnu_ou_reserve(c):
    assert (await c.get("http://inconnue.quiethive.test/connexion")).status_code == 404
    assert (await c.get("http://www.quiethive.test/connexion")).status_code == 404
    with pytest.raises(ValueError):
        sc.TenantIn(slug="admin", nom="Essai")


async def test_connexion_par_l_adresse(c):
    r = await _login(c, "beaulieu.quiethive.test", "mme.martin")
    assert "Mes salles" in r.text and "Salle 01" in r.text
    # le même identifiant n'existe pas dans l'autre collectivité
    r = await _login(c, "valdeloire.quiethive.test", "mme.martin")
    assert "/connexion" in str(r.url) and "incorrect" in r.text


async def test_session_liee_a_son_adresse(c):
    await _login(c, "beaulieu.quiethive.test", "admin")
    cookie = c.cookies.get("qh_session", domain="beaulieu.quiethive.test")
    autre = await c.get("http://valdeloire.quiethive.test/admin", headers={"Cookie": f"qh_session={cookie}"},
                        follow_redirects=False)
    assert autre.status_code == 303 and autre.headers["location"].startswith("/connexion")
    plateforme = await c.get("http://admin.quiethive.test/plateforme", headers={"Cookie": f"qh_session={cookie}"},
                             follow_redirects=False)
    assert plateforme.status_code == 303


async def test_jeton_valable_sur_sa_seule_adresse(c):
    r = await _login(c, "beaulieu.quiethive.test", "mme.martin")
    csrf = re.search(r'name="csrf" content="([^"]+)"', r.text).group(1)
    r = await c.post("/compte/jetons", data={"csrf": csrf, "nom": "t", "portees": ["lecture"]})
    h = {"Authorization": "Bearer " + re.search(r'id="jeton">(qh_[^<]+)<', r.text).group(1)}
    assert (await c.get("http://beaulieu.quiethive.test/api/v1/salles", headers=h)).status_code == 200
    assert (await c.get("http://valdeloire.quiethive.test/api/v1/salles", headers=h)).status_code == 401


async def test_administration_de_la_plateforme(c):
    r = await c.get("http://admin.quiethive.test/connexion")
    assert "Administration de la plateforme" in r.text
    r = await _login(c, "admin.quiethive.test", "operateur")
    assert "/connexion/totp/activer" in str(r.url)          # TOTP imposé
    assert (await c.get("http://beaulieu.quiethive.test/plateforme")).status_code == 404


async def test_certificats_a_la_demande(c):
    async def ask(d):
        return (await c.get("http://web:8000/_tls/ask", params={"domain": d})).status_code
    assert await ask("beaulieu.quiethive.test") == 200
    assert await ask("admin.quiethive.test") == 200
    assert await ask("quiethive.test") == 200
    assert await ask("inconnue.quiethive.test") == 404
    assert await ask("a.b.quiethive.test") == 404
    assert await ask("exemple.org") == 404


async def test_retour_oidc_n_est_pas_un_fournisseur(c):
    r = await c.get("http://beaulieu.quiethive.test/connexion/oidc/retour?code=x&state=y")
    assert "/connexion" in str(r.url) and "expir" in r.text
