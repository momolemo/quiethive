"""Journal lisible : phrases en clair, noms à la place des identifiants, qui et comment compréhensibles."""
import datetime as dt
import re

from sqlalchemy import select

from quiethive.models import Borne, Equipement, Journal, Salle, Utilisateur
from quiethive.services import admin, salles
from quiethive.services import schemas as sc
from quiethive.services.journal_texte import UUID_RE, lignes
from quiethive.services.temps import to_utc


def _txt(x) -> str:
    return " | ".join([x.type, x.phrase, x.precision, x.qui, x.comment]).replace(" ", " ")


async def test_allumage_demande_par_une_enseignante(ctx_de):
    # heure figée dans la plage de démonstration et hors fermeture : le test ne dépend pas de l'heure où il tourne
    ctx = await ctx_de("beaulieu", "mme.martin", horloge=to_utc(dt.date(2027, 1, 5), dt.time(12)))
    s = await ctx.db.scalar(select(Salle).where(Salle.nom == "Salle 01"))
    await salles.allumer(ctx, s.id, 30)
    adm = await ctx_de("beaulieu", "admin")
    x = (await lignes(adm, await admin.journal(adm, "pilotage", limite=1)))[0]
    assert x.type == "Demandes et créneaux"
    assert re.fullmatch(r"Allumage du Wi-Fi demandé pour Salle 01, pendant 30 min, jusqu'à \d+ h( \d\d)?\.",
                        x.phrase.replace(" ", " "))
    assert (x.qui, x.comment) == ("Mme Martin", "depuis l'application")


async def test_correction_de_la_boucle_et_switch_injoignable(ctx_de):
    adm = await ctx_de("beaulieu", "admin")
    b = await adm.db.scalar(select(Borne).where(Borne.libelle == "AP-JAU-S01"))
    e = await adm.db.get(Equipement, b.switch_id)
    t = adm.tenant.id
    corr = Journal(tenant_id=t, categorie="etat", action="allumage", origine="boucle", acteur="worker",
                   borne_id=b.id, equipement_id=e.id, details={"borne": b.libelle, "port": "1", "equipement": e.nom})
    fin = Journal(tenant_id=t, categorie="etat", action="extinction", origine="fin", acteur="worker",
                  borne_id=b.id, equipement_id=e.id, details={"borne": b.libelle})
    inj = Journal(tenant_id=t, categorie="etat", action="equipement_injoignable", origine="boucle", acteur="worker",
                  equipement_id=e.id, details={"equipement": e.nom, "erreur": "timeout SNMP 10.0.0.1"})
    x, y, z = await lignes(adm, [corr, fin, inj])
    assert x.correction and x.phrase == "Le Wi-Fi de Salle 01 a été rallumé automatiquement."
    assert "devait émettre" in x.precision and x.qui == "QuietHive"
    assert "port 1" in x.technique
    assert not y.correction and y.phrase == "Le Wi-Fi de Salle 01 s'est éteint."
    assert y.comment == "fin de l'allumage ou du créneau"
    assert z.phrase == f"Le switch {e.nom} ne répond plus." and z.technique == "timeout SNMP 10.0.0.1"


async def test_anciennes_entrees_sans_identifiants_visibles(ctx_de):
    """Entrées écrites avant l'enrichissement (droit en UUID, appel API avec UUID) : noms résolus."""
    adm = await ctx_de("beaulieu", "admin")
    u = await adm.db.scalar(select(Utilisateur).where(Utilisateur.login == "m.durand"))
    s = await adm.db.scalar(select(Salle).where(Salle.nom == "Salle 02"))
    t = adm.tenant.id
    droit = Journal(tenant_id=t, categorie="config", action="droit_cree", origine="cli", acteur="admin",
                    details={"allumer": "True", "planifier": "False", "salle_id": str(s.id),
                             "utilisateur_id": str(u.id)})
    api = Journal(tenant_id=t, categorie="api", action=f"POST /api/v1/salles/{s.id}/allumage"[:60], origine="api",
                  acteur="m.durand", utilisateur_id=u.id,
                  details={"canal": "api", "chemin": f"/api/v1/salles/{s.id}/allumage"})
    plat = Journal(tenant_id=t, categorie="plateforme", action="acces_plateforme", origine="plateforme",
                   acteur="plateforme:operateur", details={"ressource": "entrée"})
    x, y, z = await lignes(adm, [droit, api, plat])
    assert x.phrase == "Droit accordé : M. Durand peut allumer Salle 02."
    assert (x.qui, x.comment) == ("admin", "en ligne de commande")
    assert y.phrase == "Action par une application connectée : salles › Salle 02 › allumage."
    assert y.comment == "par l'API"
    assert z.qui == "Administrateur de la plateforme" and "consulté" in z.phrase
    for v in (x, y, z):
        assert not UUID_RE.search(_txt(v)), _txt(v)


async def test_nouvelles_entrees_portent_les_noms(ctx_de):
    adm = await ctx_de("beaulieu", "admin")
    u = await adm.db.scalar(select(Utilisateur).where(Utilisateur.login == "mme.petit"))
    s = await adm.db.scalar(select(Salle).where(Salle.nom == "Salle 02"))
    d = await admin.creer_droit(adm, sc.DroitIn(utilisateur_id=u.id, salle_id=s.id, allumer=True, planifier=True))
    await admin.supprimer_droit(adm, d.id)
    cree, suppr = sorted(await admin.journal(adm, "config", limite=2), key=lambda j: j.action)
    assert cree.details["qui"] == "Mme Petit" and suppr.details["sur"] == "Salle 02"
    x, y = await lignes(adm, [cree, suppr])
    assert x.phrase == "Droit accordé : Mme Petit peut allumer et planifier Salle 02."
    assert y.phrase == "Droit retiré : Mme Petit sur Salle 02."


async def test_tout_le_journal_de_demo_est_lisible(ctx_de):
    """Aucune entrée réelle ne laisse passer un UUID ni un nom d'action brut."""
    for slug in ("beaulieu", "valdeloire"):
        adm = await ctx_de(slug, "admin")
        for x in await lignes(adm, await admin.journal(adm, limite=2000)):
            texte = _txt(x)
            assert not UUID_RE.search(texte), texte
            assert "_" not in x.phrase, texte
            assert x.qui and x.phrase.endswith("."), texte


async def test_export_csv_lisible_puis_technique(ctx_de):
    adm = await ctx_de("beaulieu", "admin")
    csv = await admin.journal_csv(adm, await admin.journal(adm, limite=50))
    entete = csv.splitlines()[0].split(";")
    assert entete[:7] == ["date", "heure", "type", "evenement", "precision", "par", "comment"]
    assert "categorie" in entete and "details" in entete
