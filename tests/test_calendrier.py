"""Calendrier scolaire officiel : lecture des sources, fermetures qui en découlent, choix par établissement."""
import datetime as dt

import httpx
import pytest
from sqlalchemy import delete, select
from sqlalchemy.exc import DBAPIError

from quiethive import db as dbm
from quiethive.models import Etablissement, PeriodeOfficielle, Salle, SourceExterne, Tenant
from quiethive.services import admin, calendrier
from quiethive.services import schemas as sc
from quiethive.services.ctx import Invalide
from quiethive.services.etat import calendrier_de, calendriers

ACADEMIE = "Académie de test"


def _r(description, debut, fin, population="-", lieu=ACADEMIE, annee="2026-2027"):
    """Enregistrement au format du ministère : minuits de Paris exprimés en UTC."""
    def iso(j):
        return dt.datetime.combine(dt.date.fromisoformat(j), dt.time(), tzinfo=calendrier.PARIS).astimezone(dt.UTC).isoformat()
    return {"description": description, "population": population, "start_date": iso(debut), "end_date": iso(fin),
            "location": lieu, "zones": "Zone B", "annee_scolaire": annee}


def test_lecture_des_vacances():
    p = calendrier.periodes_vacances([
        _r("Vacances de Noël", "2026-12-19", "2027-01-04"),                 # reprise le lundi 4 : exclu
        _r("Pont de l'Ascension", "2027-05-07", "2027-05-07"),              # début = fin : un seul jour
        _r("Vacances d'Été", "2027-07-03", "2027-09-02", "Élèves"),
        _r("Vacances d'Été", "2027-07-03", "2027-09-01", "Enseignants"),    # pré-rentrée : jours communs seulement
        _r("Début des Vacances d'Été", "2028-07-04", "2028-07-04", annee="2027-2028"),   # fin inconnue : ignoré
        _r("Abolition de l’esclavage", "2027-05-27", "2027-05-28", "Saint-Martin"),       # partie du territoire
        _r("Semaine en mai", "2027-05-14", "2027-05-16"),
        _r("Semaine en mai", "2027-05-25", "2027-05-26"),                   # deux morceaux la même année
    ])
    vu = {(lib, d.isoformat(), f.isoformat()) for _, _, lib, d, f in p}
    assert vu == {
        ("Vacances de Noël", "2026-12-19", "2027-01-03"),
        ("Pont de l'Ascension", "2027-05-07", "2027-05-07"),
        ("Vacances d'été", "2027-07-03", "2027-08-31"),
        ("Semaine en mai", "2027-05-14", "2027-05-15"),
        ("Semaine en mai", "2027-05-25", "2027-05-25"),
    }


def test_jours_feries_et_zone_par_defaut():
    assert calendrier.periodes_feries({"2027-05-01": "1er mai"}) == [("1er mai (jour férié)", dt.date(2027, 5, 1))]
    assert calendrier.feries_par_defaut("Strasbourg") == "alsace-moselle"
    assert calendrier.feries_par_defaut("Orléans-Tours") == "metropole"
    assert calendrier.feries_par_defaut("") == ""


async def test_synchroniser_depuis_les_sources(demo):
    """Téléchargement simulé : remplace le contenu ; un échec garde l'ancien et note l'erreur."""
    vacances = [_r("Vacances de Noël", "2026-12-19", "2027-01-04")]

    def repondre(req: httpx.Request) -> httpx.Response:
        if "data.education" in req.url.host:
            assert "end_date" in req.url.params["where"]
            return httpx.Response(200, json=vacances)
        return httpx.Response(200, json={"2026-12-25": "Jour de Noël"})

    async with httpx.AsyncClient(transport=httpx.MockTransport(repondre)) as c:
        n = await calendrier.synchroniser(c, aujourd_hui=dt.date(2026, 12, 1))
    assert n == {"vacances": 1, "feries": len(calendrier.ZONES_FERIES)}
    async with dbm.session() as s:
        assert (await calendrier.academies(s)) == [(ACADEMIE, "Zone B")]

    async with httpx.AsyncClient(transport=httpx.MockTransport(lambda r: httpx.Response(503))) as c:
        with pytest.raises(httpx.HTTPStatusError):
            await calendrier.synchroniser(c)
    async with dbm.session() as s:
        assert len(await calendrier.academies(s)) == 1                 # l'ancien contenu reste
        src = await s.get(SourceExterne, "vacances")
        assert "503" in src.erreur and src.ok_at is not None
    async with dbm.session(platform=True) as s:
        await s.execute(delete(PeriodeOfficielle))
        await s.commit()


async def test_une_collectivite_ne_peut_pas_ecrire_le_calendrier(demo):
    async with dbm.session(demo["beaulieu"].id) as s:
        s.add(PeriodeOfficielle(source="vacances", cle="Pirate", libelle="x", debut=dt.date(2027, 1, 1),
                                fin=dt.date(2027, 12, 31)))
        with pytest.raises(DBAPIError):
            await s.commit()


@pytest.fixture
async def calendrier_de_test(demo):
    async with dbm.session(platform=True) as s:
        s.add_all([
            PeriodeOfficielle(source="vacances", cle=ACADEMIE, zone="Zone B", libelle="Vacances de Noël",
                              debut=dt.date(2026, 12, 19), fin=dt.date(2027, 1, 3)),
            PeriodeOfficielle(source="feries", cle="metropole", zone="Métropole", libelle="1er mai (jour férié)",
                              debut=dt.date(2027, 5, 1), fin=dt.date(2027, 5, 1)),
        ])
        await s.commit()
    yield
    async with dbm.session(platform=True) as s:
        await s.execute(delete(PeriodeOfficielle))
        await s.commit()
    async with dbm.session() as s:
        t = await s.get(Tenant, demo["valdeloire"].id)
        t.academie, t.feries_zone = "Orléans-Tours", "metropole"      # valeurs de la démo
        await s.commit()


async def test_fermeture_officielle_et_choix_par_etablissement(ctx_de, calendrier_de_test):
    adm = await ctx_de("valdeloire", "admin")
    with pytest.raises(Invalide):
        await admin.parametres(adm, sc.TenantParams(academie="Atlantide"))
    await admin.parametres(adm, sc.TenantParams(academie=ACADEMIE, feries_zone="metropole"))
    assert adm.tenant.academie == ACADEMIE

    moulin = await adm.db.scalar(select(Etablissement).where(Etablissement.nom == "École du Moulin"))
    cal = calendrier_de(await calendriers(adm.db), moulin.id)
    assert cal.ferme(dt.date(2026, 12, 21)).libelle == "Vacances de Noël"
    assert cal.ferme(dt.date(2027, 5, 1)).libelle == "1er mai (jour férié)"
    assert cal.ferme(dt.date(2027, 1, 4)) is None
    assert cal.fenetres(dt.date(2026, 12, 21)) == []
    # la carte de l'enseignant annonce la reprise, après les vacances
    from quiethive.services.temps import local, to_utc
    assert local(cal.ouverture(to_utc(dt.date(2026, 12, 21), dt.time(10)))).date() == dt.date(2027, 1, 4)

    # un accueil de loisirs ouvert pendant les vacances : ne suit pas le calendrier
    await admin.modifier_etablissement(adm, moulin.id, sc.EtablissementIn(
        nom=moulin.nom, code=moulin.code, profil=moulin.profil, calendrier_officiel=False))
    cal = calendrier_de(await calendriers(adm.db), moulin.id)
    assert cal.ferme(dt.date(2026, 12, 21)) is None and cal.fenetres(dt.date(2026, 12, 21))
    await admin.modifier_etablissement(adm, moulin.id, sc.EtablissementIn(
        nom=moulin.nom, code=moulin.code, profil=moulin.profil, calendrier_officiel=True))

    # sans académie : rien
    await admin.parametres(adm, sc.TenantParams(academie="", feries_zone=""))
    assert calendrier_de(await calendriers(adm.db), moulin.id).ferme(dt.date(2026, 12, 21)) is None


async def test_pages_et_api_du_calendrier(ctx_de, calendrier_de_test):
    import re

    from quiethive.web.app import create_app
    adm = await ctx_de("valdeloire", "admin")
    await admin.parametres(adm, sc.TenantParams(academie=ACADEMIE, feries_zone="metropole"))
    moulin = await adm.db.scalar(select(Etablissement).where(Etablissement.nom == "École du Moulin"))
    salle = await adm.db.scalar(select(Salle).where(Salle.etablissement_id == moulin.id))
    assert salle is not None
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=create_app()), follow_redirects=True,
                                 base_url="http://valdeloire.quiethive.test") as c:
        r = await c.get("/connexion")
        csrf = re.search(r'name="csrf" content="([^"]+)"', r.text).group(1)
        await c.post("/connexion", data={"csrf": csrf, "login": "admin", "mot_de_passe": "Demo-QuietHive-2026"})
        r = await c.get("/admin/parametres")
        assert f'<option value="{ACADEMIE}" selected' in r.text
        r = await c.get(f"/admin/etablissements/{moulin.id}")
        assert "Suivre le calendrier officiel" in r.text
        a_venir = dt.date.today() <= dt.date(2027, 1, 3)
        assert ("Vacances de Noël" in r.text) == a_venir         # seules les périodes en cours ou à venir
