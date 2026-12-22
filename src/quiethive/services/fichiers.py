"""Import et export CSV / XLSX : salles et bornes, utilisateurs et droits, switchs (sans secret).

L'import s'exécute ligne par ligne dans des points de sauvegarde ; en simulation,
la transaction est annulée à la fin : le rapport décrit exactement ce que ferait
l'import réel. Une ligne absente du fichier n'est jamais supprimée : la
suppression passe par la colonne « action ».
"""
from __future__ import annotations

import csv
import io
import json
from dataclasses import dataclass, field

import re

from openpyxl import Workbook, load_workbook
from sqlalchemy import select
from sqlalchemy.orm import selectinload

from ..db import notify
from ..drivers import registry
from ..models import (
    AuthProvider, Borne, Droit, Equipement, Etablissement, ProfilConstructeur, Salle, SalleBorne, Utilisateur,
)
from .admin import quitter_port, verifier_ports_eteints
from .ctx import Ctx, Invalide, ServiceError
from .salles import CANAL_RECONCILE

COLONNES = {
    "salles-bornes": ["etablissement", "salle", "switch_ip", "port", "libelle_borne", "action"],
    "utilisateurs-droits": ["login", "nom", "email", "role", "etablissement", "fournisseur", "salles", "allumer",
                            "planifier", "action"],
    "switchs": ["nom", "ip", "methode", "driver", "netmiko_type", "profil", "params", "action"],
}


@dataclass
class Ligne:
    numero: int
    statut: str           # ajout | modification | inchange | suppression | erreur
    message: str = ""


@dataclass
class Rapport:
    type: str
    simulation: bool
    lignes: list[Ligne] = field(default_factory=list)

    def compte(self, statut: str) -> int:
        return sum(1 for x in self.lignes if x.statut == statut)

    def as_dict(self) -> dict:
        return {"type": self.type, "simulation": self.simulation,
                "resume": {s: self.compte(s) for s in ("ajout", "modification", "inchange", "suppression", "erreur")},
                "lignes": [x.__dict__ for x in self.lignes]}


# ---------------------------------------------------------------------------
# Lecture / écriture des fichiers
# ---------------------------------------------------------------------------
def _brut(v: str) -> str:
    """Inverse de cellule() : un export relu donne les mêmes valeurs."""
    return v[1:] if v[:1] == "'" and v[1:2] in ("=", "+", "-", "@") else v


def lire(contenu: bytes, nom: str) -> list[dict[str, str]]:
    if len(contenu) > TAILLE_MAX:
        raise Invalide("fichier trop volumineux (5 Mo au plus)")
    if nom.lower().endswith(".xlsx"):
        wb = load_workbook(io.BytesIO(contenu), read_only=True, data_only=True)
        ws = wb.active
        rows = []
        for r in ws.iter_rows(values_only=True):
            rows.append(r)
            if len(rows) > LIGNES_MAX:
                raise Invalide(f"trop de lignes ({LIGNES_MAX} au plus)")
        if not rows:
            return []
        head = [str(h or "").strip().lower() for h in rows[0]]
        return [{h: _brut(("" if v is None else str(v)).strip()) for h, v in zip(head, r)} for r in rows[1:]
                if any(v not in (None, "") for v in r)]
    texte = contenu.decode("utf-8-sig")
    entete = texte.splitlines()[0] if texte else ""
    # Séparateur : celui qui apparaît le plus dans l'en-tête (« ; » des tableurs français par défaut).
    sep = max(";,\t", key=lambda c: (entete.count(c), c == ";"))
    rd = csv.DictReader(io.StringIO(texte), delimiter=sep)
    lignes = []
    for r in rd:   # colonnes en trop (clé None) ignorées
        d = {k.strip().lower(): _brut((v or "").strip()) for k, v in r.items() if k is not None and not isinstance(v, list)}
        if any(d.values()):
            lignes.append(d)
    return lignes


PORT_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9/._:-]{0,49}")
TAILLE_MAX = 5 * 1024 * 1024        # fichiers importés : 5 Mo
LIGNES_MAX = 20_000                 # un classeur compressé peut cacher bien plus de lignes que sa taille ne le dit


def cellule(v):
    """Neutralise une valeur qui serait interprétée comme une formule par un tableur (injection CSV / Excel)."""
    if isinstance(v, str) and v[:1] in ("=", "+", "-", "@", "\t", "\r"):
        return "'" + v
    return v


def ecrire(type_: str, lignes: list[dict], fmt: str) -> tuple[bytes, str]:
    cols = COLONNES[type_]
    if fmt == "xlsx":
        wb = Workbook()
        ws = wb.active
        ws.title = type_
        ws.append(cols)
        for r in lignes:
            ws.append([cellule(r.get(c, "")) for c in cols])
        buf = io.BytesIO()
        wb.save(buf)
        return buf.getvalue(), "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
    buf = io.StringIO()
    w = csv.DictWriter(buf, fieldnames=cols, delimiter=";", extrasaction="ignore")
    w.writeheader()
    for r in lignes:
        w.writerow({k: cellule(v) for k, v in r.items()})
    return ("﻿" + buf.getvalue()).encode(), "text/csv; charset=utf-8"


# ---------------------------------------------------------------------------
# Export
# ---------------------------------------------------------------------------
async def exporter(ctx: Ctx, type_: str) -> list[dict]:
    ctx.exiger("admin", "admin")
    if type_ == "salles-bornes":
        out = []
        salles = (await ctx.db.scalars(select(Salle).options(
            selectinload(Salle.etablissement), selectinload(Salle.bornes).selectinload(Borne.switch))
            .order_by(Salle.nom))).all()
        for s in sorted(salles, key=lambda x: (x.etablissement.nom, x.nom)):
            if not s.bornes:
                out.append({"etablissement": s.etablissement.nom, "salle": s.nom})
            for b in s.bornes:
                out.append({"etablissement": s.etablissement.nom, "salle": s.nom,
                            "switch_ip": b.switch.ip if b.switch else "", "port": b.port or "",
                            "libelle_borne": b.libelle, "action": ""})
        return out
    if type_ == "utilisateurs-droits":
        users = (await ctx.db.scalars(select(Utilisateur).options(
            selectinload(Utilisateur.etablissement), selectinload(Utilisateur.provider)).order_by(Utilisateur.login))).all()
        noms = {s.id: s.nom for s in (await ctx.db.scalars(select(Salle))).all()}
        droits = (await ctx.db.scalars(select(Droit).where(Droit.utilisateur_id.is_not(None),
                                                           Droit.salle_id.is_not(None)))).all()
        out = []
        for u in users:
            ds = [d for d in droits if d.utilisateur_id == u.id]
            out.append({"login": u.login, "nom": u.nom, "email": u.email, "role": u.role,
                        "etablissement": u.etablissement.nom if u.etablissement else "",
                        "fournisseur": u.provider.slug,
                        "salles": ", ".join(sorted(noms[d.salle_id] for d in ds)),
                        "allumer": "oui" if all(d.allumer for d in ds) and ds else "",
                        "planifier": "oui" if all(d.planifier for d in ds) and ds else "", "action": ""})
        return out
    if type_ == "switchs":
        eqs = (await ctx.db.scalars(select(Equipement).options(selectinload(Equipement.profil))
                                    .order_by(Equipement.nom))).all()
        return [{"nom": e.nom, "ip": e.ip, "methode": e.methode, "driver": e.driver,
                 "netmiko_type": e.netmiko_type or "", "profil": e.profil.nom if e.profil else "",
                 "params": json.dumps(e.params or {}, ensure_ascii=False), "action": ""} for e in eqs]
    raise Invalide("type d'export inconnu")


# ---------------------------------------------------------------------------
# Import
# ---------------------------------------------------------------------------
def _oui(v: str, defaut: bool = True) -> bool:
    if v == "":
        return defaut
    return v.strip().lower() in ("oui", "o", "1", "true", "vrai", "x", "yes")


async def importer(ctx: Ctx, type_: str, contenu: bytes, nom: str, simulation: bool = True) -> Rapport:
    ctx.exiger("admin", "admin")
    if type_ not in COLONNES:
        raise Invalide("type d'import inconnu")
    try:
        rows = lire(contenu, nom)
    except Invalide:
        raise
    except Exception as e:
        raise Invalide(f"fichier illisible : {e}") from e
    manquantes = set(COLONNES[type_]) - {"action"} - (set(rows[0]) if rows else set())
    if rows and manquantes:
        raise Invalide(f"colonnes manquantes : {', '.join(sorted(manquantes))}")
    rapport = Rapport(type=type_, simulation=simulation)
    fn = {"salles-bornes": _ligne_salle_borne, "utilisateurs-droits": _ligne_utilisateur,
          "switchs": _ligne_switch}[type_]
    for i, r in enumerate(rows, start=2):
        sp = await ctx.db.begin_nested()
        try:
            statut, msg = await fn(ctx, r)
            await ctx.db.flush()
            await sp.commit()
            rapport.lignes.append(Ligne(i, statut, msg))
        except ServiceError as e:
            await sp.rollback()
            rapport.lignes.append(Ligne(i, "erreur", e.message))
        except Exception as e:  # noqa: BLE001 — une ligne en erreur ne bloque pas les autres
            await sp.rollback()
            rapport.lignes.append(Ligne(i, "erreur", f"{type(e).__name__} : {str(e)[:200]}"))
    if simulation:
        await ctx.db.rollback()
        if ctx.user is not None:           # le rollback a expiré l'utilisateur : on le recharge pour la suite
            await ctx.db.refresh(ctx.user)
    else:
        ctx.journal("import", f"import_{type_}", details=rapport.as_dict()["resume"])
        await notify(ctx.db, CANAL_RECONCILE, str(ctx.tenant.id))
        await ctx.db.commit()
    return rapport


async def _etab(ctx: Ctx, nom: str, creer: bool = True) -> tuple[Etablissement, bool]:
    if not nom:
        raise Invalide("établissement vide")
    e = await ctx.db.scalar(select(Etablissement).where(Etablissement.nom == nom))
    if e is None:
        if not creer:
            raise Invalide(f"établissement inconnu : {nom}")
        e = Etablissement(tenant_id=ctx.tenant.id, nom=nom)
        ctx.db.add(e)
        await ctx.db.flush()
        return e, True
    return e, False


async def _ligne_salle_borne(ctx: Ctx, r: dict) -> tuple[str, str]:
    action = r.get("action", "").lower()
    etab, e_new = await _etab(ctx, r.get("etablissement", ""), creer=action != "supprimer")
    nom = r.get("salle", "")
    if not nom:
        raise Invalide("salle vide")
    salle = await ctx.db.scalar(select(Salle).where(Salle.etablissement_id == etab.id, Salle.nom == nom))
    ip, port, lib = r.get("switch_ip", ""), r.get("port", ""), r.get("libelle_borne", "")
    if action == "supprimer":
        if salle is None:
            raise Invalide(f"salle inconnue : {nom}")
        if not ip:
            await ctx.db.delete(salle)
            return "suppression", f"salle {nom} supprimée"
        sw = await ctx.db.scalar(select(Equipement).where(Equipement.ip == ip, Equipement.type == "switch"))
        b = sw and await ctx.db.scalar(select(Borne).where(Borne.switch_id == sw.id, Borne.port == port)
                                       .options(selectinload(Borne.salles)))
        if not b:
            raise Invalide(f"aucune borne sur {ip} port {port}")
        sb = await ctx.db.get(SalleBorne, (salle.id, b.id))
        if sb:
            await ctx.db.delete(sb)
        if len(b.salles) <= 1:
            await quitter_port(ctx, b)
            await ctx.db.delete(b)
            return "suppression", f"borne {b.libelle} supprimée"
        return "suppression", f"borne {b.libelle} retirée de {nom}"
    if action not in ("", "ajouter", "modifier"):
        raise Invalide(f"action inconnue : {action} (vide ou « supprimer »)")
    changes = []
    if salle is None:
        salle = Salle(tenant_id=ctx.tenant.id, etablissement_id=etab.id, nom=nom)
        ctx.db.add(salle)
        await ctx.db.flush()
        changes.append("salle créée")
    if e_new:
        changes.append("établissement créé")
    if not ip:
        return ("ajout" if changes else "inchange"), ", ".join(changes)
    sw = await ctx.db.scalar(select(Equipement).where(Equipement.ip == ip, Equipement.type == "switch"))
    if sw is None:
        raise Invalide(f"switch inconnu : {ip} (déclarez-le d'abord)")
    if not port:
        raise Invalide("port vide")
    if not PORT_RE.fullmatch(port):
        raise Invalide(f"port « {port} » invalide : identifiant d'interface attendu (1, 1/0/12, Gi1/0/3…)")
    b = await ctx.db.scalar(select(Borne).where(Borne.switch_id == sw.id, Borne.port == port))
    if b is None:
        b = Borne(tenant_id=ctx.tenant.id, switch_id=sw.id, port=port, libelle=lib or f"{sw.nom}:{port}")
        ctx.db.add(b)
        await ctx.db.flush()
        changes.append("borne créée")
    elif lib and b.libelle != lib:
        b.libelle = lib
        changes.append("libellé modifié")
    if await ctx.db.get(SalleBorne, (salle.id, b.id)) is None:
        ctx.db.add(SalleBorne(tenant_id=ctx.tenant.id, salle_id=salle.id, borne_id=b.id))
        changes.append("association ajoutée")
    if not changes:
        return "inchange", ""
    return ("ajout" if any("créé" in c or "ajoutée" in c for c in changes) else "modification"), ", ".join(changes)


async def _ligne_utilisateur(ctx: Ctx, r: dict) -> tuple[str, str]:
    from ..auth.base import hash_password, mot_de_passe_aleatoire
    login = r.get("login", "").lower()
    if not login:
        raise Invalide("login vide")
    slug = r.get("fournisseur", "") or "local"
    p = await ctx.db.scalar(select(AuthProvider).where(AuthProvider.slug == slug))
    if p is None:
        raise Invalide(f"fournisseur inconnu : {slug}")
    action = r.get("action", "").lower()
    q = select(Utilisateur).where(Utilisateur.provider_id == p.id,
                                  (Utilisateur.external_id == login) if p.type == "local" else (Utilisateur.login == login))
    u = await ctx.db.scalar(q)
    if action == "supprimer":
        if u is None:
            raise Invalide(f"utilisateur inconnu : {login}")
        if u.secours:
            raise Invalide("le compte admin de secours ne peut pas être supprimé")
        await ctx.db.delete(u)
        return "suppression", f"{login} supprimé"
    role = r.get("role", "") or "enseignant"
    if role not in ("enseignant", "directeur", "admin", "service"):
        raise Invalide(f"rôle inconnu : {role}")
    etab = (await _etab(ctx, r["etablissement"], creer=False))[0] if r.get("etablissement") else None
    statut, msgs = "inchange", []
    if u is None:
        if p.type != "local":
            raise Invalide(f"{login} ne s'est jamais connecté via {p.nom} : son compte sera créé à sa première connexion")
        u = Utilisateur(tenant_id=ctx.tenant.id, provider_id=p.id, external_id=login, login=login,
                        nom=r.get("nom", ""), email=r.get("email", ""), role=role, role_force=True,
                        etablissement_id=etab.id if etab else None,
                        password_hash=hash_password(mot_de_passe_aleatoire()))
        ctx.db.add(u)
        await ctx.db.flush()
        statut, msgs = "ajout", ["compte local créé (mot de passe à définir par l'admin)"]
    else:
        for k, v in (("nom", r.get("nom", "")), ("email", r.get("email", ""))):
            if v and getattr(u, k) != v:
                setattr(u, k, v)
                msgs.append(k)
        if u.role != role and not u.secours:
            u.role, u.role_force = role, True
            msgs.append("rôle")
        if etab and u.etablissement_id != etab.id:
            u.etablissement_id = etab.id
            msgs.append("établissement")
        if msgs:
            statut = "modification"
    noms = [x.strip() for x in r.get("salles", "").split(",") if x.strip()]
    if noms:
        if etab is None:
            raise Invalide("indiquez l'établissement pour attribuer des salles")
        allumer, planifier = _oui(r.get("allumer", "")), _oui(r.get("planifier", ""))
        for n in noms:
            s = await ctx.db.scalar(select(Salle).where(Salle.etablissement_id == etab.id, Salle.nom == n))
            if s is None:
                raise Invalide(f"salle inconnue : {n}")
            d = await ctx.db.scalar(select(Droit).where(Droit.utilisateur_id == u.id, Droit.salle_id == s.id))
            if d is None:
                ctx.db.add(Droit(tenant_id=ctx.tenant.id, utilisateur_id=u.id, salle_id=s.id,
                                 allumer=allumer, planifier=planifier))
                msgs.append(f"droit {n}")
                statut = statut if statut == "ajout" else "modification"
            elif (d.allumer, d.planifier) != (allumer, planifier):
                d.allumer, d.planifier = allumer, planifier
                msgs.append(f"droit {n} modifié")
                statut = statut if statut == "ajout" else "modification"
    return statut, ", ".join(msgs)


async def _ligne_switch(ctx: Ctx, r: dict) -> tuple[str, str]:
    ip = r.get("ip", "")
    if not ip:
        raise Invalide("ip vide")
    action = r.get("action", "").lower()
    methode = r.get("methode", "").lower()
    driver = r.get("driver", "") or {"snmp": "snmp_rfc3621", "ssh": "ssh_profil"}.get(methode, "")
    if action == "supprimer":
        e = await ctx.db.scalar(select(Equipement).where(Equipement.ip == ip))
        if e is None:
            raise Invalide(f"équipement inconnu : {ip}")
        await verifier_ports_eteints(ctx, e)
        await ctx.db.delete(e)
        return "suppression", f"{e.nom} supprimé"
    try:
        cls = registry.get(driver)
    except KeyError as ex:
        raise Invalide(str(ex)) from ex
    try:
        params = cls.Params(**(json.loads(r["params"]) if r.get("params") else {})).model_dump()
    except Exception as ex:
        raise Invalide(f"params invalides : {ex}") from ex
    profil = None
    if r.get("profil"):
        profil = await ctx.db.scalar(select(ProfilConstructeur).where(ProfilConstructeur.nom == r["profil"]))
        if profil is None:
            raise Invalide(f"profil inconnu : {r['profil']}")
    if cls.methode == "ssh" and profil is None:
        raise Invalide("un switch SSH demande un profil constructeur")
    e = await ctx.db.scalar(select(Equipement).where(Equipement.ip == ip, Equipement.type == cls.type))
    vals = dict(nom=r.get("nom") or ip, methode=cls.methode, driver=cls.name, type=cls.type,
                netmiko_type=r.get("netmiko_type") or None, profil_id=profil.id if profil else None, params=params)
    if e is None:
        ctx.db.add(Equipement(tenant_id=ctx.tenant.id, ip=ip, **vals))
        return "ajout", "secrets à saisir dans l'interface"
    changes = [k for k, v in vals.items() if getattr(e, k) != v]
    if (e.params or {}).get("port_tcp") != params.get("port_tcp"):
        e.cle_ssh = e.cle_ssh_refusee = ""      # une autre machine derrière la même adresse
    for k in changes:
        setattr(e, k, vals[k])
    return ("modification" if changes else "inchange"), ", ".join(changes)
