"""Tâches ponctuelles demandées par le web : jeu d'opérations fermé.

Le web n'atteint jamais les équipements : il dépose une tâche, le worker l'exécute
et écrit le résultat que l'interface relit.
"""
from __future__ import annotations

import asyncio
import dataclasses
import datetime as dt
import logging
import uuid

from sqlalchemy import select
from sqlalchemy.orm import selectinload

from .. import db as dbm
from ..drivers.profil import ProfilModel
from ..drivers.base import DriverError, IdentiteChangee, Unreachable
from ..drivers.ssh import SshParams, SshSecret, detect_type, lire_cle, run_sync
from ..models import TACHE_RETIREE, Borne, Equipement, Journal, Tache
from ..secrets import SecretError
from . import metrics
from .reconcile import connexion, noter_identite, secret_for, semaphore

log = logging.getLogger("quiethive.taches")

TYPES = {"test_connexion", "lister_ports", "detecter", "tester_profil", "localiser", "lister_aps"}
TIMEOUTS = {"detecter": 400}


async def _equip(s, params: dict) -> Equipement:
    e = await s.scalar(select(Equipement).where(Equipement.id == uuid.UUID(params["equipement_id"]))
                       .options(selectinload(Equipement.profil)))
    if e is None:
        raise DriverError("équipement introuvable")
    return e


async def executer(s, t: Tache) -> dict:
    p = t.params or {}
    if t.type in ("test_connexion", "lister_ports", "lister_aps"):
        e = await _equip(s, p)
        async with semaphore(e):
            async with connexion(e) as d:
                if "ports" in d.capabilities or "poe" in d.capabilities:
                    ports = await d.list_ports()
                    return {"ports": [dataclasses.asdict(x) for x in ports]}
                aps = await d.list_aps()
                return {"aps": [dataclasses.asdict(x) for x in aps]}
    if t.type == "detecter":
        e = await _equip(s, p)
        secret = await secret_for(e)
        params = SshParams(**{k: v for k, v in (e.params or {}).items() if k in SshParams.model_fields})
        cle = e.cle_ssh
        if not cle:
            cle = await run_sync(lire_cle, e.ip, params)
            await noter_identite(e, apprise=cle)
        try:
            found = await run_sync(detect_type, e.ip, params, SshSecret(**secret), cle)
        except IdentiteChangee as ex:
            await noter_identite(e, refusee=ex.cle)
            raise
        return {"netmiko_type": found}
    if t.type == "tester_profil":
        e = await _equip(s, p)
        profil = ProfilModel(**p["profil"])
        port, action = p["port"], p.get("action", "etat")
        async with semaphore(e):
            async with connexion(e, profil) as d:
                res: dict = {"etapes": []}
                if action in ("couper", "rallumer"):
                    await d.set_poe(port, action == "rallumer")
                    res["etapes"].append({"commande": "configuration", "sortie": d.last_output})
                out = await d.run(profil.etat.commande.replace("{port}", port))
                res["sortie"] = out
                res["commande"] = profil.etat.commande.replace("{port}", port)
                try:
                    res["etat"] = profil.parse_etat(out)
                except ValueError as ex:
                    res["erreur_expression"] = str(ex)
                if profil.puissance:
                    res["puissance_w"] = profil.parse_puissance(out)
                return res
    if t.type == "localiser":
        b = await s.get(Borne, uuid.UUID(p["borne_id"]), options=[selectinload(Borne.controleur).selectinload(Equipement.profil)])
        if b is None or b.controleur is None or not b.ap_ref:
            raise DriverError("cette borne n'a pas de contrôleur capable de la faire clignoter")
        async with connexion(b.controleur) as d:
            await d.locate(b.ap_ref, int(p.get("secondes", 30)))
        return {"ok": True}
    raise DriverError(f"type de tâche inconnu : {t.type}")


async def traiter(tenant_id: uuid.UUID) -> int:
    """Exécute les tâches en attente d'un tenant ; renvoie le nombre traité."""
    n = 0
    while True:
        async with dbm.session(tenant_id) as s:
            t = await s.scalar(select(Tache).where(Tache.statut == "attente", Tache.type != TACHE_RETIREE).order_by(Tache.created_at)
                               .with_for_update(skip_locked=True).limit(1))
            if t is None:
                return n
            t.statut, t.started_at = "encours", dt.datetime.now(dt.UTC)
            await s.commit()
        n += 1
        async with dbm.session(tenant_id) as s:
            t = await s.get(Tache, t.id)
            try:
                if t.type not in TYPES:
                    raise DriverError("opération non autorisée")
                res = await asyncio.wait_for(executer(s, t), timeout=TIMEOUTS.get(t.type, 90))
                t.statut, t.resultat = "ok", res
            except Unreachable as e:
                t.statut, t.erreur = "erreur", f"Injoignable : {e}"
            except (DriverError, SecretError, ValueError, KeyError) as e:
                t.statut, t.erreur = "erreur", str(e)
            except asyncio.TimeoutError:
                t.statut, t.erreur = "erreur", "délai dépassé"
            except Exception as e:  # noqa: BLE001 — la tâche doit toujours se terminer
                log.exception("tâche %s", t.id)
                t.statut, t.erreur = "erreur", f"erreur interne : {type(e).__name__}"
            t.finished_at = dt.datetime.now(dt.UTC)
            if t.type == "tester_profil" and (t.params or {}).get("action") in ("couper", "rallumer"):
                s.add(Journal(tenant_id=t.tenant_id, categorie="config", action=f"test_profil_{t.params['action']}",
                              origine="test", acteur="worker", utilisateur_id=t.auteur_id,
                              details={"port": t.params.get("port"), "statut": t.statut}))
            metrics.TACHES.labels(t.type, t.statut).inc()
            await s.commit()
