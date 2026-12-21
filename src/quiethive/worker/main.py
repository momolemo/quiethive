"""Processus worker : boucle de réconciliation, tâches, mesures, agrégats de nuit, alertes."""
from __future__ import annotations

import asyncio
import datetime as dt
import logging
import os
import signal
import smtplib
import socket
import threading
import time
import uuid
from email.message import EmailMessage

import psycopg
from prometheus_client import start_http_server
from sqlalchemy import delete, func, select, text
from sqlalchemy.exc import OperationalError

from .. import certificat
from .. import db as dbm
from ..config import settings
from ..drivers import ssh as ssh_driver
from ..models import AgregatJour, Alerte, Journal, Tenant, Utilisateur
from ..services import admin, alertes_texte, calendrier, rapport, stats
from ..services.ctx import Ctx
from ..services.salles import CANAL_RECONCILE
from ..services.temps import local
from ..web.site import url_tenant
from . import metrics, taches
from .reconcile import passage_tenant

log = logging.getLogger("quiethive.worker")
CANAL_TACHE = "qh_tache"
LOCK_NUIT = 7_331_001
BLOCAGE_MAX_S = 900         # boucle figée : le processus s'arrête, Docker le relance
RATTRAPAGE_J = 62           # agrégats recalculés après une longue panne
RAPPORT_JUSQU_AU = 5        # le rapport mensuel part le 1er ; s'il a échoué, nouvel essai chaque nuit jusqu'au 5


class Worker:
    def __init__(self) -> None:
        cfg = settings()
        self.cfg = cfg
        self.id = cfg.qh_worker_id or f"{socket.gethostname()}-{os.getpid()}"
        self.wake: dict[uuid.UUID, asyncio.Event] = {}
        self.tache_evt = asyncio.Event()
        self._cert_averti: dt.date | None = None
        self.stop = asyncio.Event()
        self.postgres_ok = True
        self.tour = time.monotonic()        # dernier tour de boucle, réussi ou non

    async def tenants(self, suspendus: bool = False) -> list[Tenant]:
        """Collectivités actives ; avec `suspendus`, toutes (leurs bornes encore allumées sont à éteindre)."""
        async with dbm.session() as s:
            q = select(Tenant).order_by(Tenant.slug)
            return list((await s.scalars(q if suspendus else q.where(Tenant.actif.is_(True)))).all())

    # -- boucle principale -------------------------------------------------------
    async def boucle(self) -> None:
        while not self.stop.is_set():
            t0 = time.perf_counter()
            self.tour = time.monotonic()
            try:
                ts = await self.tenants(suspendus=True)
                self.postgres_ok = True
                reussis = await asyncio.gather(*(self.passage(t) for t in ts))
                if any(reussis) or not ts:
                    metrics.DERNIER_PASSAGE.set_to_current_time()
            except (OSError, psycopg.OperationalError, OperationalError) as e:
                # Mode dégradé : sans base, on ne touche à rien.
                if self.postgres_ok:
                    log.error("Postgres injoignable, aucune action sur les bornes : %s", e)
                self.postgres_ok = False
            except Exception:
                log.exception("passage de la boucle")
            metrics.LOOP.observe(time.perf_counter() - t0)
            await self._attendre(self.cfg.qh_loop_seconds)

    async def _attendre(self, secondes: float) -> None:
        try:
            await asyncio.wait_for(self.stop.wait(), timeout=secondes)
        except asyncio.TimeoutError:
            pass

    async def passage(self, t: Tenant) -> bool:
        try:
            await passage_tenant(t, self.id, self.cfg.qh_lease_seconds, self.cfg.qh_measure_minutes)
            return True
        except Exception:
            log.exception("passage tenant %s", t.slug)
            return False

    def surveiller_boucle(self) -> None:
        """Fil à part : si la boucle est figée (appel bloquant), rien d'autre dans le processus ne s'en rendrait
        compte. On s'arrête net pour être relancé ; les baux expirent et les états sont relus."""
        while not self.stop.is_set():
            if time.monotonic() - self.tour > BLOCAGE_MAX_S:
                log.critical("boucle figée depuis plus de %d min : arrêt du processus", BLOCAGE_MAX_S // 60)
                os._exit(1)
            time.sleep(15)

    # -- passage immédiat sur clic (LISTEN/NOTIFY) ----------------------------
    async def ecoute(self) -> None:
        while not self.stop.is_set():
            try:
                async with await psycopg.AsyncConnection.connect(dbm.raw_dsn(), autocommit=True) as conn:
                    await conn.execute(f"LISTEN {CANAL_RECONCILE}")
                    await conn.execute(f"LISTEN {CANAL_TACHE}")
                    log.info("écoute LISTEN/NOTIFY active")
                    async for n in conn.notifies():
                        try:
                            tid = uuid.UUID(n.payload)
                        except ValueError:
                            continue
                        if n.channel == CANAL_RECONCILE:
                            asyncio.create_task(self.immediat(tid))
                        else:
                            asyncio.create_task(self.taches(tid))
            except Exception as e:
                log.warning("LISTEN interrompu (%s), reprise dans 5 s", e)
                await self._attendre(5)

    async def immediat(self, tenant_id: uuid.UUID) -> None:
        async with dbm.session() as s:
            t = await s.get(Tenant, tenant_id)
        if t is not None:
            await self.passage(t)

    async def taches(self, tenant_id: uuid.UUID) -> None:
        try:
            await taches.traiter(tenant_id)
        except Exception:
            log.exception("tâches du tenant %s", tenant_id)

    async def balayage_taches(self) -> None:
        """Rattrape les tâches dont la notification aurait été perdue."""
        while not self.stop.is_set():
            try:
                for t in await self.tenants():
                    await self.taches(t.id)
            except Exception:
                log.exception("balayage des tâches")
            await self._attendre(15)

    # -- tâches uniques de nuit --------------------------------------------------
    async def nuit(self) -> None:
        dernier: dt.date | None = None
        while not self.stop.is_set():
            now = local(dt.datetime.now(dt.UTC))
            if now.hour >= 1 and dernier != now.date():
                try:
                    if await self.travaux_nuit(now.date()):
                        dernier = now.date()
                except Exception:
                    log.exception("travaux de nuit")
            await self._attendre(300)

    async def travaux_nuit(self, aujourd_hui: dt.date) -> bool:
        async with dbm.engine().connect() as conn:
            got = (await conn.execute(text("SELECT pg_try_advisory_lock(:k)"), {"k": LOCK_NUIT})).scalar()
            if not got:
                return False
            try:
                await conn.execute(text("SELECT qh_ensure_mesure_partition(now()::date)"))
                await conn.execute(text("SELECT qh_ensure_mesure_partition((now() + interval '1 month')::date)"))
                await conn.commit()
                for t in await self.tenants():
                    try:        # une collectivité en erreur ne prive pas les suivantes, ni ne fait tout recommencer
                        await self.agregats_tenant(t, aujourd_hui)
                        if t.rapport_mensuel and aujourd_hui.day <= RAPPORT_JUSQU_AU:
                            await self.rapports_mensuels(t, aujourd_hui)
                    except Exception:
                        log.exception("travaux de nuit de %s", t.slug)
                keep = max([t.retention_mesures_j for t in await self.tenants()] + [31])
                await conn.execute(text("SELECT qh_drop_old_mesure_partitions(:m)"), {"m": keep // 30 + 1})
                await conn.commit()
                log.info("travaux de nuit terminés")
            finally:
                await conn.execute(text("SELECT pg_advisory_unlock(:k)"), {"k": LOCK_NUIT})
                await conn.commit()
        return True

    async def agregats_tenant(self, t: Tenant, aujourd_hui: dt.date) -> None:
        async with dbm.session(t.id) as s:
            # recalcule les 3 derniers jours, ou tout ce qui manque depuis le dernier agrégat (worker arrêté)
            dernier = await s.scalar(select(func.max(AgregatJour.jour)))
            manque = (aujourd_hui - dernier).days - 1 if dernier else 0
            for k in range(min(max(3, manque), RATTRAPAGE_J), 0, -1):
                await stats.enregistrer_jour(s, t, aujourd_hui - dt.timedelta(days=k))
            limite = dt.datetime.now(dt.UTC) - dt.timedelta(days=t.retention_journal_j)
            await s.execute(delete(Journal).where(Journal.ts < limite))
            await s.execute(text("DELETE FROM tache WHERE finished_at < now() - interval '7 days'"))
            await s.commit()
            # droits temporaires arrivés à leur fin (remplaçants)
            n = await admin.expirer_droits(Ctx(db=s, tenant=t, canal="worker"))
            if n:
                log.info("%s : %d droit(s) temporaire(s) expiré(s)", t.slug, n)

    # -- rapport de conformité mensuel ---------------------------------------------
    async def rapports_mensuels(self, t: Tenant, aujourd_hui: dt.date) -> int:
        """Rapport du mois écoulé : toute la collectivité aux admins et aux adresses d'alerte, et à chaque
        directeur celui de son établissement. Chaque envoi réussi est noté au journal et n'est jamais refait
        (redémarrage, second worker). Renvoie le nombre de courriels envoyés."""
        if not self.cfg.smtp_host:
            log.info("%s : rapport mensuel non envoyé (pas de serveur SMTP configuré)", t.slug)
            return 0
        mois = (aujourd_hui.replace(day=1) - dt.timedelta(days=1)).replace(day=1)
        envois: list[tuple[set[str], uuid.UUID | None]] = []
        async with dbm.session(t.id) as s:
            users = (await s.scalars(select(Utilisateur).where(Utilisateur.actif.is_(True),
                                                               Utilisateur.email != ""))).all()
            tous = set(t.alertes_emails or []) | {u.email for u in users if u.role == "admin"}
            if tous:
                envois.append((tous, None))
            par_etab: dict[uuid.UUID, set[str]] = {}
            for u in users:
                if u.role == "directeur" and u.etablissement_id:
                    par_etab.setdefault(u.etablissement_id, set()).add(u.email)
            envois += [(d, e) for e, d in par_etab.items()]
            deja: set[str] = set()
            for d in (await s.scalars(select(Journal.details).where(
                    Journal.action == "rapport_mensuel_envoye", Journal.details["mois"].astext == f"{mois:%Y-%m}"))).all():
                deja |= set(d.get("perimetres") or [])
            faits: list[str] = []
            ctx = Ctx(db=s, tenant=t, canal="worker")
            for dests, etab in envois:
                cle = str(etab or "tous")
                if cle in deja:
                    continue
                r = await rapport.construire(ctx, mois, etab, systeme=True)
                msg = EmailMessage()
                msg["Subject"] = f"[QuietHive] Rapport de conformité Wi-Fi — {r.titre_mois} — {r.perimetre}"
                msg["From"] = self.cfg.smtp_from
                msg["To"] = ", ".join(sorted(dests))
                msg.set_content(f"Bonjour,\n\nVoici le rapport de conformité Wi-Fi de {r.titre_mois} "
                                f"({r.collectivite}, {r.perimetre}).\n\n{r.verdict[0]}. {r.verdict[1]}\n\n"
                                f"{url_tenant(t.slug)}/admin/stats\n")
                msg.add_attachment(rapport.pdf(r), maintype="application", subtype="pdf",
                                   filename=rapport.nom_fichier(r))
                try:
                    await asyncio.to_thread(self._smtp, msg)
                    faits.append(cle)
                except Exception as e:
                    log.warning("rapport mensuel non envoyé à %s : %s", msg["To"], e)
            if faits:
                s.add(Journal(tenant_id=t.id, categorie="config", action="rapport_mensuel_envoye", origine="worker",
                              acteur="worker", details={"mois": f"{mois:%Y-%m}", "envois": len(faits),
                                                        "perimetres": faits}))
                await s.commit()
        return len(faits)

    # -- calendrier officiel ------------------------------------------------------
    async def calendrier_officiel(self) -> None:
        """Vacances scolaires et jours fériés : un téléchargement par jour (le premier worker qui y pense)."""
        if not self.cfg.qh_calendrier:
            return
        while not self.stop.is_set():
            attente, src = 6 * 3600, None
            try:
                async with dbm.session(platform=True) as s:
                    src = (await calendrier.etat(s)).get("vacances")
                if src and src.ok_at:
                    metrics.CALENDRIER_MAJ.set(src.ok_at.timestamp())
                recent = src and src.ok_at and dt.datetime.now(dt.UTC) - src.ok_at < dt.timedelta(hours=20)
                essai_recent = src and src.essai_at and dt.datetime.now(dt.UTC) - src.essai_at < dt.timedelta(minutes=55)
                if not recent and not essai_recent:
                    await calendrier.synchroniser()
                    metrics.CALENDRIER_MAJ.set(dt.datetime.now(dt.UTC).timestamp())
            except Exception as e:
                age = "jamais" if not (src and src.ok_at) else f"le {local(src.ok_at):%d/%m/%Y}"
                log.warning("calendrier officiel non téléchargé (%s) ; dernière mise à jour : %s", e, age)
                attente = 3600
            await self._attendre(attente)

    # -- alertes par courriel ------------------------------------------------------
    async def alertes(self) -> None:
        while not self.stop.is_set():
            try:
                for t in await self.tenants():
                    await self.envoyer_alertes(t)
            except Exception:
                log.exception("envoi des alertes")
            self.surveiller_certificat()
            await self._attendre(60)

    def surveiller_certificat(self) -> None:
        """Certificat fourni : métrique d'expiration, et un avertissement par jour dans les 30 derniers jours."""
        if not self.cfg.qh_tls_cert_file:
            return
        try:
            c = certificat.lire(self.cfg.qh_tls_cert_file)
        except (OSError, ValueError) as e:
            log.error("certificat %s illisible : %s", self.cfg.qh_tls_cert_file, e)
            return
        metrics.CERTIFICAT_EXPIRE.set(c.expire.timestamp())
        jour = dt.date.today()
        if c.niveau() != "ok" and self._cert_averti != jour:
            self._cert_averti = jour
            log.warning("le certificat HTTPS expire le %s (%d jours) : remplacer %s puis redémarrer caddy",
                        c.expire.date(), c.jours_restants(), self.cfg.qh_tls_cert_file)

    async def envoyer_alertes(self, t: Tenant) -> None:
        async with dbm.session(t.id) as s:
            nouvelles = (await s.scalars(select(Alerte).where(Alerte.notifiee.is_(False), Alerte.ouverte.is_(True)))).all()
            if not nouvelles:
                return
            dests = set(t.alertes_emails or [])
            dests |= {u.email for u in (await s.scalars(select(Utilisateur).where(
                Utilisateur.role == "admin", Utilisateur.actif.is_(True), Utilisateur.email != ""))).all()}
            if self.cfg.smtp_host and dests:
                tx = await alertes_texte.rediger_toutes(s, list(nouvelles))
                corps = "\n\n".join(
                    f"• {tx[a.id].titre} (depuis le {local(a.created_at):%d/%m à %H:%M})\n"
                    + (f"  Où : {tx[a.id].lieu}\n" if tx[a.id].lieu else "")
                    + f"  {tx[a.id].explication}\n  Que faire ? {tx[a.id].conseil}\n  Détail technique : {a.message}"
                    for a in nouvelles)
                msg = EmailMessage()
                msg["Subject"] = f"[QuietHive] {len(nouvelles)} alerte(s) — {t.nom}"
                msg["From"] = self.cfg.smtp_from
                msg["To"] = ", ".join(sorted(dests))
                msg.set_content(f"Nouvelles alertes pour {t.nom} :\n\n{corps}\n\n{url_tenant(t.slug)}/admin/alertes\n")
                try:
                    await asyncio.to_thread(self._smtp, msg)
                except Exception as e:
                    log.warning("courriel d'alerte non envoyé : %s", e)
                    return
            for a in nouvelles:
                a.notifiee = True
            await s.commit()

    def _smtp(self, msg: EmailMessage) -> None:
        c = self.cfg
        with smtplib.SMTP(c.smtp_host, c.smtp_port, timeout=15) as srv:
            if c.smtp_starttls:
                srv.starttls()
            if c.smtp_user:
                srv.login(c.smtp_user, c.smtp_password)
            srv.send_message(msg)

    async def run(self) -> None:
        log.info("worker %s démarré", self.id)
        loop = asyncio.get_running_loop()
        for sig in (signal.SIGTERM, signal.SIGINT):
            loop.add_signal_handler(sig, self.stop.set)
        tasks = [asyncio.create_task(c) for c in
                 (self.boucle(), self.ecoute(), self.balayage_taches(), self.nuit(), self.alertes(),
                  self.calendrier_officiel())]
        threading.Thread(target=self.surveiller_boucle, name="surveillance", daemon=True).start()
        await self.stop.wait()
        for t in tasks:
            t.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        await self.liberer_baux()
        log.info("worker arrêté")

    async def liberer_baux(self) -> None:
        """Arrêt propre : rend les switchs tout de suite, sans attendre l'expiration des baux."""
        try:
            for t in await self.tenants(suspendus=True):
                async with dbm.session(t.id) as s:
                    await s.execute(text("UPDATE bail SET worker_id = NULL, expire = now() WHERE worker_id = :w"),
                                    {"w": self.id})
                    await s.commit()
        except Exception as e:
            log.warning("libération des baux : %s", e)


def main() -> None:
    cfg = settings()
    logging.basicConfig(level=cfg.qh_log_level, format="%(asctime)s %(name)s %(levelname)s %(message)s")
    for bruyant in ("httpx", "httpcore", "paramiko", "netmiko", "asyncio"):
        logging.getLogger(bruyant).setLevel(logging.WARNING)
    logging.getLogger("netmiko").setLevel(logging.WARNING)
    logging.getLogger("paramiko").setLevel(logging.WARNING)
    ssh_driver.set_pool_size(cfg.qh_max_workers_threads)
    if cfg.qh_metrics_port:
        start_http_server(cfg.qh_metrics_port)
    from ..secrets import vault
    vault("worker")
    asyncio.run(Worker().run())
