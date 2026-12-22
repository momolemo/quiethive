"""Boucle de réconciliation : état voulu → lecture de l'état réel → correction de l'écart.

Idempotente : une commande perdue ou un switch redémarré se corrigent au passage suivant.
"""
from __future__ import annotations

import asyncio
import datetime as dt
import logging
import time
import uuid
from contextlib import asynccontextmanager

from sqlalchemy import insert, or_, select, text, update
from sqlalchemy.orm import selectinload

from .. import db as dbm
from ..drivers import registry
from ..drivers.base import Driver, DriverError, EquipementInfo, IdentiteChangee, Unreachable, empreinte
from ..models import TACHE_RETIREE, Alerte, Bail, Borne, Equipement, Journal, Tache, Tenant, mesure
from ..secrets import SecretError, vault
from ..services import releves
from ..services.etat import Voulu, etat_voulu_bornes
from . import metrics

log = logging.getLogger("quiethive.worker")

_sem: dict[uuid.UUID, asyncio.Semaphore] = {}
_secret_cache: dict[str, tuple[float, dict]] = {}
SECRET_TTL = 300
PASSAGE_MAX_S = 120                         # un équipement qui traîne ne garde pas son tour indéfiniment
RETIREE_MAX = dt.timedelta(days=2)          # on cesse d'essayer d'éteindre le port d'une borne supprimée
_verrous: dict[uuid.UUID, asyncio.Lock] = {}
_en_attente: set[uuid.UUID] = set()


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
    info = EquipementInfo(nom=e.nom, ip=e.ip, params=e.params or {}, netmiko_type=netmiko_type, profil=profil,
                          cle_ssh=e.cle_ssh or "")
    return cls(info, await secret_for(e))


@asynccontextmanager
async def connexion(e: Equipement, profil_data: dict | None = None):
    """Driver connecté à l'équipement. Retient son identité SSH à la première connexion, et celle qu'il présente si
    elle a changé (un admin décidera)."""
    d = await build_driver(e, profil_data)
    try:
        async with d:
            yield d
    except IdentiteChangee as ex:
        await noter_identite(e, refusee=ex.cle)
        raise
    finally:
        if d.cle_apprise:
            await noter_identite(e, apprise=d.cle_apprise)


async def noter_identite(e: Equipement, apprise: str = "", refusee: str = "") -> None:
    """Dans sa propre transaction, et seulement si l'équipement n'a pas changé d'adresse ou d'identité entre-temps."""
    async with dbm.session(e.tenant_id) as s:
        q = update(Equipement).where(Equipement.id == e.id, Equipement.ip == e.ip, Equipement.params == (e.params or {}))
        if apprise:
            r = await s.execute(q.where(Equipement.cle_ssh == "").values(cle_ssh=apprise, cle_ssh_refusee=""))
            if r.rowcount:
                s.add(Journal(tenant_id=e.tenant_id, categorie="config", action="identite_retenue", origine="boucle",
                              acteur="worker", equipement_id=e.id,
                              details={"nom": e.nom, "empreinte": empreinte(apprise)}))
        else:
            await s.execute(q.where(Equipement.cle_ssh == e.cle_ssh).values(cle_ssh_refusee=refusee))
        await s.commit()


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
        self.ouvertes: dict[str, Alerte] = {}
        for a in ouvertes:
            if a.cle in self.ouvertes:      # doublon laissé par deux passages simultanés : la plus ancienne suffit
                a.ouverte, a.resolue_at = False, dt.datetime.now(dt.UTC)
            else:
                self.ouvertes[a.cle] = a

    def ouvrir(self, type_: str, cle: str, message: str, **kw) -> None:
        if cle in self.ouvertes:
            return
        a = Alerte(tenant_id=self.tenant_id, type=type_, cle=cle, message=message, **kw)
        self.s.add(a)
        self.ouvertes[cle] = a
        self.s.add(Journal(tenant_id=self.tenant_id, categorie="alerte", action=f"alerte_{type_}", origine="boucle",
                           acteur="worker", details={"message": message},
                           **{k: v for k, v in kw.items() if k in ("borne_id", "equipement_id")}))

    def ouverte(self, cle: str) -> bool:
        return cle in self.ouvertes

    def fermer(self, cle: str) -> None:
        a = self.ouvertes.pop(cle, None)
        if a is not None:
            a.ouverte = False
            a.resolue_at = dt.datetime.now(dt.UTC)


# ---------------------------------------------------------------------------
# Passage sur un équipement
# ---------------------------------------------------------------------------
class Pass:
    def __init__(self, tenant: Tenant, measure_min: int):
        self.tenant = tenant
        self.measure_min = measure_min
        self.ctl_cache: dict[uuid.UUID, dict[str, object] | None] = {}

    async def clients_controleur(self, ctl: Equipement) -> dict[str, object] | None:
        if ctl.id in self.ctl_cache:
            return self.ctl_cache[ctl.id]
        res = None
        try:
            async with semaphore(ctl):
                async with connexion(ctl) as d:
                    res = {a.ref: a for a in await d.list_aps()}
        except (DriverError, SecretError, KeyError) as e:
            log.info("contrôleur %s : %s", ctl.nom, e)
        self.ctl_cache[ctl.id] = res
        return res

    async def equipement(self, eid: uuid.UUID) -> None:
        """Un seul passage à la fois par équipement, qui relit tout une fois son tour venu : sinon un passage
        commencé avant un clic remettrait l'ancien état après lui."""
        verrou = _verrous.setdefault(eid, asyncio.Lock())
        if verrou.locked():
            if eid in _en_attente:
                return          # un passage attend déjà son tour : il lira aussi cette demande
            _en_attente.add(eid)
            try:
                await verrou.acquire()
            finally:
                _en_attente.discard(eid)
        else:
            await verrou.acquire()
        t0 = time.perf_counter()
        try:
            await self._equipement(eid)
        except Exception:       # une erreur imprévue sur un équipement ne prive pas les autres de leur passage
            log.exception("passage sur l'équipement %s", eid)
        finally:
            verrou.release()
            metrics.LOOP_EQUIP.observe(time.perf_counter() - t0)

    async def _equipement(self, eid: uuid.UUID) -> None:
        async with dbm.session(self.tenant.id) as s:
            e = await s.get(Equipement, eid, options=[selectinload(Equipement.profil)])
            if e is None:
                return
            await s.commit()
            async with semaphore(e):
                bornes = (await s.scalars(select(Borne).where(or_(Borne.switch_id == eid, Borne.controleur_id == eid))
                                          .options(selectinload(Borne.controleur).selectinload(Equipement.profil))
                                          .order_by(Borne.libelle).execution_options(populate_existing=True))).all()
                poe = [b for b in bornes if b.pilotage == "poe" and b.switch_id == eid and b.port]
                radio = [b for b in bornes if b.pilotage == "radio" and b.controleur_id == eid and b.ap_ref]
                retires = (await s.scalars(select(Tache).where(
                    Tache.type == TACHE_RETIREE, Tache.statut == "attente",
                    Tache.params["equipement_id"].astext == str(eid)))).all()
                if not poe and not radio and not retires:
                    return
                voulu = await etat_voulu_bornes(s, self.tenant, dt.datetime.now(dt.UTC))
                al = Alertes(s, self.tenant.id, list((await s.scalars(select(Alerte).where(
                    Alerte.ouverte.is_(True), or_(Alerte.equipement_id == eid,
                                                  Alerte.borne_id.in_([b.id for b in poe + radio])))
                    .order_by(Alerte.created_at))).all()))
                await s.commit()        # rend la connexion à la base pendant les échanges avec l'équipement
                await PassEquipement(self, s, al).executer(e, poe, radio, retires, voulu)
                if not await _oublier_supprimes(s, e, bornes):
                    return
                await mesurer(s, [b for b in poe + radio if b in s], self.measure_min)
                await s.commit()


async def _oublier_supprimes(s, e: Equipement, bornes: list[Borne]) -> bool:
    """Bornes supprimées pendant l'échange avec l'équipement : sans les écarter, l'écriture échouerait pour toutes,
    journal compris. Les autres sont verrouillées jusqu'à la fin de l'écriture. Faux si l'équipement a disparu."""
    with s.no_autoflush:
        if not await s.scalar(select(Equipement.id).where(Equipement.id == e.id).with_for_update(key_share=True)):
            s.expunge_all()
            return False
        restent = set((await s.scalars(select(Borne.id).where(Borne.id.in_([b.id for b in bornes]))
                                       .order_by(Borne.id).with_for_update())).all())
        for b in bornes:
            if b.id not in restent:
                s.expunge(b)
    return True


class PassEquipement:
    """Échanges avec un équipement et leurs conséquences (état des bornes, journal, alertes)."""

    def __init__(self, p: Pass, s, al: Alertes):
        self.p, self.s, self.al = p, s, al
        self.tenant, self.now = p.tenant, dt.datetime.now(dt.UTC)

    async def executer(self, e: Equipement, poe: list[Borne], radio: list[Borne], retires: list[Tache],
                       voulu: dict[uuid.UUID, Voulu]) -> None:
        s = self.s
        try:
            async with asyncio.timeout(PASSAGE_MAX_S):
                async with connexion(e) as d:
                    if poe:
                        await self._poe(s, e, d, poe, voulu)
                    if radio:
                        await self._radio(s, e, d, radio, voulu)
                    for t in retires:
                        await self._retiree(s, e, d, t, {b.port for b in poe} | {b.ap_ref for b in radio})
            if e.etat != "ok":
                s.add(Journal(tenant_id=e.tenant_id, ts=dt.datetime.now(dt.UTC), categorie="etat",
                              action="equipement_joignable", origine="boucle", acteur="worker", equipement_id=e.id,
                              details={"equipement": e.nom}))
            e.etat, e.derniere_vue, e.derniere_erreur = "ok", self.now, None
            for cle in ("injoignable", "erreur", "identite"):
                self.al.fermer(f"{cle}:{e.id}")
            if e.cle_ssh_refusee:       # il présente de nouveau l'identité connue
                e.cle_ssh_refusee = ""
        except Unreachable as ex:
            self._injoignable(s, e, poe + radio, str(ex), voulu)
        except IdentiteChangee as ex:
            e.derniere_erreur = str(ex)[:500]
            log.warning("équipement %s : %s", e.nom, ex)
            self.al.ouvrir("ecart", f"identite:{e.id}", f"{e.nom} ({e.ip}) : {ex}", equipement_id=e.id)
            for cle in ("injoignable", "erreur"):
                self.al.fermer(f"{cle}:{e.id}")
            self._hors_horaires(poe + radio, voulu, f"{e.nom} : identité non reconnue", e)
        except (DriverError, SecretError, KeyError, TimeoutError) as ex:
            msg = f"passage interrompu après {PASSAGE_MAX_S} s" if isinstance(ex, TimeoutError) else str(ex)
            e.derniere_erreur = msg[:500]
            log.warning("équipement %s : %s", e.nom, msg)
            self.al.ouvrir("ecart", f"erreur:{e.id}", f"{e.nom} : erreur de pilotage ({msg})", equipement_id=e.id)
            self._hors_horaires(poe + radio, voulu, f"{e.nom} : erreur de pilotage", e)

    def _injoignable(self, s, e: Equipement, bornes: list[Borne], err: str, voulu: dict[uuid.UUID, Voulu]) -> None:
        if e.etat != "injoignable":
            s.add(Journal(tenant_id=e.tenant_id, ts=dt.datetime.now(dt.UTC), categorie="etat",
                          action="equipement_injoignable", origine="boucle", acteur="worker", equipement_id=e.id,
                          details={"equipement": e.nom, "erreur": err}))
        e.etat, e.derniere_erreur = "injoignable", err[:500]
        for b in bornes:
            b.etat = "injoignable"
        self.al.ouvrir("injoignable", f"injoignable:{e.id}", f"{e.nom} ({e.ip}) est injoignable : {err}",
                       equipement_id=e.id)
        self._hors_horaires(bornes, voulu, f"{e.nom} est injoignable", e)

    def _hors_horaires(self, bornes: list[Borne], voulu: dict[uuid.UUID, Voulu], raison: str, e: Equipement) -> None:
        """Équipement hors de contrôle : une borne vue allumée émet sans doute encore après la fin des horaires."""
        for b in bornes:
            v = voulu.get(b.id)
            if v is None:
                continue
            if b.etat_reel and not v.on and v.hors_horaires:
                self.al.ouvrir("hors_plage", f"hors_plage:{b.id}",
                               f"{b.libelle} était allumée au dernier relevé et ne peut pas être éteinte ({raison})",
                               borne_id=b.id, equipement_id=e.id)
            else:
                self.al.fermer(f"hors_plage:{b.id}")

    def _journal_etat(self, s, b: Borne, on: bool, v: Voulu, correction: bool, details: dict) -> None:
        origine = "boucle" if correction else {"clic": "clic", "api": "api", "creneau": "creneau",
                                               "test": "test", "plage": "plage"}.get(v.cause, "fin")
        s.add(Journal(tenant_id=b.tenant_id, ts=dt.datetime.now(dt.UTC), categorie="etat",
                      action="allumage" if on else "extinction",
                      origine=origine, acteur="worker", borne_id=b.id, equipement_id=b.switch_id,
                      details={"borne": b.libelle, **details}))
        if correction:
            metrics.CORRECTIONS.inc()

    def _correction(self, b: Borne, v: Voulu) -> bool:
        """Écart que personne n'a demandé (port changé à la main, switch redémarré), et non une demande en retard."""
        return (b.etat_voulu is None or b.etat_voulu == v.on) and not self.al.ouverte(f"ecart:{b.id}") \
            and not self.al.ouverte(f"hors_plage:{b.id}")

    def _echec(self, b: Borne, v: Voulu, e: Equipement, reel: bool | None, quoi: str) -> None:
        """Une borne en échec ne bloque pas les autres : une alerte pour elle, et on continue."""
        metrics.ECARTS.inc()
        log.warning("équipement %s, borne %s : %s", e.nom, b.libelle, quoi)
        allumee = reel if reel is not None else b.etat_reel
        hors = bool(allumee) and not v.on and v.hors_horaires
        type_, autre = ("hors_plage", "ecart") if hors else ("ecart", "hors_plage")
        # ouvrir avant de fermer : l'une des deux reste ouverte tant que la borne est en échec
        self.al.ouvrir(type_, f"{type_}:{b.id}", f"{b.libelle} : {quoi}", borne_id=b.id, equipement_id=e.id)
        self.al.fermer(f"{autre}:{b.id}")
        if reel is None or v.on:
            b.etat = "injoignable"
        if reel is not None:
            b.etat_voulu, b.etat_reel, b.derniere_lecture = v.on, reel, self.now

    def _retablie(self, b: Borne) -> None:
        self.al.fermer(f"ecart:{b.id}")
        self.al.fermer(f"hors_plage:{b.id}")

    async def _poe(self, s, e: Equipement, d: Driver, bornes: list[Borne], voulu: dict[uuid.UUID, Voulu]) -> None:
        lus, erreurs = await d.lire_ports([b.port for b in bornes])
        for b in bornes:
            v = voulu.get(b.id, Voulu(False, "aucun"))
            lu = lus.get(b.port)
            if lu is None or lu.poe is None:
                self._echec(b, v, e, None, f"état du port {b.port} illisible"
                            + (f" ({erreurs[b.port]})" if b.port in erreurs else ""))
                continue
            reel = lu.poe
            if reel != v.on:
                correction = self._correction(b, v)
                try:
                    await d.set_poe(b.port, v.on)
                except Unreachable:
                    raise
                except DriverError as ex:
                    self._echec(b, v, e, reel, f"écart non corrigé ({ex})")
                    continue
                self._journal_etat(s, b, v.on, v, correction, {"port": b.port, "equipement": e.nom, "avant": reel})
                reel = v.on
                if v.on:
                    b.allume_depuis = self.now
            elif v.on and b.allume_depuis is None:
                b.allume_depuis = self.now
            self._retablie(b)
            b.etat_voulu, b.etat_reel, b.derniere_lecture = v.on, reel, self.now
            b.puissance_mesuree = lu.puissance_w
            await self._etat_affiche(b, reel, lu.statut)

    async def _radio(self, s, e: Equipement, d: Driver, bornes: list[Borne], voulu: dict[uuid.UUID, Voulu]) -> None:
        etats, erreurs = {}, {}
        for b in bornes:
            try:
                etats[b.id] = await d.ap_status(b.ap_ref)
            except Unreachable:
                raise
            except DriverError as ex:
                erreurs[b.id] = ex
        if not etats:
            raise next(iter(erreurs.values()))
        for b in bornes:
            v = voulu.get(b.id, Voulu(False, "aucun"))
            st = etats.get(b.id)
            if st is None:
                self._echec(b, v, e, None, f"état illisible ({erreurs[b.id]})")
                continue
            reel = bool(st.radio) and st.en_ligne
            if bool(st.radio) != v.on:
                correction = self._correction(b, v)
                try:
                    await d.set_radio(b.ap_ref, v.on)
                except Unreachable:
                    raise
                except DriverError as ex:
                    self._echec(b, v, e, reel, f"écart non corrigé ({ex})")
                    continue
                self._journal_etat(s, b, v.on, v, correction, {"radio": True, "equipement": e.nom})
                reel = v.on and st.en_ligne
                if v.on:
                    b.allume_depuis = self.now
            self._retablie(b)
            b.etat_voulu, b.etat_reel, b.derniere_lecture = v.on, bool(reel or (v.on and st.en_ligne)), self.now
            b.clients = (st.clients or 0) if reel else (0 if st.en_ligne else None)
            b.etat = ("actif" if st.en_ligne else "demarrage") if v.on else "eteint"

    async def _retiree(self, s, e: Equipement, d: Driver, t: Tache, pilotes: set[str | None]) -> None:
        """Borne supprimée ou changée de port : son ancien port est éteint une dernière fois, sinon il émettrait
        sans que personne ne le pilote. En cas d'échec, la tâche reste en attente et sera rejouée."""
        port, ap = t.params.get("port"), t.params.get("ap_ref")
        nom, cle = t.params.get("borne") or port or ap, f"retiree:{t.id}"
        now = dt.datetime.now(dt.UTC)
        if (port or ap) not in pilotes:       # sinon une autre borne a repris la place : elle est pilotée normalement
            try:
                allume = (await d.read_ports([port]))[port].poe if port else (await d.ap_status(ap)).radio
                if allume:
                    await (d.set_poe(port, False) if port else d.set_radio(ap, False))
                    s.add(Journal(tenant_id=e.tenant_id, ts=now, categorie="etat", action="borne_retiree_eteinte",
                                  origine="boucle", acteur="worker", equipement_id=e.id,
                                  details={"borne": nom, "port": port or ap, "equipement": e.nom}))
            except Unreachable:
                raise
            except DriverError as ex:
                t.erreur = str(ex)[:500]
                if now - t.created_at > RETIREE_MAX:
                    t.statut, t.finished_at = "erreur", now
                    self.al.fermer(cle)
                else:
                    self.al.ouvrir("ecart", cle, f"{nom} (borne retirée) n'a pas pu être éteinte : {ex}",
                                   equipement_id=e.id)
                return
        t.statut, t.erreur, t.finished_at = "ok", None, now
        self.al.fermer(cle)

    async def _etat_affiche(self, b: Borne, on: bool, statut: str | None) -> None:
        if not on:
            b.etat, b.clients, b.allume_depuis = "eteint", None, None
            return
        if b.allume_depuis is None:
            b.allume_depuis = self.now
        en_ligne: bool | None = None
        if b.controleur_id and b.ap_ref and b.controleur is not None:
            aps = await self.p.clients_controleur(b.controleur)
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


async def _reste_allume(s) -> bool:
    """Collectivité suspendue : reste-t-il une borne à éteindre ?"""
    return bool(await s.scalar(select(Borne.id).where(Borne.etat_reel.is_(True)).limit(1)))


async def passage_tenant(tenant: Tenant, worker_id: str, lease_s: int, measure_min: int,
                         seulement: set[uuid.UUID] | None = None) -> None:
    """Un passage complet sur les équipements du tenant dont ce worker tient le bail."""
    async with dbm.session(tenant.id) as s:
        if not tenant.actif and not await _reste_allume(s):
            return
        avant = await releves.derniers_passages(s)
        mine = await prendre_baux(s, worker_id, lease_s)
        releves.noter_reprise(s, tenant.id, avant, mine, dt.datetime.now(dt.UTC))
        if seulement is not None:
            mine &= seulement
        if not mine:
            return
        await s.commit()
    p = Pass(tenant, measure_min)
    await asyncio.gather(*(p.equipement(eid) for eid in mine))
    async with dbm.session(tenant.id) as s:
        metrics.update_tenant(tenant.slug, (await s.scalars(select(Equipement))).all(),
                              (await s.scalars(select(Borne))).all())
