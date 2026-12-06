"""Parité interface / API, et parcours web complet (connexion, CSRF, allumage) sur l'application ASGI."""
import re

import httpx
import pytest

from quiethive.web.app import create_app
from quiethive.web.common import UI_ACTIONS

APP = create_app()
MDP = "Demo-QuietHive-2026"


def _norm(p: str) -> str:
    return re.sub(r"\{[^}]+\}", "{}", p)


def test_chaque_action_de_l_interface_a_son_point_d_api():
    routes = {(m.upper(), _norm(p)) for p, ops in APP.openapi()["paths"].items() for m in ops}
    assert len(UI_ACTIONS) > 40
    manquants = [f"{k} → {v}" for k, v in UI_ACTIONS.items()
                 if (v.split(" ", 1)[0], _norm(v.split(" ", 1)[1])) not in routes]
    assert not manquants, "actions sans équivalent d'API :\n" + "\n".join(manquants)


@pytest.fixture
async def client(demo):
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=APP), base_url="http://quiethive.test",
                                 follow_redirects=True) as c:
        yield c


async def _login(c, tenant, login, pw=MDP):
    """Connexion sur l'adresse de la collectivité (<slug>.quiethive.test) : rien à choisir."""
    c.base_url = f"http://{tenant}.quiethive.test"
    r = await c.get("/connexion")
    csrf = re.search(r'name="csrf" content="([^"]+)"', r.text).group(1)
    r = await c.post("/connexion", data={"csrf": csrf, "login": login, "mot_de_passe": pw})
    return r, re.search(r'name="csrf" content="([^"]+)"', r.text).group(1)


async def test_connexion_refusee_avec_mauvais_mot_de_passe(client):
    r, _ = await _login(client, "beaulieu", "mme.martin", "faux")
    assert "/connexion" in str(r.url) and "incorrect" in r.text


async def test_post_sans_csrf_refuse(client):
    r, _ = await _login(client, "beaulieu", "mme.martin")
    sid = re.search(r'id="salle-([0-9a-f-]{36})"', r.text).group(1)
    r = await client.post(f"/salles/{sid}/allumer", data={"duree_min": "30"}, headers={"HX-Request": "true"})
    assert r.status_code == 403 or "CSRF" in r.text or "jeton" in r.text.lower()


async def test_jeton_api_lecture_seule(client):
    r, csrf = await _login(client, "beaulieu", "mme.martin")
    r = await client.post("/compte/jetons", data={"csrf": csrf, "nom": "t", "portees": ["lecture"]})
    tok = re.search(r'id="jeton">(qh_[^<]+)<', r.text).group(1)
    h = {"Authorization": f"Bearer {tok}"}
    salles = (await client.get("/api/v1/salles", headers=h)).json()
    assert {s["nom"] for s in salles} == {"BCD", "Salle 01"}
    r = await client.post(f"/api/v1/salles/{salles[0]['id']}/allumage", json={"duree_min": 30}, headers=h)
    assert r.status_code == 403


async def test_enseignant_n_accede_pas_a_l_admin(client):
    await _login(client, "valdeloire", "prof.dupont")
    assert (await client.get("/admin/equipements")).status_code == 403


async def test_secret_jamais_renvoye_par_l_api(client):
    r, csrf = await _login(client, "beaulieu", "admin")
    r = await client.post("/compte/jetons", data={"csrf": csrf, "nom": "adm", "portees": ["lecture", "admin"]})
    tok = re.search(r'id="jeton">(qh_[^<]+)<', r.text).group(1)
    eqs = (await client.get("/api/v1/equipements", headers={"Authorization": f"Bearer {tok}"})).text
    assert "labsim-ssh-2026" not in eqs and "labsim-auth-2026" not in eqs and "secret_ref" not in eqs


MODALE = {"HX-Request": "true", "HX-Target": "m-jeton-erreur"}


async def test_formulaire_en_modale_erreur_affichee_dans_la_modale(client):
    """Erreur d'un formulaire de modale : alerte rendue dans la modale (pas de redirection, saisie conservée)."""
    r, csrf = await _login(client, "beaulieu", "mme.martin")
    r = await client.post("/compte/jetons", data={"csrf": csrf, "nom": "", "portees": ["lecture"]}, headers=MODALE)
    assert r.status_code == 200 and "HX-Redirect" not in r.headers
    assert 'class="alert alert-danger' in r.text and "<html" not in r.text


async def test_formulaire_en_modale_secret_affiche_une_fois(client):
    r, csrf = await _login(client, "beaulieu", "mme.martin")
    r = await client.post("/compte/jetons", data={"csrf": csrf, "nom": "modale", "portees": ["lecture"]}, headers=MODALE)
    assert r.headers["HX-Retarget"] == "closest .modal-content" and r.headers["HX-Reswap"] == "outerHTML"
    assert "data-recharger" in r.text and re.search(r'value="qh_[^"]+"', r.text)


async def test_page_de_liste_sans_formulaire_en_bas(client):
    """Les créations passent par des modales ouvertes depuis l'en-tête de la page."""
    r, _ = await _login(client, "beaulieu", "admin")
    r = await client.get("/admin/utilisateurs")
    assert 'data-bs-target="#m-compte"' in r.text and 'id="m-compte"' in r.text
    assert 'hx-target="#m-compte-erreur"' in r.text
