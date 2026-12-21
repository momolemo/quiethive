"""Rapport de conformité mensuel (PDF) et alertes rédigées en phrases."""
import datetime as dt

import httpx
import pytest
from sqlalchemy import select

from quiethive.models import Alerte, Equipement, Journal, Tenant
from quiethive.services import alertes_texte, rapport
from quiethive.services.ctx import Invalide
from quiethive.services.temps import to_utc
from quiethive.web.app import create_app

T = to_utc(dt.date(2027, 1, 12), dt.time(10))


def test_mois_de():
    auj = dt.date(2027, 1, 12)
    assert rapport.mois_de("", auj) == dt.date(2026, 12, 1)          # par défaut : le dernier mois complet
    assert rapport.mois_de("2026-11", auj) == dt.date(2026, 11, 1)
    with pytest.raises(Invalide):
        rapport.mois_de("2027-02", auj)
    with pytest.raises(Invalide):
        rapport.mois_de("novembre", auj)


async def test_rapport_directeur_limite_a_son_ecole(ctx_de):
    d = await ctx_de("beaulieu", "dir.jaures", horloge=T)
    r = await rapport.construire(d, dt.date(2027, 1, 1))
    assert r.perimetre == "École élémentaire Jean-Jaurès" and r.arrete_au == dt.date(2027, 1, 12)
    assert len(r.ind.par_jour) == 31 and r.etabs[0].plages
    doc = rapport.pdf(r)
    assert doc[:5] == b"%PDF-" and len(doc) > 5000
    assert rapport.nom_fichier(r) == "rapport-wifi-2027-01-commune-de-beaulieu-sur-loire-ecole-elementaire-jean-jaures.pdf"


async def test_rapport_collectivite(ctx_de):
    a = await ctx_de("beaulieu", "admin", horloge=T)
    r = await rapport.construire(a, dt.date(2026, 12, 1))
    assert r.perimetre == "tous les établissements" and len(r.etabs) >= 2 and r.arrete_au is None
    assert rapport.pdf(r)[:5] == b"%PDF-"


async def test_rapport_par_l_interface(demo):
    app = create_app()
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://beaulieu.quiethive.test") as c:
        r = await c.get("/connexion")
        import re
        csrf = re.search(r'name="csrf" content="([^"]+)"', r.text).group(1)
        await c.post("/connexion", data={"csrf": csrf, "login": "dir.jaures", "mot_de_passe": "Demo-QuietHive-2026"})
        r = await c.get("/admin/stats")
        assert "Rapport mensuel (PDF)" in r.text
        r = await c.get("/admin/rapport", params={"mois": "2026-11"})
        assert r.headers["content-type"] == "application/pdf" and r.content[:5] == b"%PDF-"
        assert "jean-jaures" in r.headers["content-disposition"]


async def test_envoi_mensuel(demo, monkeypatch):
    from quiethive import db as dbm
    from quiethive.worker import main as wm
    w = wm.Worker()
    monkeypatch.setattr(w.cfg, "smtp_host", "smtp.exemple.test", raising=False)
    envoyes = []
    monkeypatch.setattr(w, "_smtp", lambda msg: envoyes.append(msg))
    async with dbm.session() as s:
        t = await s.scalar(select(Tenant).where(Tenant.slug == "beaulieu"))
    t.alertes_emails = ["mairie@exemple.test"]                     # en mémoire seulement
    n = await w.rapports_mensuels(t, dt.date(2027, 1, 1))
    assert n == len(envoyes) >= 1
    m = envoyes[0]
    assert "décembre 2026" in m["Subject"] and m["To"] == "mairie@exemple.test"
    pj = [p for p in m.iter_attachments()]
    assert pj and pj[0].get_content_type() == "application/pdf"
    async with dbm.session(t.id) as s:
        assert await s.scalar(select(Journal).where(Journal.action == "rapport_mensuel_envoye"))


async def test_alertes_en_phrases(ctx_de):
    a = await ctx_de("beaulieu", "admin", horloge=T)
    eq = (await a.db.scalars(select(Equipement).where(Equipement.type == "switch"))).first()
    al = Alerte(tenant_id=a.tenant.id, type="injoignable", cle=f"injoignable:{eq.id}", equipement_id=eq.id,
                message=f"{eq.nom} ({eq.ip}) est injoignable : TimeoutError: timed out")
    a.db.add(al)
    await a.db.flush()
    t = (await alertes_texte.rediger_toutes(a.db, [al]))[al.id]
    assert t.titre == f"Le switch « {eq.nom} » ne répond pas"
    assert "ne répond pas dans le délai" in t.explication and eq.ip in t.conseil
    assert t.lieu and "timed out" in t.technique
    assert alertes_texte.cause("Authentication failed.") == "les identifiants de connexion sont refusés"
    assert alertes_texte.cause("quelque chose d'inédit") is None
    await a.db.rollback()
