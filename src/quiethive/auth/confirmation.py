"""Comptes d'annuaire : l'accès doit rester confirmé après la connexion.

Une session mémorisée ou un jeton d'API survivrait sinon au départ de la personne.
- LDAP / Active Directory : le compte est revérifié dans l'annuaire à l'usage, au plus une fois par heure
  (supprimé, désactivé, sorti des groupes : accès coupé ; rôle changé : appliqué).
- OIDC : le fournisseur ne se consulte pas sans la personne ; elle doit s'être connectée récemment.
Un annuaire en panne ne coupe personne tant que la dernière confirmation est assez récente.
"""
from __future__ import annotations

import asyncio
import datetime as dt
import logging
import time
import uuid
from weakref import WeakValueDictionary

from sqlalchemy.ext.asyncio import AsyncSession

from ..models import CONFIRMATION_JETON_J, CONFIRMATION_SESSION_J, Journal, Tenant, Utilisateur
from ..secrets import SecretError, vault
from . import ldap as ldapm
from .base import fermer_sessions
from .login import LoginError, appliquer_identite, groupes_utiles

log = logging.getLogger("quiethive.auth")

INTERVALLE = dt.timedelta(hours=1)
PAUSE_PANNE_S = 300         # annuaire injoignable : on ne fait pas attendre chaque clic
_pauses: dict[uuid.UUID, float] = {}
_verrous: WeakValueDictionary[uuid.UUID, asyncio.Lock] = WeakValueDictionary()

SESSION_J, JETON_J = CONFIRMATION_SESSION_J, CONFIRMATION_JETON_J


async def motif_refus(s: AsyncSession, tenant: Tenant, u: Utilisateur, jours: int) -> str | None:
    """None si l'accès est confirmé ; sinon « annuaire » (compte refusé par l'annuaire) ou « confirmation »
    (dernière confirmation trop ancienne). `u.provider` doit être chargé."""
    if not u.suit_annuaire:
        return None
    if u.provider.type == "ldap" and u.provider.actif and _a_verifier(u):
        verrou = _verrous.setdefault(u.id, asyncio.Lock())
        async with verrou:
            await s.refresh(u, ["annuaire_ok_at", "annuaire_refus_at", "role", "role_force", "etablissement_id"])
            if _a_verifier(u):          # sinon une requête simultanée vient de le faire
                await _verifier_ldap(s, tenant, u)
    if u.annuaire_refus_at is not None:
        return "annuaire"
    return None if u.confirme(jours) else "confirmation"


def _a_verifier(u: Utilisateur) -> bool:
    if time.monotonic() < _pauses.get(u.provider_id, 0):
        return False
    vu = max((x for x in (u.annuaire_ok_at, u.annuaire_refus_at) if x), default=None)
    return vu is None or dt.datetime.now(dt.UTC) - vu > INTERVALLE


async def _verifier_ldap(s: AsyncSession, tenant: Tenant, u: Utilisateur) -> None:
    p = u.provider
    await s.commit()            # rend la connexion à la base pendant l'échange avec l'annuaire
    try:
        bind_pw = (await vault().read(p.secret_ref)).get("mot_de_passe", "") if p.secret_ref else ""
        ident = await ldapm.retrouver(p.config, bind_pw, u.external_id, groupes_utiles(p))
    except (ldapm.LdapError, SecretError, ValueError) as e:
        log.warning("LDAP %s : compte %s non vérifié : %s", p.nom, u.login, e)
        _pauses[p.id] = time.monotonic() + PAUSE_PANNE_S
        return
    motif = "compte absent ou désactivé dans l'annuaire"
    if ident is not None:
        try:
            appliquer_identite(u, p, ident.__dict__)
            await s.commit()
            await s.refresh(u, ["etablissement"])
            return
        except LoginError:
            motif = "aucun groupe de l'annuaire ne lui donne de rôle"
    await refuser(s, tenant, u, motif)


async def refuser(s: AsyncSession, tenant: Tenant, u: Utilisateur, motif: str) -> None:
    """L'annuaire ne reconnaît plus ce compte : sessions fermées, jetons suspendus. Une connexion réussie, ou un
    contrôle suivant favorable, rétablit l'accès."""
    if u.annuaire_refus_at is None:
        log.info("%s : accès de %s suspendu (%s)", tenant.slug, u.login, motif)
        s.add(Journal(tenant_id=tenant.id, categorie="auth", action="acces_suspendu", origine="auth", acteur=u.login,
                      utilisateur_id=u.id, details={"fournisseur": u.provider.nom, "motif": motif}))
    u.annuaire_refus_at = dt.datetime.now(dt.UTC)
    await fermer_sessions(s, u.id)
    await s.commit()
