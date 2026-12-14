"""Données de démonstration : deux collectivités fictives raccordées au labo simulé (labsim).

Tout passe par les services, comme une saisie dans l'interface : validation, secrets dans le coffre, journal.
Les identifiants des équipements sont ceux du labo (labsim/topology.yaml), rien d'autre.
Ports et URL du labo réglables par l'environnement (QH_DEMO_SNMP_PORT, QH_DEMO_SSH_PORT, QH_DEMO_API_PORT).
"""
from __future__ import annotations

import datetime as dt
import os

from sqlalchemy import select

from . import db as dbm
from .auth.base import hash_password
from .models import ProfilConstructeur, Tenant, Utilisateur
from .services import admin as adm
from .services import schemas as sc
from .services.ctx import Ctx
from .services.plateforme import creer_platform_user, creer_tenant, installer_profils

MDP_DEMO = os.environ.get("QH_DEMO_PASSWORD", "Demo-QuietHive-2026")

SNMP = {"utilisateur": "quiethive", "auth_proto": "SHA", "auth_cle": "labsim-auth-2026",
        "priv_proto": "AES", "priv_cle": "labsim-priv-2026"}
SSH = {"utilisateur": "quiethive", "mot_de_passe": "labsim-ssh-2026"}


def _ports() -> tuple[int, int, int]:
    return (int(os.environ.get("QH_DEMO_SNMP_PORT", "161")), int(os.environ.get("QH_DEMO_SSH_PORT", "22")),
            int(os.environ.get("QH_DEMO_API_PORT", "443")))


async def _profil(nom: str):
    async with dbm.session(platform=True) as s:
        return await s.scalar(select(ProfilConstructeur).where(ProfilConstructeur.tenant_id.is_(None),
                                                               ProfilConstructeur.nom == nom))


async def _tenant(slug: str, nom: str) -> Tenant | None:
    async with dbm.session() as s:
        if await s.scalar(select(Tenant).where(Tenant.slug == slug)):
            print(f"  {slug} existe déjà : ignoré")
            return None
    t, _ = await creer_tenant(sc.TenantIn(slug=slug, nom=nom, admin_login="admin", admin_email=""), "demo")
    async with dbm.session(t.id) as s:
        u = await s.scalar(select(Utilisateur).where(Utilisateur.login == "admin"))
        u.password_hash = hash_password(MDP_DEMO)
        await s.commit()
    return t


class _Demo:
    def __init__(self, t: Tenant):
        self.t = t

    async def __aenter__(self) -> Ctx:
        self._cm = dbm.session(self.t.id)
        s = await self._cm.__aenter__()
        t = await s.get(Tenant, self.t.id)
        u = await s.scalar(select(Utilisateur).where(Utilisateur.login == "admin"))
        return Ctx(db=s, tenant=t, user=u, canal="cli")

    async def __aexit__(self, *exc):
        return await self._cm.__aexit__(*exc)


async def _equipement(ctx, nom, ip, methode, secret, **kw):
    return await adm.creer_equipement(ctx, sc.EquipementIn(nom=nom, ip=ip, methode=methode, **kw), secret)


async def _borne(ctx, libelle, salle, switch, port, **kw):
    return await adm.creer_borne(ctx, sc.BorneIn(libelle=libelle, switch_id=switch.id, port=str(port),
                                                 salle_ids=[salle.id], **kw))


async def _user(ctx, login, nom, role, etab, salles=()):
    u, _ = await adm.creer_utilisateur(ctx, sc.UtilisateurIn(login=login, nom=nom, role=role, etablissement_id=etab.id,
                                                             mot_de_passe=MDP_DEMO))
    for s in salles:
        await adm.creer_droit(ctx, sc.DroitIn(utilisateur_id=u.id, salle_id=s.id))
    return u


async def beaulieu() -> None:
    t = await _tenant("beaulieu", "Commune de Beaulieu-sur-Loire")
    if t is None:
        return
    snmp_port, ssh_port, api_port = _ports()
    procurve = await _profil("Aruba ProCurve 2930F")
    cisco = await _profil("Cisco IOS (Catalyst)")
    async with _Demo(t) as ctx:
        # Plage large pour pouvoir essayer la démo à toute heure ; en production : temps scolaire.
        jau = await adm.creer_etablissement(ctx, sc.EtablissementCreation(
            nom="École élémentaire Jean-Jaurès", code="0450001A", horaires=[]))
        fer = await adm.creer_etablissement(ctx, sc.EtablissementCreation(
            nom="Groupe scolaire Jules-Ferry", code="0450002B", horaires=[]))
        for e in (jau, fer):
            await adm.creer_plage(ctx, sc.PlageIn(etablissement_id=e.id, jours=list(range(7)),
                                                  debut=dt.time(7, 0), fin=dt.time(23, 30)))
        an = dt.date.today().year if dt.date.today().month >= 9 else dt.date.today().year - 1
        await adm.creer_fermeture(ctx, sc.FermetureIn(libelle="Vacances d'hiver", debut=dt.date(an + 1, 2, 14),
                                                      fin=dt.date(an + 1, 3, 1)))
        sw1 = await _equipement(ctx, "SW-JAURES-1", "10.99.12.2", "ssh", SSH, driver="ssh_profil",
                                netmiko_type="hp_procurve", profil_id=procurve.id, params={"port_tcp": ssh_port})
        sw2 = await _equipement(ctx, "SW-JAURES-2", "10.99.12.3", "snmp", SNMP, driver="snmp_rfc3621",
                                params={"port_udp": snmp_port})
        swf = await _equipement(ctx, "SW-FERRY", "10.99.12.10", "ssh", {**SSH, "enable": "labsim-enable"},
                                driver="ssh_profil", netmiko_type="cisco_ios", profil_id=cisco.id,
                                params={"port_tcp": ssh_port})
        wlc = await _equipement(ctx, "wlc-beaulieu", "10.99.12.50", "api", {"jeton": "labsim-wlc-token-beaulieu"},
                                driver="labsim_wlc", params={"url": f"https://10.99.12.50:{api_port}"})
        salles = {}
        for i, (sw, port) in enumerate([(sw1, 1), (sw1, 2), (sw1, 3), (sw1, 4), (sw2, 7), (sw2, 8)], start=1):
            s = await adm.creer_salle(ctx, sc.SalleIn(etablissement_id=jau.id, nom=f"Salle {i:02d}"))
            await _borne(ctx, f"AP-JAU-S{i:02d}", s, sw, port, puissance_w=None if sw is sw1 else 9.5)
            salles[f"S{i:02d}"] = s
        bcd = await adm.creer_salle(ctx, sc.SalleIn(etablissement_id=jau.id, nom="BCD"))
        await _borne(ctx, "AP-JAU-BCD", bcd, sw1, 5)
        for nom, port, ref in [("CP", 14, "ap-fer-cp"), ("CE1", 15, "ap-fer-ce1"), ("CE2", 16, "ap-fer-ce2")]:
            s = await adm.creer_salle(ctx, sc.SalleIn(etablissement_id=fer.id, nom=nom))
            await _borne(ctx, f"AP-FER-{nom}", s, swf, f"Gi1/0/{port}", controleur_id=wlc.id, ap_ref=ref)
            salles[nom] = s
        await _user(ctx, "dir.jaures", "Mme Lefèvre (directrice)", "directeur", jau)
        await _user(ctx, "mme.martin", "Mme Martin", "enseignant", jau, [salles["S01"], bcd])
        await _user(ctx, "m.durand", "M. Durand", "enseignant", jau, [salles["S02"]])
        await _user(ctx, "mme.petit", "Mme Petit", "enseignant", jau, [salles["S05"], salles["S06"]])
        await _user(ctx, "dir.ferry", "M. Bernard (directeur)", "directeur", fer)
        await _user(ctx, "mme.roux", "Mme Roux", "enseignant", fer, [salles["CP"], salles["CE1"]])
    print("  beaulieu : 2 écoles, 10 salles, 4 équipements (SSH ProCurve, SNMP, SSH Cisco, contrôleur)")


async def valdeloire() -> None:
    t = await _tenant("valdeloire", "Communauté de communes du Val")
    if t is None:
        return
    snmp_port, ssh_port, _ = _ports()
    cisco = await _profil("Cisco IOS (Catalyst)")
    async with _Demo(t) as ctx:
        mou = await adm.creer_etablissement(ctx, sc.EtablissementCreation(nom="École du Moulin", code="0450010C",
                                                                          horaires=[]))
        col = await adm.creer_etablissement(ctx, sc.EtablissementCreation(nom="Collège des Tilleuls", code="0450020D",
                                                                          profil="secondaire", horaires=[]))
        # Temps scolaire réel : hors de ces plages la boucle éteint tout (démonstration du refus hors plage).
        await adm.creer_plage(ctx, sc.PlageIn(etablissement_id=mou.id, jours=[0, 1, 3, 4],
                                              debut=dt.time(8, 20), fin=dt.time(16, 40)))
        await adm.creer_plage(ctx, sc.PlageIn(etablissement_id=col.id, jours=[0, 1, 2, 3, 4],
                                              debut=dt.time(8, 0), fin=dt.time(17, 30)))
        swm = await _equipement(ctx, "SW-MOULIN", "10.99.45.2", "snmp", SNMP, driver="snmp_rfc3621",
                                params={"port_udp": snmp_port})
        swc = await _equipement(ctx, "SW-COLLEGE", "10.99.45.20", "ssh", SSH, driver="ssh_profil",
                                netmiko_type="cisco_ios", profil_id=cisco.id, params={"port_tcp": ssh_port})
        sm = {}
        for nom, port in [("Classe 1", 1), ("Classe 2", 2), ("Maternelle", 3)]:
            s = await adm.creer_salle(ctx, sc.SalleIn(etablissement_id=mou.id, nom=nom))
            await _borne(ctx, f"AP-MOU-{nom.upper().replace(' ', '')}", s, swm, port, puissance_w=8.0)
            sm[nom] = s
        for nom, port in [("Salle 101", 1), ("Salle 102", 2), ("Salle 103", 3), ("CDI", 10)]:
            s = await adm.creer_salle(ctx, sc.SalleIn(etablissement_id=col.id, nom=nom))
            await _borne(ctx, f"AP-COL-{nom.split()[-1]}", s, swc, f"Gi1/0/{port}")
        await _user(ctx, "dir.moulin", "Mme Garnier (directrice)", "directeur", mou)
        await _user(ctx, "m.leroy", "M. Leroy", "enseignant", mou, [sm["Classe 1"]])
        await _user(ctx, "prof.dupont", "Mme Dupont", "enseignant", col)
        await _user(ctx, "ref.college", "M. Moreau (référent numérique)", "directeur", col)
        # Calendrier officiel : vacances de l'académie et jours fériés (téléchargés par le worker).
        tm = await ctx.db.get(Tenant, t.id)
        tm.academie, tm.feries_zone = "Orléans-Tours", "metropole"
        await ctx.db.commit()
    print("  valdeloire : 1 école (profil primaire), 1 collège (profil secondaire), 2 switchs, calendrier officiel")


async def charger() -> None:
    await installer_profils()
    async with dbm.session() as s:
        from .models import PlatformUser
        existe = await s.scalar(select(PlatformUser).where(PlatformUser.login == "operateur"))
    if not existe:
        await creer_platform_user("operateur", MDP_DEMO, nom="Admin plateforme (démo)")
    print("Chargement de la démonstration :")
    await beaulieu()
    await valdeloire()
    print(f"Mot de passe de tous les comptes de démo : {MDP_DEMO}")
