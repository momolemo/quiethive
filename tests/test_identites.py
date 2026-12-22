"""Comptes retirés de l'annuaire (sessions et jetons) ; identité SSH des switchs."""
import datetime as dt
import re
import socket
import threading

import httpx
import ldap3
import paramiko
import pytest
from sqlalchemy import delete, select

from quiethive import db as dbm
from quiethive.auth import confirmation, ldap
from quiethive.auth import base as ab
from quiethive.auth.login import RoleRetire, upsert
from quiethive.drivers.base import DriverError, IdentiteChangee, empreinte
from quiethive.drivers.ssh import SshParams, SshSecret, detect_type, lire_cle
from quiethive.models import Alerte, AuthProvider, Equipement, JetonApi, Journal, Utilisateur, WebSession, now_utc
from quiethive.services import admin
from quiethive.services import schemas as sc
from quiethive.services.ctx import Conflit, Refus
from quiethive.web.app import create_app
from quiethive.worker import reconcile as rec

APP = create_app()
GROUPE = "cn=profs,dc=ecoles,dc=test"
CFG = {"url": "ldaps://annuaire.exemple.fr", "base_dn": "dc=ecoles,dc=test", "bind_dn": "cn=svc,dc=ecoles,dc=test"}


# ---------------------------------------------------------------------------
# Annuaire
# ---------------------------------------------------------------------------
@pytest.fixture
async def compte(demo, monkeypatch):
    """Fabrique : compte d'annuaire connecté, avec une session mémorisée et un jeton. `reponse` : ce que dit le LDAP."""
    t = demo["beaulieu"]
    etat = {"reponse": None, "appels": 0}
    pids = []

    async def retrouver(cfg, pw, external_id, groupes):
        etat["appels"] += 1
        if isinstance(etat["reponse"], Exception):
            raise etat["reponse"]
        return etat["reponse"]
    monkeypatch.setattr(ldap, "retrouver", retrouver)
    confirmation._pauses.clear()

    async def fab(type_: str, vu_il_y_a: dt.timedelta, role="directeur"):
        async with dbm.session(t.id) as s:
            p = AuthProvider(tenant_id=t.id, type=type_, nom=f"Annuaire {type_}", slug=f"t-{type_}", config=CFG,
                             role_map=[{"valeur": GROUPE, "role": role}])
            s.add(p)
            await s.flush()
            u = await upsert(s, t, p, {"external_id": "x-1", "login": "c.fontaine", "groupes": [GROUPE]})
            u.annuaire_ok_at = now_utc() - vu_il_y_a
            full, prefixe, h = ab.nouveau_jeton()
            s.add(JetonApi(tenant_id=t.id, utilisateur_id=u.id, nom="script", prefixe=prefixe, hash=h, portees=["lecture"]))
            from quiethive.models import JetonIndex
            s.add(JetonIndex(prefixe=prefixe, tenant_id=t.id))
            await s.commit()
            tok, _ = await ab.creer_session(s, tenant_id=t.id, utilisateur_id=u.id,
                                            expire_at=now_utc() + dt.timedelta(days=30))
            pids.append(p.id)
            etat.update(uid=u.id, session=tok, jeton=full, ident=ldap.Identite("x-1", "c.fontaine", groupes=[GROUPE]))
            etat["reponse"] = etat["ident"]
        return etat
    yield fab
    async with dbm.session(t.id) as s:
        for pid in pids:
            await s.execute(delete(Utilisateur).where(Utilisateur.provider_id == pid))
            await s.execute(delete(AuthProvider).where(AuthProvider.id == pid))
        await s.commit()


async def _page(etat, chemin="/compte", **kw):
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=APP), base_url="http://beaulieu.quiethive.test",
                                 cookies={ab.COOKIE: etat["session"]}, **kw) as c:
        return await c.get(chemin)


async def _api(etat):
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=APP), base_url="http://beaulieu.quiethive.test") as c:
        return await c.get("/api/v1/salles", headers={"Authorization": f"Bearer {etat['jeton']}"})


async def _vieillir(demo, etat, **champs):
    async with dbm.session(demo["beaulieu"].id) as s:
        u = await s.get(Utilisateur, etat["uid"])
        for k, v in champs.items():
            setattr(u, k, v)
        await s.commit()


async def test_compte_supprime_de_l_annuaire_ldap(compte, demo):
    e = await compte("ldap", dt.timedelta(hours=2))
    assert (await _page(e)).status_code == 200 and e["appels"] == 1
    assert (await _page(e)).status_code == 200 and (await _api(e)).status_code == 200
    assert e["appels"] == 1                                     # une vérification par heure, pas par clic
    e["reponse"] = None                                         # supprimé ou désactivé dans l'annuaire
    await _vieillir(demo, e, annuaire_ok_at=now_utc() - dt.timedelta(hours=2))
    r = await _page(e, "/compte?x=1")
    assert r.status_code == 303 and r.headers["location"] == "/connexion?erreur=annuaire&suite=/compte%3Fx%3D1"
    r = await _page(e, "/connexion?erreur=annuaire&suite=/compte")      # pas de boucle : la session est fermée
    assert r.status_code == 200 and "ne reconnaît plus votre compte" in r.text
    r = await _api(e)
    assert r.status_code == 401 and "suspendu" in r.json()["detail"]
    async with dbm.session(demo["beaulieu"].id) as s:
        assert not (await s.scalars(select(WebSession).where(WebSession.utilisateur_id == e["uid"]))).all()
        assert len((await s.scalars(select(Journal).where(Journal.action == "acces_suspendu",
                                                          Journal.utilisateur_id == e["uid"]))).all()) == 1
    # réactivé dans l'annuaire : le jeton repart au contrôle suivant
    e["reponse"] = e["ident"]
    await _vieillir(demo, e, annuaire_refus_at=now_utc() - dt.timedelta(hours=2))
    assert (await _api(e)).status_code == 200


async def test_role_retire_ou_change_dans_l_annuaire(compte, demo):
    e = await compte("ldap", dt.timedelta(hours=2), role="admin")
    p = {"valeur": "cn=autres", "role": "enseignant"}
    async with dbm.session(demo["beaulieu"].id) as s:
        u = await s.get(Utilisateur, e["uid"])
        prov = await s.get(AuthProvider, u.provider_id)
        prov.role_map = [*prov.role_map, p]
        await s.commit()
    e["reponse"] = ldap.Identite("x-1", "c.fontaine", groupes=["cn=autres"])
    assert (await _page(e, "/admin/jetons")).status_code == 403       # ancien admin : rétrogradé dès ce clic
    e["reponse"] = ldap.Identite("x-1", "c.fontaine", groupes=[])
    await _vieillir(demo, e, annuaire_ok_at=now_utc() - dt.timedelta(hours=2))
    assert (await _page(e)).status_code == 303


async def test_annuaire_en_panne_ne_coupe_personne_tout_de_suite(compte, demo):
    e = await compte("ldap", dt.timedelta(days=6))
    e["reponse"] = ldap.LdapError("annuaire injoignable")
    assert (await _page(e)).status_code == 200 and (await _page(e)).status_code == 200
    assert e["appels"] == 1                                     # en pause : les clics n'attendent pas l'annuaire
    await _vieillir(demo, e, annuaire_ok_at=now_utc() - dt.timedelta(days=8))
    assert (await _page(e)).headers["location"].startswith("/connexion?erreur=confirmation")
    assert (await _api(e)).status_code == 200


async def test_compte_oidc_a_reconfirmer(compte, demo):
    e = await compte("oidc", dt.timedelta(days=6))
    assert (await _page(e)).status_code == 200
    await _vieillir(demo, e, annuaire_ok_at=now_utc() - dt.timedelta(days=8))
    r = await _page(e, headers={"HX-Request": "true"})
    assert r.headers["HX-Redirect"] == "/connexion?erreur=confirmation"
    assert (await _api(e)).status_code == 200
    await _vieillir(demo, e, annuaire_ok_at=now_utc() - dt.timedelta(days=31))
    r = await _api(e)
    assert r.status_code == 401 and "se reconnecter" in r.json()["detail"]
    assert e["appels"] == 0


async def test_connexion_sans_role_ferme_les_autres_acces(compte, demo):
    e = await compte("oidc", dt.timedelta(days=1))
    t = demo["beaulieu"]
    from quiethive.web.ui.auth import _role_retire
    async with dbm.session(t.id) as s:
        u = await s.get(Utilisateur, e["uid"])
        p = await s.get(AuthProvider, u.provider_id)
        with pytest.raises(RoleRetire) as ex:
            await upsert(s, t, p, {"external_id": "x-1", "login": "c.fontaine", "groupes": []})
        await s.rollback()
        await _role_retire(s, t, ex.value)
    assert (await _page(e)).status_code == 303 and (await _api(e)).status_code == 401
    async with dbm.session(t.id) as s:          # un rôle rendu, puis une connexion : tout repart
        p = await s.scalar(select(AuthProvider).where(AuthProvider.slug == "t-oidc"))
        await upsert(s, t, p, {"external_id": "x-1", "login": "c.fontaine", "groupes": [GROUPE]})
        await s.commit()
    assert (await _api(e)).status_code == 200


async def test_comptes_locaux_et_clients_oidc_non_concernes():
    local, client = AuthProvider(type="local"), AuthProvider(type="oidc")
    assert Utilisateur(provider=local, external_id="admin").confirme(7)
    assert Utilisateur(provider=client, external_id="client:supervision").confirme(7)
    assert not Utilisateur(provider=client, external_id="abc").confirme(7)


GUID = "{12345678-1234-5678-9abc-123456789abc}"


@pytest.fixture
def ad(monkeypatch):
    """Active Directory simulé par ldap3 (schéma réel hors ligne)."""
    srv = ldap3.Server("ad", get_info=ldap3.OFFLINE_AD_2012_R2)
    base = ldap3.Connection(srv, user=CFG["bind_dn"], password="svc", client_strategy=ldap3.MOCK_SYNC)
    base.strategy.add_entry(CFG["bind_dn"], {"userPassword": "svc", "sn": "svc"})
    monkeypatch.setattr(ldap, "_servers", lambda cfg: [srv])

    def connexion(*a, auto_bind, **kw):         # la simulation ignore auto_bind
        c = ldap3.Connection(*a, client_strategy=ldap3.MOCK_SYNC, **kw)
        assert c.bind()
        return c
    monkeypatch.setattr(ldap, "Connection", connexion)

    def personne(**kw):
        import uuid
        base.strategy.add_entry("cn=claire,dc=ecoles,dc=test", {
            "objectClass": ["user"], "sAMAccountName": "c.fontaine", "displayName": "Claire", "memberOf": [GROUPE],
            "objectGUID": uuid.UUID(GUID).bytes_le, "userAccountControl": "512", **kw})
    return personne


@pytest.mark.parametrize("etat,attendu", [
    ({}, True), ({"userAccountControl": "514"}, False), ({"accountExpires": "0"}, True),
    ({"accountExpires": "9223372036854775807"}, True), ({"accountExpires": "130000000000000000"}, False),
])
async def test_retrouver_un_compte_active_directory(ad, etat, attendu):
    ad(**etat)
    cfg = {**CFG, "groupes": "memberof"}
    ident = await ldap.retrouver(cfg, "svc", GUID, [GROUPE])
    assert (ident is not None) is attendu
    if ident:
        assert ident.external_id == GUID and ident.login == "c.fontaine" and ident.groupes == [GROUPE]
    assert await ldap.retrouver(cfg, "svc", GUID.replace("1234567", "7654321", 1), [GROUPE]) is None


async def test_recherche_ldap_en_echec_n_est_pas_un_refus(monkeypatch):
    class Srv:
        schema = None

    class Conn:
        entries, result = [], {"result": 51, "description": "busy"}

        def __init__(self, *a, **k):
            pass

        def search(self, *a, **k):
            return False

        def unbind(self):
            pass
    monkeypatch.setattr(ldap, "_servers", lambda cfg: [Srv()])
    monkeypatch.setattr(ldap, "Connection", Conn)
    with pytest.raises(ldap.LdapError):
        await ldap.retrouver(CFG, "svc", GUID, [])
    Conn.result = {"result": 0, "description": "success"}
    assert await ldap.retrouver(CFG, "svc", GUID, []) is None


# ---------------------------------------------------------------------------
# Identité SSH
# ---------------------------------------------------------------------------
class FauxSwitch:
    """Serveur SSH qui refuse tout le monde et note les mots de passe reçus."""

    def __init__(self):
        self.cle = paramiko.ECDSAKey.generate()
        self.recus: list[str] = []
        self.sock = socket.create_server(("127.0.0.1", 0))
        self.port = self.sock.getsockname()[1]
        threading.Thread(target=self._servir, daemon=True).start()

    def _servir(self):
        recus = self.recus

        class S(paramiko.ServerInterface):
            def check_auth_password(self, username, password):
                recus.append(password)
                return paramiko.AUTH_FAILED

            def get_allowed_auths(self, username):
                return "password"
        while True:
            try:
                c, _ = self.sock.accept()
            except OSError:
                return
            t = paramiko.Transport(c)
            t.add_server_key(self.cle)
            try:
                t.start_server(server=S())
            except Exception:
                pass


@pytest.fixture
def faux():
    f = FauxSwitch()
    yield f
    f.sock.close()


def test_mot_de_passe_jamais_envoye_a_une_autre_machine(faux):
    p, sec = SshParams(port_tcp=faux.port, timeout_s=5), SshSecret(utilisateur="qh", mot_de_passe="secret-du-switch")
    cle = lire_cle("127.0.0.1", p)
    assert re.fullmatch(r"SHA256:[\w+/]{43}", empreinte(cle)) and not faux.recus
    with pytest.raises(DriverError, match="authentification SSH refusée"):
        detect_type("127.0.0.1", p, sec, cle)
    assert faux.recus == ["secret-du-switch"]
    faux.recus.clear()
    faux.cle = paramiko.RSAKey.generate(2048)           # autre machine à la même adresse (et autre type de clé)
    with pytest.raises(IdentiteChangee) as ex:
        detect_type("127.0.0.1", p, sec, cle)
    assert ex.value.cle == lire_cle("127.0.0.1", p) and "mot de passe non envoyé" in str(ex.value)
    assert faux.recus == []


async def test_identite_retenue_puis_changee_puis_acceptee(faux, demo, ctx_de, monkeypatch):
    t = demo["beaulieu"]
    a = await ctx_de("beaulieu", "admin")
    prof = (await admin.profils(a))[0]
    d = sc.EquipementIn(nom="SW-IDENTITE", ip="127.0.0.1", methode="ssh", profil_id=prof.id,
                        params={"port_tcp": faux.port, "timeout_s": 5})
    e = await admin.creer_equipement(a, d)
    b = await admin.creer_borne(a, sc.BorneIn(libelle="AP-IDENTITE", switch_id=e.id, port="1"))

    async def secret(_):
        return {"utilisateur": "qh", "mot_de_passe": "secret-du-switch"}
    monkeypatch.setattr(rec, "secret_for", secret)

    async def passe():
        await rec.Pass(t, 5).equipement(e.id)
        async with dbm.session(t.id) as s:
            return await s.get(Equipement, e.id), {x.cle.split(":")[0] for x in (await s.scalars(select(Alerte).where(
                Alerte.equipement_id == e.id, Alerte.ouverte.is_(True)))).all()}
    try:
        eq, al = await passe()
        connue = eq.cle_ssh
        assert connue and al == {"erreur"} and faux.recus           # retenue même si le mot de passe est faux
        faux.cle = paramiko.ECDSAKey.generate()
        faux.recus.clear()
        eq, al = await passe()
        assert eq.cle_ssh == connue and eq.cle_ssh_refusee and al == {"identite"} and not faux.recus
        vue = empreinte(eq.cle_ssh_refusee)
        await a.db.refresh(e)
        with pytest.raises(Conflit):
            await admin.accepter_identite(a, e.id, "SHA256:autre")
        with pytest.raises(Refus):
            await admin.accepter_identite(await ctx_de("beaulieu", "dir.jaures"), e.id, vue)
        await admin.accepter_identite(a, e.id, vue)
        eq, _ = await passe()
        assert empreinte(eq.cle_ssh) == vue and not eq.cle_ssh_refusee and faux.recus
        await a.db.refresh(e)
        await admin.modifier_equipement(a, e.id, d.model_copy(update={"nom": "SW-ID"}))
        assert e.cle_ssh                                            # simple renommage : identité gardée
        await admin.modifier_equipement(a, e.id, d.model_copy(update={"ip": "127.0.0.2"}))
        assert not e.cle_ssh                                        # autre adresse : autre machine
    finally:
        await admin.supprimer_borne(a, b.id)
        await a.db.execute(delete(Alerte).where(Alerte.equipement_id == e.id))
        await a.db.commit()
        await admin.supprimer_equipement(a, e.id)


