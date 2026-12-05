"""Contexte d'exécution des services : qui agit, pour quel tenant, par quel canal."""
from __future__ import annotations

import datetime as dt
import uuid
from dataclasses import dataclass, field
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from ..models import Journal, PlatformUser, Tenant, Utilisateur

ROLES = ["enseignant", "directeur", "admin"]
ROLE_LABEL = {"enseignant": "Enseignant", "directeur": "Directeur ou référent", "admin": "Admin collectivité",
              "service": "Compte de service", "plateforme": "Admin plateforme"}
RANK = {"service": 0, "enseignant": 1, "directeur": 2, "admin": 3, "plateforme": 4}


class ServiceError(Exception):
    status = 400

    def __init__(self, message: str, champ: str | None = None):
        super().__init__(message)
        self.message = message
        self.champ = champ


class Refus(ServiceError):
    status = 403


class Introuvable(ServiceError):
    status = 404


class Invalide(ServiceError):
    status = 422


class Conflit(ServiceError):
    status = 409


@dataclass
class Ctx:
    db: AsyncSession
    tenant: Tenant
    user: Utilisateur | None = None
    platform_user: PlatformUser | None = None     # admin plateforme agissant sur ce tenant
    canal: str = "ui"                               # ui | api | worker | cli | import
    jeton_id: uuid.UUID | None = None
    portees: set[str] = field(default_factory=lambda: {"lecture", "pilotage", "admin"})
    ip: str = ""
    horloge: dt.datetime | None = None              # tests : heure figée

    @property
    def role(self) -> str:
        if self.platform_user is not None:
            return "plateforme"
        return self.user.role if self.user else "service"

    @property
    def acteur(self) -> str:
        if self.platform_user is not None:
            return f"plateforme:{self.platform_user.login}"
        if self.user is not None:
            return self.user.login
        return self.canal

    @property
    def now(self) -> dt.datetime:
        return self.horloge or dt.datetime.now(dt.UTC)

    def est(self, *roles: str) -> bool:
        return self.role in roles

    def au_moins(self, role: str) -> bool:
        r = self.role
        if r == "service" and self.user is not None:
            # un compte de service agit avec les droits que lui donnent ses portées
            return "admin" in self.portees or RANK[role] <= RANK["enseignant"]
        return RANK.get(r, 0) >= RANK[role]

    def exiger(self, role: str, portee: str | None = None) -> None:
        if portee and portee not in self.portees:
            raise Refus(f"portée « {portee} » requise pour cette action")
        if not self.au_moins(role):
            raise Refus("droits insuffisants pour cette action")

    def exiger_portee(self, portee: str) -> None:
        if portee not in self.portees:
            raise Refus(f"portée « {portee} » requise pour cette action")

    def journal(self, categorie: str, action: str, origine: str = "", **kw: Any) -> None:
        details = kw.pop("details", {}) or {}
        if self.canal == "api":
            details.setdefault("canal", "api")
        self.db.add(Journal(
            tenant_id=self.tenant.id, categorie=categorie, action=action, origine=origine or self.canal,
            utilisateur_id=self.user.id if self.user else None, acteur=self.acteur,
            jeton_id=self.jeton_id, details=details, **kw))
