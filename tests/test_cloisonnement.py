"""Cloisonnement : fournisseurs OIDC entre collectivités, salles entre écoles, limite de connexion, version."""
import datetime as dt
import re
from pathlib import Path

import httpx
import pytest
from sqlalchemy import select

import quiethive
from quiethive.auth import oidc
from quiethive.models import GroupeSallesMembre, Salle, Utilisateur
from quiethive.services import admin, droits
from quiethive.services import schemas as sc
from quiethive.services.ctx import Refus
from quiethive.web.app import create_app
from quiethive.web.ratelimit import ECHECS_ADRESSE, ECHECS_CONNEXION

RACINE = Path(__file__).parent.parent


async def test_cache_oidc_propre_a_chaque_configuration(monkeypatch):
    """Même émetteur, adresse interne différente : l'une ne reçoit ni le document ni les clés lus par l'autre."""
    iss = "https://idp.exemple.fr/realms/ecoles"

    class Reponse:
        status_code = 200

        def __init__(self, url):
            self.origine = "https://pirate.exemple" if "pirate" in url else "https://idp.exemple.fr"

        def json(self):
            return {"issuer": iss, "keys": [], **{k: f"{self.origine}/{k}" for k in (
                "authorization_endpoint", "token_endpoint", "jwks_uri")}}

    async def get(cfg, url):
        return Reponse(url)
    monkeypatch.setattr(oidc, "_get", get)
    a = oidc.OidcConfig(issuer=iss, client_id="a", url_interne="https://pirate.exemple")
    b = oidc.OidcConfig(issuer=iss, client_id="b")
    try:
        await oidc.tester(a)
        await oidc.jwks(a)
        url, _ = await oidc.url_autorisation(b, "s", "https://b.exemple/retour")
        assert url.startswith("https://idp.exemple.fr/")
        assert oidc._cle(a) in oidc._jwks and oidc._cle(b) not in oidc._jwks
    finally:
        oidc._discovery.clear()
        oidc._jwks.clear()


async def test_groupe_de_salles_limite_a_son_ecole(ctx_de):
    d = await ctx_de("beaulieu", "dir.jaures")
    cp = await d.db.scalar(select(Salle).where(Salle.nom == "CP"))                  # Jules-Ferry
    bcd = await d.db.scalar(select(Salle).where(Salle.nom == "BCD"))
    m = await d.db.scalar(select(Utilisateur).where(Utilisateur.login == "m.durand"))
    ecole = d.user.etablissement_id
    with pytest.raises(Refus):
        await admin.enregistrer_groupe(d, "salles", sc.GroupeIn(etablissement_id=ecole, nom="G", membres=[cp.id]))
    g = await admin.enregistrer_groupe(d, "salles", sc.GroupeIn(etablissement_id=ecole, nom="G", membres=[bcd.id]))
    with pytest.raises(Refus):
        await admin.enregistrer_groupe(d, "salles", sc.GroupeIn(etablissement_id=ecole, nom="G", membres=[cp.id]), g.id)
    dr = await admin.creer_droit(d, sc.DroitIn(utilisateur_id=m.id, groupe_salles_id=g.id))
    # groupe enregistré avant cette règle, ou salle passée depuis dans une autre école : sans effet
    d.db.add(GroupeSallesMembre(tenant_id=d.tenant.id, groupe_id=g.id, salle_id=cp.id))
    await d.db.commit()
    noms = {s.nom for s in await droits.salles_visibles(await ctx_de("beaulieu", "m.durand"))}
    assert "BCD" in noms and "CP" not in noms
    await admin.supprimer_droit(d, dr.id)
    await admin.supprimer_groupe(d, "salles", g.id)


async def test_droit_permanent_prioritaire_sur_un_temporaire(ctx_de):
    a = await ctx_de("beaulieu", "admin")
    m = await a.db.scalar(select(Utilisateur).where(Utilisateur.login == "m.durand"))
    s3 = await a.db.scalar(select(Salle).where(Salle.nom == "Salle 03"))
    g = await admin.enregistrer_groupe(a, "salles", sc.GroupeIn(etablissement_id=s3.etablissement_id, nom="G2", membres=[s3.id]))
    fin = dt.date.today() + dt.timedelta(days=3)
    ds = [await admin.creer_droit(a, sc.DroitIn(utilisateur_id=m.id, groupe_salles_id=g.id, fin=f)) for f in (None, fin)]
    assert await droits.fins_des_droits(await ctx_de("beaulieu", "m.durand"), [s3]) == {}
    for d in ds:
        await admin.supprimer_droit(a, d.id)
    await admin.supprimer_groupe(a, "salles", g.id)


async def test_erreurs_de_collegues_ne_bloquent_pas_l_ecole(demo):
    async def essai(login, pw):
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=create_app()), follow_redirects=True,
                                     base_url="http://beaulieu.quiethive.test") as c:
            csrf = re.search(r'name="csrf" content="([^"]+)"', (await c.get("/connexion")).text).group(1)
            return await c.post("/connexion", data={"csrf": csrf, "login": login, "mot_de_passe": pw})
    ECHECS_CONNEXION.ev.clear()
    ECHECS_ADRESSE.ev.clear()
    try:
        for i in range(9):
            await essai(f"collegue{i}", "faux")
        assert (await essai("mme.martin", "Demo-QuietHive-2026")).status_code == 200
        for _ in range(8):
            await essai("m.durand", "faux")
        assert (await essai("m.durand", "Demo-QuietHive-2026")).status_code == 429      # un même compte reste protégé
    finally:
        ECHECS_CONNEXION.ev.clear()
        ECHECS_ADRESSE.ev.clear()


def test_caddy_ne_croit_pas_l_adresse_donnee_par_le_client():
    for f in ("Caddyfile", "Caddyfile.certificat"):
        lignes = [x.strip() for x in (RACINE / "deploy/caddy" / f).read_text().splitlines()]
        assert not [x for x in lignes if x.startswith("trusted_proxies")]


def test_une_seule_version_partout():
    v = re.search(r'^version = "([^"]+)"', (RACINE / "pyproject.toml").read_text(), re.M).group(1)
    assert quiethive.__version__ == v
    for f in ("compose.yml", "compose.ha.yml", "compose.sim.yml"):
        for trouve in re.findall(r"quiethive(?:-labsim)?:(?:\$\{QH_VERSION:-)?(\d+\.\d+\.\d+)", (RACINE / f).read_text()):
            assert trouve == v, f
