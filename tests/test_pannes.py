"""La boucle face aux pannes : port en erreur, clic pendant un passage, borne retirée, worker arrêté, verdicts."""
import asyncio
import datetime as dt

import pytest
from sqlalchemy import delete, select, text

from quiethive import db as dbm
from quiethive.drivers.base import ApInfo, Driver, DriverError, PortInfo, Unreachable
from quiethive.models import (
    TACHE_RETIREE, AgregatJour, Alerte, Bail, Borne, Equipement, Journal, Tache, Tenant,
)
from quiethive.services import admin, plateforme, rapport, releves, stats
from quiethive.services import schemas as sc
from quiethive.services.ctx import Conflit
from quiethive.services.etat import Voulu
from quiethive.services.temps import local, to_utc
from quiethive.worker import main as wm
from quiethive.worker import reconcile as rec


class Labo:
    """Switch et contrôleur factices : état des ports en mémoire, pannes au choix."""

    def __init__(self):
        self.ports: dict[str, bool] = {}
        self.ecrits: list[tuple[str, bool]] = []
        self.illisibles: set[str] = set()
        self.refuses: set[str] = set()
        self.injoignable = False
        self.lecture = None         # coroutine appelée avant chaque lecture

    def driver(self):
        labo = self

        class Faux(Driver):
            def __init__(self):
                pass

            async def open(self):
                if labo.injoignable:
                    raise Unreachable("pas de réponse")

            async def read_ports(self, ports):
                if labo.lecture:
                    await labo.lecture()
                if labo.illisibles & set(ports):
                    raise DriverError("port absent de la table PoE")
                return {p: PortInfo(port=p, poe=labo.ports.get(p, False)) for p in ports}

            async def set_poe(self, port, on):
                if port in labo.refuses:
                    raise DriverError("commande refusée")
                labo.ports[port] = on
                labo.ecrits.append((port, on))

            async def list_aps(self):
                return []

            async def ap_status(self, ap):
                if ap in labo.illisibles:
                    raise DriverError("borne inconnue du contrôleur")
                return ApInfo(ref=ap, nom=ap, en_ligne=True, radio=labo.ports.get(ap, False), clients=0)

            async def set_radio(self, ap, on):
                labo.ports[ap] = on

        return Faux()


@pytest.fixture
async def labo(demo, monkeypatch):
    lab = Labo()

    async def fabrique(e, profil_data=None):
        return lab.driver()
    monkeypatch.setattr(rec, "build_driver", fabrique)
    yield lab
    for t in demo.values():
        async with dbm.session(t.id) as s:
            await s.execute(delete(Alerte))
            await s.execute(delete(Tache))
            await s.execute(delete(Bail))
            await s.execute(delete(Journal).where(Journal.action.in_(["pilotage_interrompu", "allumage", "extinction"])))
            await s.execute(text("UPDATE borne SET etat='inconnu', etat_reel=NULL, etat_voulu=NULL, allume_depuis=NULL"))
            await s.execute(text("UPDATE equipement SET etat='inconnu', derniere_erreur=NULL"))
            await s.commit()


async def _switch(t, nom="SW-JAURES-1"):
    async with dbm.session(t.id) as s:
        e = await s.scalar(select(Equipement).where(Equipement.nom == nom))
        bs = (await s.scalars(select(Borne).where(Borne.switch_id == e.id).order_by(Borne.port))).all()
        return e, bs


def _voulu(monkeypatch, bornes, regle):
    async def etat(s, tenant, now):
        return {b.id: regle(b) for b in bornes}
    monkeypatch.setattr(rec, "etat_voulu_bornes", etat)


async def _passage(t, e):
    await rec.passage_tenant(t, "w1", 150, 5, seulement={e.id})


async def _alertes(t):
    async with dbm.session(t.id) as s:
        return (await s.scalars(select(Alerte).where(Alerte.ouverte.is_(True)))).all()


# --- 1. un port en erreur ne bloque pas les autres ----------------------------------------------------
async def test_port_illisible_n_empeche_pas_d_eteindre_les_autres(demo, labo, monkeypatch):
    t = demo["beaulieu"]
    e, bs = await _switch(t)
    _voulu(monkeypatch, bs, lambda b: Voulu(False, "aucun"))
    labo.ports = {b.port: True for b in bs}
    labo.illisibles = {"3"}
    await _passage(t, e)
    assert [p for p, on in labo.ports.items() if on] == ["3"]
    al = await _alertes(t)
    assert len(al) == 1 and al[0].borne_id == next(b.id for b in bs if b.port == "3")
    labo.illisibles = set()
    await _passage(t, e)
    assert not any(labo.ports.values()) and not await _alertes(t)       # réparé : l'alerte se ferme


async def test_port_qui_refuse_n_empeche_pas_d_eteindre_les_suivants(demo, labo, monkeypatch):
    t = demo["beaulieu"]
    e, bs = await _switch(t)
    _voulu(monkeypatch, bs, lambda b: Voulu(False, "aucun"))
    labo.ports = {b.port: True for b in bs}
    labo.refuses = {"1"}
    await _passage(t, e)
    assert [p for p, on in labo.ports.items() if on] == ["1"]
    assert [a.type for a in await _alertes(t)] == ["ecart"]


async def test_aucun_port_lisible_une_seule_alerte_sur_l_equipement(demo, labo, monkeypatch):
    t = demo["beaulieu"]
    e, bs = await _switch(t)
    _voulu(monkeypatch, bs, lambda b: Voulu(False, "aucun"))
    labo.illisibles = {b.port for b in bs}
    await _passage(t, e)
    assert [a.cle for a in await _alertes(t)] == [f"erreur:{e.id}"]


# --- 2. un clic pendant un passage ----------------------------------------------------------------------
async def test_clic_pendant_un_passage_lent(demo, labo, monkeypatch):
    t = demo["beaulieu"]
    e, bs = await _switch(t)
    demande = {"on": False}
    _voulu(monkeypatch, bs, lambda b: Voulu(demande["on"] and b.port == "1", "clic"))
    en_cours, suite, premier = asyncio.Event(), asyncio.Event(), [True]

    async def lecture():
        if premier:
            premier.clear()
            en_cours.set()
            await suite.wait()
    labo.lecture = lecture
    periodique = asyncio.create_task(_passage(t, e))
    await en_cours.wait()
    demande["on"] = True
    clics = [asyncio.create_task(_passage(t, e)) for _ in range(3)]      # trois clics : un seul passage de plus
    await asyncio.sleep(0.3)
    suite.set()
    await asyncio.gather(periodique, *clics)
    assert labo.ports["1"] is True and labo.ecrits == [("1", True)]
    async with dbm.session(t.id) as s:
        b = await s.scalar(select(Borne).where(Borne.libelle == "AP-JAU-S01"))
        assert b.etat_reel is True


# --- 3. borne retirée -----------------------------------------------------------------------------------
async def test_borne_supprimee_ou_deplacee_est_eteinte(demo, labo, monkeypatch, ctx_de):
    t = demo["beaulieu"]
    ctx = await ctx_de("beaulieu", "admin")
    e, _ = await _switch(t)
    b = await admin.creer_borne(ctx, sc.BorneIn(libelle="AP-TMP", switch_id=e.id, port="21"))
    b.etat_reel = b.etat_voulu = True
    await ctx.db.commit()
    labo.ports = {"21": True, "22": True}
    await admin.modifier_borne(ctx, b.id, sc.BorneIn(libelle="AP-TMP", switch_id=e.id, port="22"))
    labo.injoignable = True
    await _passage(t, e)
    assert labo.ports["21"] is True                    # switch en panne : la demande reste en attente
    labo.injoignable = False
    await _passage(t, e)
    assert labo.ports["21"] is False
    b.etat_reel = True
    await ctx.db.commit()
    labo.ports["22"] = True
    await admin.supprimer_borne(ctx, b.id)
    await _passage(t, e)
    assert labo.ports["22"] is False
    async with dbm.session(t.id) as s:
        assert {x.statut for x in (await s.scalars(select(Tache).where(Tache.type == TACHE_RETIREE))).all()} == {"ok"}


async def test_borne_supprimee_pendant_un_passage(demo, labo, monkeypatch, ctx_de):
    """La suppression ne fait pas perdre ce que le passage a fait sur les autres bornes."""
    t = demo["beaulieu"]
    ctx = await ctx_de("beaulieu", "admin")
    e, bs = await _switch(t)
    b = await admin.creer_borne(ctx, sc.BorneIn(libelle="AP-TMP3", switch_id=e.id, port="23"))
    _voulu(monkeypatch, bs, lambda x: Voulu(True, "clic"))

    async def lecture():
        labo.lecture = None
        await admin.supprimer_borne(ctx, b.id)
    labo.lecture = lecture
    await _passage(t, e)
    async with dbm.session(t.id) as s:
        assert all(x.etat_reel for x in (await s.scalars(select(Borne).where(Borne.switch_id == e.id))).all())
        assert len((await s.scalars(select(Journal).where(Journal.action == "allumage"))).all()) == len(bs)


async def test_equipement_attend_l_extinction_de_ses_bornes_retirees(demo, labo, ctx_de):
    ctx = await ctx_de("beaulieu", "admin")
    e = await admin.creer_equipement(ctx, sc.EquipementIn(nom="SW-TMP", ip="10.99.12.99", methode="snmp"))
    b = await admin.creer_borne(ctx, sc.BorneIn(libelle="AP-TMP2", switch_id=e.id, port="1"))
    b.etat_reel = True
    await ctx.db.commit()
    await admin.supprimer_borne(ctx, b.id)
    with pytest.raises(Conflit):
        await admin.supprimer_equipement(ctx, e.id)
    e.etat = "injoignable"                              # switch disparu : on ne bloque pas sa suppression
    await admin.supprimer_equipement(ctx, e.id)


async def test_collectivite_suspendue_eteinte_puis_laissee_tranquille(demo, labo, monkeypatch):
    t = demo["beaulieu"]
    e, bs = await _switch(t)
    _voulu(monkeypatch, bs, lambda b: Voulu(True, "clic"))
    await _passage(t, e)
    assert all(labo.ports[b.port] for b in bs)
    monkeypatch.undo()

    async def fabrique(eq, profil_data=None):
        return labo.driver()
    monkeypatch.setattr(rec, "build_driver", fabrique)
    try:
        suspendu = await plateforme.modifier_tenant(t.id, None, False, "test")
        await rec.passage_tenant(suspendu, "w1", 150, 5)
        assert not any(labo.ports[b.port] for b in bs)
        labo.ports["1"] = True                          # désormais géré par son propriétaire
        await rec.passage_tenant(suspendu, "w1", 150, 5)
        assert labo.ports["1"] is True
    finally:
        await plateforme.modifier_tenant(t.id, None, True, "test")


# --- 4. worker arrêté -----------------------------------------------------------------------------------
async def test_arret_du_worker_visible_puis_note_au_journal(demo, labo, ctx_de):
    t = demo["beaulieu"]
    e, _ = await _switch(t)
    await rec.passage_tenant(t, "w1", 150, 5)
    async with dbm.session(t.id) as s:
        assert await releves.arret_du_pilotage(s) is None
        dans_2h = dt.datetime.now(dt.UTC) + dt.timedelta(hours=2)
        assert await releves.arret_du_pilotage(s, dans_2h) is not None
        await s.execute(text("UPDATE bail SET expire = now() - interval '2 hours'"))
        await s.commit()
    await rec.passage_tenant(t, "w2", 150, 5)
    async with dbm.session(t.id) as s:
        j = (await s.scalars(select(Journal).where(Journal.action == "pilotage_interrompu"))).all()
        assert len(j) == 1 and str(e.id) in j[0].details["equipements"]
        now = dt.datetime.now(dt.UTC)
        trous = (await releves.interruptions(s, now - dt.timedelta(hours=6), now))[e.id]
        assert 7000 < releves.duree_union(trous, now - dt.timedelta(hours=6), now) < 7600


async def test_mise_a_jour_depuis_un_bail_sans_date(demo, labo):
    """La 1.1.0 rendait ses baux à l'époque zéro : ce n'est pas une absence depuis la création du switch."""
    t = demo["beaulieu"]
    e, _ = await _switch(t)
    now = dt.datetime.now(dt.UTC)
    async with dbm.session(t.id) as s:
        x = await s.get(Equipement, e.id)
        cree = x.created_at
        x.created_at, x.derniere_vue = now - dt.timedelta(days=30), now - dt.timedelta(seconds=40)
        s.add(Bail(equipement_id=e.id, tenant_id=t.id, worker_id=None, expire=dt.datetime(1970, 1, 1, tzinfo=dt.UTC)))
        await s.commit()
        assert now - (await releves.derniers_passages(s))[e.id] < dt.timedelta(minutes=1)
        x.created_at, x.derniere_vue = cree, None
        await s.commit()


async def test_alerte_d_une_borne_supprimee_est_close(demo, labo, ctx_de):
    t = demo["beaulieu"]
    ctx = await ctx_de("beaulieu", "admin")
    e, _ = await _switch(t)
    b = await admin.creer_borne(ctx, sc.BorneIn(libelle="AP-FAUX", switch_id=e.id, port="999"))
    labo.illisibles = {"999"}
    await _passage(t, e)
    assert [a.borne_id for a in await _alertes(t)] == [b.id]
    await admin.supprimer_borne(ctx, b.id)
    assert not await _alertes(t)


def test_controle_de_sante_du_worker(monkeypatch):
    import io
    import time
    import urllib.request

    from quiethive.cli import _sante_worker
    for age, attendu in ((30, 0), (3600, 1)):
        corps = f"# TYPE x gauge\nquiethive_dernier_passage_timestamp_secondes {time.time() - age}\n".encode()
        monkeypatch.setattr(urllib.request, "urlopen", lambda *a, **k: io.BytesIO(corps))
        assert _sante_worker() == attendu


# --- 5. verdict du rapport --------------------------------------------------------------------------------
async def test_extinction_en_fin_de_plage_ne_compte_pas_hors_horaires(demo):
    t = demo["valdeloire"]                              # École du Moulin : 8 h 20 – 16 h 40
    async with dbm.session(t.id) as s:
        b = await s.scalar(select(Borne).where(Borne.libelle == "AP-MOU-CLASSE1"))
        for jour, fin, attendu in ((dt.date(2026, 11, 3), dt.time(16, 40, 40), 0),
                                   (dt.date(2026, 11, 5), dt.time(17, 10), 1800)):
            for action, h in (("allumage", dt.time(16)), ("extinction", fin)):
                s.add(Journal(tenant_id=t.id, categorie="etat", action=action, borne_id=b.id, ts=to_utc(jour, h)))
            await s.flush()
            ag = next(a for a in await stats.calcul_jour(s, t, jour) if a.borne_id == b.id)
            assert ag.hors_plage_s == attendu
        await s.rollback()


def _rapport(**kw):
    j = dt.date(2026, 11, 1)
    ind = stats.Indicateurs(j, j, **kw)
    return rapport.Rapport("", "", j, j, None, ind, [], [])


def test_verdict_ne_conclut_pas_sans_releves():
    assert _rapport(a_relever_s=86400).conforme
    aveugle = _rapport(a_relever_s=86400, indisponible_s=20000)
    assert not aveugle.conforme and aveugle.verdict[0].startswith("Relevés incomplets") and "76,85 %" in aveugle.verdict[1]
    assert not _rapport().conforme and _rapport().verdict[0].startswith("Aucun relevé")
    assert _rapport(a_relever_s=86400, hors_plage_s=1800).verdict[0].startswith("À examiner : 30 min")


async def test_worker_arrete_baisse_la_part_de_temps_controle(demo, labo, monkeypatch):
    t = demo["beaulieu"]
    e, bs = await _switch(t)
    now = dt.datetime.now(dt.UTC)
    hier = now - dt.timedelta(days=1)
    monkeypatch.setattr(t, "created_at", now - dt.timedelta(days=3))
    async with dbm.session(t.id) as s:
        dates = {b.id: b.created_at for b in (await s.scalars(select(Borne))).all()}
        await s.execute(text("UPDATE borne SET created_at = now() - interval '3 days'"))
        s.add(Bail(equipement_id=e.id, tenant_id=t.id, worker_id=None, expire=hier))
        await s.commit()
    try:
        async with dbm.session(t.id) as s:
            ind = await stats.indicateurs(s, t, local(hier).date(), local(now).date(), borne_id=bs[0].id)
        assert ind.disponibilite < 60 and 86000 < ind.indisponible_s < 86800       # un jour sans passage
    finally:
        async with dbm.session(t.id) as s:
            for bid, c in dates.items():
                await s.execute(text("UPDATE borne SET created_at = :c WHERE id = :i"), {"c": c, "i": bid})
            await s.commit()


# --- 6. alerte « hors horaires » ---------------------------------------------------------------------------
async def test_alerte_hors_horaires(demo, labo, monkeypatch):
    t = demo["beaulieu"]
    e, bs = await _switch(t)
    _voulu(monkeypatch, bs, lambda b: Voulu(b.port == "1", "clic"))
    await _passage(t, e)                                # la borne 1 est allumée…
    _voulu(monkeypatch, bs, lambda b: Voulu(False, "aucun", hors_horaires=True))
    labo.injoignable = True
    await _passage(t, e)                                # … la plage se termine et le switch ne répond plus
    assert sorted(a.type for a in await _alertes(t)) == ["hors_plage", "injoignable"]
    labo.injoignable, labo.refuses = False, {"1"}
    await _passage(t, e)                                # joignable, mais refuse d'éteindre
    assert [a.type for a in await _alertes(t)] == ["hors_plage"]
    labo.refuses = set()
    await _passage(t, e)
    assert not await _alertes(t) and labo.ports["1"] is False


# --- 7. travaux de nuit ------------------------------------------------------------------------------------
async def test_rapport_mensuel_envoye_une_seule_fois(demo, monkeypatch):
    t = demo["beaulieu"]
    mois = dt.date(2028, 3, 1)
    envois = []

    def smtp(self, msg):
        if panne:
            raise OSError("serveur de courriel arrêté")
        envois.append(msg["To"])
    monkeypatch.setattr(wm.Worker, "_smtp", smtp)

    async def sans_agregats(self, tenant, jour):
        if tenant.slug == "beaulieu" and en_erreur:
            raise RuntimeError("erreur imprévue")
    monkeypatch.setattr(wm.Worker, "agregats_tenant", sans_agregats)

    async def regler(actif):
        async with dbm.session() as s:
            for x in (await s.scalars(select(Tenant))).all():
                x.rapport_mensuel, x.alertes_emails = actif, [f"{x.slug}@exemple.test"] if actif else []
            await s.commit()

    async def nuit(jour):
        w = wm.Worker()                                 # un nouveau processus à chaque fois
        w.cfg = w.cfg.model_copy(update={"smtp_host": "smtp.exemple.test"})
        assert await w.travaux_nuit(jour)
    await regler(True)
    try:
        panne, en_erreur = True, False
        await nuit(mois)
        assert envois == []
        panne, en_erreur = False, True
        await nuit(mois)                                # une collectivité en erreur ne bloque pas l'autre
        assert envois == ["valdeloire@exemple.test"]
        en_erreur = False
        await nuit(mois.replace(day=2))                 # rattrapage le lendemain, sans doublon
        await nuit(mois.replace(day=2))
        assert sorted(envois) == ["beaulieu@exemple.test", "valdeloire@exemple.test"]
    finally:
        await regler(False)
    async with dbm.session(t.id) as s:
        await s.execute(delete(AgregatJour))
        await s.commit()
