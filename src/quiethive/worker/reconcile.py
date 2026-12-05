"""Boucle de réconciliation : état voulu → lecture de l'état réel → correction de l'écart.

Idempotente : une commande perdue ou un switch redémarré se corrigent au passage suivant.
"""
from __future__ import annotations

import asyncio
import datetime as dt
import logging
import time
import uuid
from collections import defaultdict

from sqlalchemy import insert, or_, select, text, update
from sqlalchemy.orm import selectinload

from .. import db as dbm
from ..drivers import registry
from ..drivers.base import Driver, DriverError, EquipementInfo, Unreachable
from ..models import Alerte, Bail, Borne, Equipement, Journal, ProfilConstructeur, Tenant, mesure
from ..secrets import SecretError, switch_path, vault
from ..services.etat import Voulu, etat_voulu_bornes
from . import metrics

log = logging.getLogger("quiethive.worker")

_sem: dict[uuid.UUID, asyncio.Semaphore] = {}
_secret_cache: dict[str, tuple[float, dict]] = {}
SECRET_TTL = 300


def semaphore(e: Equipement) -> asyncio.Semaphore:
    s = _sem.get(e.id)
    if s is None:
        s = _sem[e.id] = asyncio.Semaphore(max(1, e.max_ops))
    return s


async def secret_for(e: Equipement) -> dict:
    if not e.secret_ref:
        return {}
    key = f"{e.secret_ref}@{e.secret_maj_at}"
    hit = _secret_cache.get(key)
    if hit and time.time() - hit[0] < SECRET_TTL:
        return hit[1]
    data = await vault("worker").read(e.secret_ref)
    _secret_cache[key] = (time.time(), data)
    return data


async def build_driver(e: Equipement, profil_data: dict | None = None) -> Driver:
    cls = registry.get(e.driver)
    profil = profil_data
    netmiko_type = e.netmiko_type
    if profil is None and e.profil is not None:
        profil = e.profil.data
    elif profil is not None:
        netmiko_type = getattr(profil, "netmiko_type", None) or profil.get("netmiko_type")
    info = EquipementInfo(nom=e.nom, ip=e.ip, params=e.params or {}, netmiko_type=netmiko_type, profil=profil)
    return cls(info, await secret_for(e))


# ---------------------------------------------------------------------------
# Baux
# ---------------------------------------------------------------------------
async def prendre_baux(s, worker_id: str, lease_s: int) -> set[uuid.UUID]:
    """Crée les baux manquants puis prend ceux libres ou expirés (FOR UPDATE SKIP LOCKED)."""
    await s.execute(text("""
        INSERT INTO bail (equipement_id, tenant_id, worker_id, expire)
        SELECT e.id, e.tenant_id, NULL, 'epoch' FROM equipement e
        LEFT JOIN bail b ON b.equipement_id = e.id WHERE b.equipement_id IS NULL
        ON CONFLICT DO NOTHING"""))
    now = dt.datetime.now(dt.UTC)
    rows = (await s.scalars(select(Bail).where(
        or_(Bail.expire < now, Bail.worker_id == worker_id)).with_for_update(skip_locked=True))).all()
    for b in rows:
        b.worker_id = worker_id
        b.expire = now + dt.timedelta(seconds=lease_s)
    await s.commit()
    return {b.equipement_id for b in rows}


# ---------------------------------------------------------------------------
# Alertes (en mémoire pendant le passage : la session n'est pas partagée entre tâches)
# ---------------------------------------------------------------------------
class Alertes:
    def __init__(self, s, tenant_id, ouvertes: list[Alerte]):
        self.s, self.tenant_id = s, tenant_id
        self.ouvertes = {a.cle: a for a in ouvertes}

    def ouvrir(self, type_: str, cle: str, message: str, **kw) -> None:
        if cle in self.ouvertes:
            return
        a = Alerte(tenant_id=self.tenant_id, type=type_, cle=cle, message=message, **kw)
        self.s.add(a)
        self.ouvertes[cle] = a
        self.s.add(Journal(tenant_id=self.tenant_id, categorie="alerte", action=f"alerte_{type_}", origine="boucle",
                           acteur="worker", details={"message": message},
                           **{k: v for k, v in kw.items() if k in ("borne_id", "equipement_id")}))

    def fermer(self, cle: str) -> None:
        a = self.ouvertes.pop(cle, None)
        if a is not None:
            a.ouverte = False
            a.resolue_at = dt.datetime.now(dt.UTC)


# ---------------------------------------------------------------------------
# Passage sur un équipement
# ---------------------------------------------------------------------------
class Pass:
    def __init__(self, tenant: Tenant, worker_id: str, alertes: Alertes):
        self.tenant = tenant
        self.al = alertes
        self.worker_id = worker_id
        self.now = dt.datetime.now(dt.UTC)
        self.ctl_cache: dict[uuid.UUID, dict[str, object] | None] = {}

    async def clients_controleur(self, ctl: Equipement) -> dict[str, object] | None:
        if ctl.id in self.ctl_cache:
            return self.ctl_cache[ctl.id]
        res = None
        try:
            async with semaphore(ctl):
                d = await build_driver(ctl)
                async with d:
                    res = {a.ref: a for a in await d.list_aps()}
        except (DriverError, SecretError, KeyError) as e:
            log.info("contrôleur %s : %s", ctl.nom, e)
        self.ctl_cache[ctl.id] = res
        return res

    async def equipement(self, s, e: Equipement, bornes: list[Borne], voulu: dict[uuid.UUID, Voulu]) -> None:
        t0 = time.perf_counter()
        poe = [b for b in bornes if b.pilotage == "poe" and b.switch_id == e.id and b.port]
        radio = [b for b in bornes if b.pilotage == "radio" and b.controleur_id == e.id and b.ap_ref]
        if not poe and not radio:
            return
        cle_inj = f"injoignable:{e.id}"
        try:
            async with semaphore(e):
                d = await build_driver(e)
                async with d:
                    if poe:
                        await self._poe(s, e, d, poe, voulu)
                    if radio:
                        await self._radio(s, e, d, radio, voulu)
            if e.etat != "ok":
                s.add(Journal(tenant_id=e.tenant_id, categorie="etat", action="equipement_joignable",
                              origine="boucle", acteur="worker", equipement_id=e.id, details={"equipement": e.nom}))
            e.etat, e.derniere_vue, e.derniere_erreur = "ok", self.now, None
            self.al.fermer(cle_inj)
            self.al.fermer(f"erreur:{e.id}")
        except Unreachable as ex:
            await self._injoignable(s, e, poe + radio, str(ex))
        except (DriverError, SecretError, KeyError) as ex:
            e.derniere_erreur = str(ex)[:500]
            log.warning("équipement %s : %s", e.nom, ex)
            self.al.ouvrir("ecart", f"erreur:{e.id}", f"{e.nom} : erreur de pilotage ({ex})", equipement_id=e.id)
        finally:
            metrics.LOOP_EQUIP.observe(time.perf_counter() - t0)

    async def _injoignable(self, s, e: Equipement, bornes: list[Borne], err: str) -> None:
        if e.etat != "injoignable":
            s.add(Journal(tenant_id=e.tenant_id, categorie="etat", action="equipement_injoignable",
                          origine="boucle", acteur="worker", equipement_id=e.id,
                          details={"equipement": e.nom, "erreur": err}))
        e.etat, e.derniere_erreur = "injoignable", err[:500]
        for b in bornes:
            b.etat = "injoignable"
        self.al.ouvrir("injoignable", f"injoignable:{e.id}", f"{e.nom} ({e.ip}) est injoignable : {err}",
                       equipement_id=e.id)

    def _journal_etat(self, s, b: Borne, on: bool, v: Voulu, correction: bool, details: dict) -> None:
        origine = "boucle" if correction else {"clic": "clic", "api": "api", "creneau": "creneau",
                                               "test": "test", "plage": "plage"}.get(v.cause, "fin")
        s.add(Journal(tenant_id=b.tenant_id, categorie="etat", action="allumage" if on else "extinction",
                      origine=origine, acteur="worker", borne_id=b.id, equipement_id=b.switch_id,
                      details={"borne": b.libelle, **details}))
        if correction:
            metrics.CORRECTIONS.inc()

    async def _poe(self, s, e: Equipement, d: Driver, bornes: list[Borne], voulu: dict[uuid.UUID, Voulu]) -> None:
        ports = [b.port for b in bornes]
        lus = await d.read_ports(ports)
        for b in bornes:
            v = voulu.get(b.id, Voulu(False, "aucun"))
            reel = lus[b.port].poe
            correction = False
            if reel is None:
                raise DriverError(f"état du port {b.port} illisible")
            if reel != v.on:
                correction = b.etat_voulu is None or b.etat_voulu == v.on   # rien n'a été demandé : écart corrigé
                try:
                    await d.set_poe(b.port, v.on)
                except DriverError as ex:
                    self.al.ouvrir("ecart", f"ecart:{b.id}", f"{b.libelle} : écart non corrigé ({ex})",
                                   borne_id=b.id, equipement_id=e.id)
                    metrics.ECARTS.inc()
                    raise
                self._journal_etat(s, b, v.on, v, correction,
                                   {"port": b.port, "equipement": e.nom, "avant": reel})
                reel = v.on
                if v.on:
                    b.allume_depuis = self.now
            elif v.on and b.allume_depuis is None:
                b.allume_depuis = self.now
            self.al.fermer(f"ecart:{b.id}")
            if v.hors_plage and reel:
                self.al.ouvrir("hors_plage", f"hors_plage:{b.id}", f"{b.libelle} émet hors plage autorisée",
                               borne_id=b.id)
            else:
                self.al.fermer(f"hors_plage:{b.id}")
            b.etat_voulu, b.etat_reel, b.derniere_lecture = v.on, reel, self.now
            b.puissance_mesuree = lus[b.port].puissance_w
            await self._etat_affiche(b, reel, lus[b.port].statut)

    async def _radio(self, s, e: Equipement, d: Driver, bornes: list[Borne], voulu: dict[uuid.UUID, Voulu]) -> None:
        for b in bornes:
            v = voulu.get(b.id, Voulu(False, "aucun"))
            st = await d.ap_status(b.ap_ref)
            reel = bool(st.radio) and st.en_ligne
            if bool(st.radio) != v.on:
                correction = b.etat_voulu is None or b.etat_voulu == v.on   # rien n'a été demandé : écart corrigé
                await d.set_radio(b.ap_ref, v.on)
                self._journal_etat(s, b, v.on, v, correction, {"radio": True, "equipement": e.nom})
                reel = v.on and st.en_ligne
                if v.on:
                    b.allume_depuis = self.now
            b.etat_voulu, b.etat_reel, b.derniere_lecture = v.on, bool(reel or (v.on and st.en_ligne)), self.now
            b.clients = (st.clients or 0) if reel else (0 if st.en_ligne else None)
            b.etat = ("actif" if st.en_ligne else "demarrage") if v.on else "eteint"

    async def _etat_affiche(self, b: Borne, on: bool, statut: str | None) -> None:
        if not on:
            b.etat, b.clients, b.allume_depuis = "eteint", None, None
            return
        if b.allume_depuis is None:
            b.allume_depuis = self.now
        en_ligne: bool | None = None
        if b.controleur_id and b.ap_ref and b.controleur is not None:
            aps = await self.clients_controleur(b.controleur)
            ap = aps.get(b.ap_ref) if aps else None
            if ap is not None:
                en_ligne = ap.en_ligne
                b.clients = ap.clients if ap.en_ligne else None
        if en_ligne is None:
            depuis = (self.now - b.allume_depuis).total_seconds()
            en_ligne = depuis >= self.tenant.demarrage_s and statut in (None, "delivering")
        b.etat = "actif" if en_ligne else "demarrage"


async def mesurer(s, bornes: list[Borne], minutes: int) -> None:
    now = dt.datetime.now(dt.UTC)
    rows = []
    for b in bornes:
        if b.etat_reel and b.etat in ("actif", "demarrage") and (
                b.derniere_mesure is None or (now - b.derniere_mesure).total_seconds() >= minutes * 60 - 5):
            rows.append({"tenant_id": b.tenant_id, "borne_id": b.id, "ts": now, "clients": b.clients,
                         "puissance_w": b.puissance_mesuree})
            b.derniere_mesure = now
    if rows:
        await s.execute(insert(mesure), rows)


async def passage_tenant(tenant: Tenant, worker_id: str, lease_s: int, measure_min: int,
                         seulement: set[uuid.UUID] | None = None) -> None:
    """Un passage complet sur les équipements du tenant dont ce worker tient le bail."""
    async with dbm.session(tenant.id) as s:
        mine = await prendre_baux(s, worker_id, lease_s)
        if seulement is not None:
            mine &= seulement
        if not mine:
            return
        now = dt.datetime.now(dt.UTC)
        voulu = await etat_voulu_bornes(s, tenant, now)
        equips = (await s.scalars(select(Equipement).where(Equipement.id.in_(mine))
                                  .options(selectinload(Equipement.profil)))).all()
        bornes = (await s.scalars(select(Borne).options(selectinload(Borne.controleur).selectinload(Equipement.profil)))).all()
        par_equip: dict[uuid.UUID, list[Borne]] = defaultdict(list)
        for b in bornes:
            if b.pilotage == "poe" and b.switch_id:
                par_equip[b.switch_id].append(b)
            elif b.pilotage == "radio" and b.controleur_id:
                par_equip[b.controleur_id].append(b)
        ouvertes = (await s.scalars(select(Alerte).where(Alerte.ouverte.is_(True)))).all()
        p = Pass(tenant, worker_id, Alertes(s, tenant.id, list(ouvertes)))
        # les sessions SQLAlchemy ne sont pas partagées entre tâches : I/O en parallèle,
        # écritures en base ensuite, dans la même session.
        await asyncio.gather(*(p.equipement(s, e, par_equip.get(e.id, []), voulu) for e in equips))
        await mesurer(s, [b for b in bornes if (b.switch_id in mine or b.controleur_id in mine)], measure_min)
        await s.commit()
        metrics.update_tenant(tenant.slug, equips, bornes)
