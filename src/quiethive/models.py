"""Modèle de données. Toutes les tables métier portent tenant_id, isolé par la RLS."""
from __future__ import annotations

import datetime as dt
import uuid

from sqlalchemy import (
    ARRAY, BigInteger, Boolean, Date, DateTime, Float, ForeignKey, Index, Integer,
    String, Text, Time, UniqueConstraint, func, text,
)
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship


def now_utc() -> dt.datetime:
    return dt.datetime.now(dt.UTC)


class Base(DeclarativeBase):
    type_annotation_map = {dict: JSONB, uuid.UUID: UUID(as_uuid=True), dt.datetime: DateTime(timezone=True)}


def pk() -> Mapped[uuid.UUID]:
    return mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)


def tenant_fk() -> Mapped[uuid.UUID]:
    return mapped_column(UUID(as_uuid=True), ForeignKey("tenant.id", ondelete="CASCADE"), index=True,
                         server_default=text("NULLIF(current_setting('app.tenant_id', true), '')::uuid"))


# Code court d'une salle (affiche QR) : sans 0/O ni 1/I/L, lisible et recopiable à la main
ALPHABET_CODE = "23456789ABCDEFGHJKMNPQRSTUVWXYZ"


def code_salle() -> str:
    import secrets
    return "".join(secrets.choice(ALPHABET_CODE) for _ in range(6))


def created() -> Mapped[dt.datetime]:
    return mapped_column(DateTime(timezone=True), server_default=func.now())


# ---------------------------------------------------------------------------
# Plateforme (hors RLS)
# ---------------------------------------------------------------------------
class Tenant(Base):
    __tablename__ = "tenant"
    id: Mapped[uuid.UUID] = pk()
    slug: Mapped[str] = mapped_column(String(63), unique=True)
    nom: Mapped[str] = mapped_column(String(200))
    actif: Mapped[bool] = mapped_column(Boolean, default=True)
    totp_politique: Mapped[str] = mapped_column(String(20), default="recommande")  # recommande|admins|tous
    prealumage_min: Mapped[int] = mapped_column(Integer, default=5)
    demarrage_s: Mapped[int] = mapped_column(Integer, default=60)
    duree_max_min: Mapped[int] = mapped_column(Integer, default=120)
    durees_min: Mapped[list[int]] = mapped_column(ARRAY(Integer), default=lambda: [30, 60, 90])
    retention_mesures_j: Mapped[int] = mapped_column(Integer, default=90)
    retention_journal_j: Mapped[int] = mapped_column(Integer, default=1825)
    alertes_emails: Mapped[list[str]] = mapped_column(ARRAY(Text), default=list)
    rapport_mensuel: Mapped[bool] = mapped_column(Boolean, default=False, server_default="false")
    stats_par_personne: Mapped[bool] = mapped_column(Boolean, default=False)
    # Calendrier officiel : vacances de l'académie, jours fériés de la zone ("" = non suivi)
    academie: Mapped[str] = mapped_column(String(60), default="", server_default="")
    feries_zone: Mapped[str] = mapped_column(String(40), default="", server_default="")
    # « Rester connecté sur cet appareil » : durée en jours (0 = option absente de la page de connexion)
    session_appareil_j: Mapped[int] = mapped_column(Integer, default=30, server_default="30")
    created_at: Mapped[dt.datetime] = created()


class PlatformUser(Base):
    __tablename__ = "platform_user"
    id: Mapped[uuid.UUID] = pk()
    login: Mapped[str] = mapped_column(String(100), unique=True)
    nom: Mapped[str] = mapped_column(String(200), default="")
    email: Mapped[str] = mapped_column(String(200), default="")
    password_hash: Mapped[str] = mapped_column(Text)
    totp_secret_enc: Mapped[str | None] = mapped_column(Text)
    totp_actif: Mapped[bool] = mapped_column(Boolean, default=False)
    actif: Mapped[bool] = mapped_column(Boolean, default=True)
    created_at: Mapped[dt.datetime] = created()
    last_login: Mapped[dt.datetime | None]


class WebSession(Base):
    """Sessions web côté serveur (jamais en mémoire locale : compatible HA)."""
    __tablename__ = "web_session"
    id_hash: Mapped[str] = mapped_column(String(64), primary_key=True)
    tenant_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), ForeignKey("tenant.id", ondelete="CASCADE"))
    utilisateur_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))
    platform_user_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))
    etape: Mapped[str] = mapped_column(String(20), default="ok")     # ok | totp | totp_setup | oidc
    csrf: Mapped[str] = mapped_column(String(64))
    data: Mapped[dict] = mapped_column(JSONB, default=dict)
    created_at: Mapped[dt.datetime] = created()
    last_seen: Mapped[dt.datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    expire_at: Mapped[dt.datetime | None]      # appareil mémorisé : valable jusque-là, sans limite d'inactivité


class PeriodeOfficielle(Base):
    """Calendrier officiel, commun à la plateforme : vacances scolaires par académie, jours fériés par zone.

    Données publiques téléchargées par le worker ; lisibles par tous, écrites par la plateforme seulement (RLS).
    """
    __tablename__ = "periode_officielle"
    source: Mapped[str] = mapped_column(String(10), primary_key=True)      # vacances | feries
    cle: Mapped[str] = mapped_column(String(60), primary_key=True)          # académie, ou zone de jours fériés
    debut: Mapped[dt.date] = mapped_column(Date, primary_key=True)
    libelle: Mapped[str] = mapped_column(String(200), primary_key=True)
    fin: Mapped[dt.date] = mapped_column(Date)                              # inclus
    zone: Mapped[str] = mapped_column(String(60), default="")               # « Zone B »… (affichage)


class SourceExterne(Base):
    """Dernier téléchargement d'une source publique (calendrier officiel)."""
    __tablename__ = "source_externe"
    nom: Mapped[str] = mapped_column(String(20), primary_key=True)
    essai_at: Mapped[dt.datetime | None]
    ok_at: Mapped[dt.datetime | None]
    nb: Mapped[int] = mapped_column(Integer, default=0)
    erreur: Mapped[str] = mapped_column(Text, default="")


class ProfilConstructeur(Base):
    """Profil SSH constructeur : tenant_id NULL = profil plateforme partagé."""
    __tablename__ = "profil_constructeur"
    id: Mapped[uuid.UUID] = pk()
    tenant_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), ForeignKey("tenant.id", ondelete="CASCADE"), index=True)
    nom: Mapped[str] = mapped_column(String(200))
    data: Mapped[dict] = mapped_column(JSONB)
    created_at: Mapped[dt.datetime] = created()
    updated_at: Mapped[dt.datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), onupdate=now_utc)


# ---------------------------------------------------------------------------
# Identités et droits
# ---------------------------------------------------------------------------
class AuthProvider(Base):
    __tablename__ = "auth_provider"
    id: Mapped[uuid.UUID] = pk()
    tenant_id: Mapped[uuid.UUID] = tenant_fk()
    type: Mapped[str] = mapped_column(String(10))           # local | ldap | oidc
    nom: Mapped[str] = mapped_column(String(100))
    slug: Mapped[str] = mapped_column(String(50))
    actif: Mapped[bool] = mapped_column(Boolean, default=True)
    ordre: Mapped[int] = mapped_column(Integer, default=0)
    config: Mapped[dict] = mapped_column(JSONB, default=dict)
    role_map: Mapped[list] = mapped_column(JSONB, default=list)  # [{"valeur":..., "role":..., "etablissement_id":...}]
    secret_ref: Mapped[str | None] = mapped_column(Text)
    __table_args__ = (UniqueConstraint("tenant_id", "slug"),)


class Etablissement(Base):
    __tablename__ = "etablissement"
    id: Mapped[uuid.UUID] = pk()
    tenant_id: Mapped[uuid.UUID] = tenant_fk()
    nom: Mapped[str] = mapped_column(String(200))
    code: Mapped[str] = mapped_column(String(20), default="")      # UAI
    profil: Mapped[str] = mapped_column(String(12), default="primaire")  # primaire | secondaire
    # Vacances et jours fériés officiels de la collectivité ; à décocher pour un accueil de loisirs
    calendrier_officiel: Mapped[bool] = mapped_column(Boolean, default=True, server_default=text("true"))
    salles: Mapped[list["Salle"]] = relationship(back_populates="etablissement", order_by="Salle.nom")
    __table_args__ = (UniqueConstraint("tenant_id", "nom"),)


# Compte d'annuaire (LDAP, OIDC) : ancienneté maximale de la dernière confirmation, en jours
CONFIRMATION_SESSION_J = 7
CONFIRMATION_JETON_J = 30


class Utilisateur(Base):
    __tablename__ = "utilisateur"
    id: Mapped[uuid.UUID] = pk()
    tenant_id: Mapped[uuid.UUID] = tenant_fk()
    provider_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("auth_provider.id", ondelete="RESTRICT"))
    external_id: Mapped[str] = mapped_column(String(255))
    login: Mapped[str] = mapped_column(String(255))
    nom: Mapped[str] = mapped_column(String(200), default="")
    email: Mapped[str] = mapped_column(String(255), default="")
    role: Mapped[str] = mapped_column(String(12), default="enseignant")  # admin|directeur|enseignant|service
    role_force: Mapped[bool] = mapped_column(Boolean, default=False)  # rôle fixé dans l'appli, pas par l'annuaire
    etablissement_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("etablissement.id", ondelete="SET NULL"))
    password_hash: Mapped[str | None] = mapped_column(Text)
    totp_secret_enc: Mapped[str | None] = mapped_column(Text)
    totp_actif: Mapped[bool] = mapped_column(Boolean, default=False)
    secours: Mapped[bool] = mapped_column(Boolean, default=False)
    actif: Mapped[bool] = mapped_column(Boolean, default=True)
    created_at: Mapped[dt.datetime] = created()
    last_login: Mapped[dt.datetime | None]
    annuaire_ok_at: Mapped[dt.datetime | None]         # dernière fois que l'annuaire a reconnu ce compte
    annuaire_refus_at: Mapped[dt.datetime | None]      # l'annuaire ne le reconnaît plus : accès suspendu
    etablissement: Mapped[Etablissement | None] = relationship()
    provider: Mapped[AuthProvider] = relationship()
    __table_args__ = (UniqueConstraint("tenant_id", "provider_id", "external_id"),)

    @property
    def suit_annuaire(self) -> bool:
        """Compte d'une personne tenu par un annuaire (ni compte local, ni client OIDC d'un compte de service)."""
        return self.provider.type != "local" and not self.external_id.startswith("client:")

    def confirme(self, jours: int) -> bool:
        return not self.suit_annuaire or (self.annuaire_refus_at is None and self.annuaire_ok_at is not None
                                          and now_utc() - self.annuaire_ok_at < dt.timedelta(days=jours))


class GroupeUtilisateurs(Base):
    __tablename__ = "groupe_utilisateurs"
    id: Mapped[uuid.UUID] = pk()
    tenant_id: Mapped[uuid.UUID] = tenant_fk()
    etablissement_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("etablissement.id", ondelete="CASCADE"))
    nom: Mapped[str] = mapped_column(String(200))
    membres: Mapped[list[Utilisateur]] = relationship(secondary="groupe_utilisateurs_membre")


class GroupeUtilisateursMembre(Base):
    __tablename__ = "groupe_utilisateurs_membre"
    groupe_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("groupe_utilisateurs.id", ondelete="CASCADE"), primary_key=True)
    utilisateur_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("utilisateur.id", ondelete="CASCADE"), primary_key=True)
    tenant_id: Mapped[uuid.UUID] = tenant_fk()


class Salle(Base):
    __tablename__ = "salle"
    id: Mapped[uuid.UUID] = pk()
    tenant_id: Mapped[uuid.UUID] = tenant_fk()
    etablissement_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("etablissement.id", ondelete="CASCADE"), index=True)
    nom: Mapped[str] = mapped_column(String(200))
    code: Mapped[str] = mapped_column(String(12), default=code_salle)        # adresse courte : /s/<code>
    etablissement: Mapped[Etablissement] = relationship(back_populates="salles")
    bornes: Mapped[list["Borne"]] = relationship(secondary="salle_borne", back_populates="salles", order_by="Borne.libelle")
    __table_args__ = (UniqueConstraint("etablissement_id", "nom"), UniqueConstraint("tenant_id", "code", name="uq_salle_tenant_code"))


class GroupeSalles(Base):
    __tablename__ = "groupe_salles"
    id: Mapped[uuid.UUID] = pk()
    tenant_id: Mapped[uuid.UUID] = tenant_fk()
    etablissement_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("etablissement.id", ondelete="CASCADE"))
    nom: Mapped[str] = mapped_column(String(200))
    salles: Mapped[list[Salle]] = relationship(secondary="groupe_salles_membre")


class GroupeSallesMembre(Base):
    __tablename__ = "groupe_salles_membre"
    groupe_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("groupe_salles.id", ondelete="CASCADE"), primary_key=True)
    salle_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("salle.id", ondelete="CASCADE"), primary_key=True)
    tenant_id: Mapped[uuid.UUID] = tenant_fk()


class Droit(Base):
    """Droit = (utilisateur | groupe) × (salle | groupe de salles) × (allumer | planifier)."""
    __tablename__ = "droit"
    id: Mapped[uuid.UUID] = pk()
    tenant_id: Mapped[uuid.UUID] = tenant_fk()
    utilisateur_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("utilisateur.id", ondelete="CASCADE"), index=True)
    groupe_utilisateurs_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("groupe_utilisateurs.id", ondelete="CASCADE"))
    salle_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("salle.id", ondelete="CASCADE"))
    groupe_salles_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("groupe_salles.id", ondelete="CASCADE"))
    allumer: Mapped[bool] = mapped_column(Boolean, default=True)
    planifier: Mapped[bool] = mapped_column(Boolean, default=True)
    # droit temporaire (remplaçant) : valable du `debut` au `fin` inclus, dates de Paris ; vide = sans limite
    debut: Mapped[dt.date | None] = mapped_column(Date)
    fin: Mapped[dt.date | None] = mapped_column(Date)
    motif: Mapped[str] = mapped_column(String(200), default="", server_default="")

    def valable(self, jour: dt.date) -> bool:
        return (self.debut is None or self.debut <= jour) and (self.fin is None or jour <= self.fin)


# ---------------------------------------------------------------------------
# Temps : plages, fermetures, créneaux, demandes
# ---------------------------------------------------------------------------
class PlageAutorisee(Base):
    __tablename__ = "plage_autorisee"
    id: Mapped[uuid.UUID] = pk()
    tenant_id: Mapped[uuid.UUID] = tenant_fk()
    etablissement_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("etablissement.id", ondelete="CASCADE"), index=True)
    jours: Mapped[list[int]] = mapped_column(ARRAY(Integer))       # 0 = lundi … 6 = dimanche
    debut: Mapped[dt.time] = mapped_column(Time)
    fin: Mapped[dt.time] = mapped_column(Time)


class Fermeture(Base):
    """Période interdite (vacances, fermeture) : l'emporte toujours."""
    __tablename__ = "fermeture"
    id: Mapped[uuid.UUID] = pk()
    tenant_id: Mapped[uuid.UUID] = tenant_fk()
    etablissement_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("etablissement.id", ondelete="CASCADE"))
    libelle: Mapped[str] = mapped_column(String(200))
    debut: Mapped[dt.date] = mapped_column(Date)
    fin: Mapped[dt.date] = mapped_column(Date)


class Creneau(Base):
    __tablename__ = "creneau"
    id: Mapped[uuid.UUID] = pk()
    tenant_id: Mapped[uuid.UUID] = tenant_fk()
    salle_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("salle.id", ondelete="CASCADE"), index=True)
    debut: Mapped[dt.datetime]
    fin: Mapped[dt.datetime]
    hebdo: Mapped[bool] = mapped_column(Boolean, default=False)
    jusqu_au: Mapped[dt.date | None] = mapped_column(Date)
    exceptions: Mapped[list[dt.date]] = mapped_column(ARRAY(Date), default=list)
    auteur_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("utilisateur.id", ondelete="SET NULL"))
    commentaire: Mapped[str] = mapped_column(String(200), default="")
    created_at: Mapped[dt.datetime] = created()
    salle: Mapped[Salle] = relationship()
    auteur: Mapped[Utilisateur | None] = relationship()


class Demande(Base):
    """Allumage à la demande (clic ou API) : actif de debut à fin, sauf extinction."""
    __tablename__ = "demande"
    id: Mapped[uuid.UUID] = pk()
    tenant_id: Mapped[uuid.UUID] = tenant_fk()
    salle_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("salle.id", ondelete="CASCADE"), index=True)
    debut: Mapped[dt.datetime]
    fin: Mapped[dt.datetime]
    terminee_at: Mapped[dt.datetime | None]
    auteur_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("utilisateur.id", ondelete="SET NULL"))
    origine: Mapped[str] = mapped_column(String(10), default="clic")   # clic | api
    created_at: Mapped[dt.datetime] = created()


# ---------------------------------------------------------------------------
# Équipements
# ---------------------------------------------------------------------------
class Equipement(Base):
    """Switch PoE ou contrôleur de bornes (la spec les appelle « switchs »)."""
    __tablename__ = "equipement"
    id: Mapped[uuid.UUID] = pk()
    tenant_id: Mapped[uuid.UUID] = tenant_fk()
    nom: Mapped[str] = mapped_column(String(200))
    ip: Mapped[str] = mapped_column(String(100))
    type: Mapped[str] = mapped_column(String(12), default="switch")  # switch | controleur
    methode: Mapped[str] = mapped_column(String(10))                   # snmp | ssh | api
    driver: Mapped[str] = mapped_column(String(100))
    netmiko_type: Mapped[str | None] = mapped_column(String(60))
    profil_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("profil_constructeur.id", ondelete="RESTRICT"))
    params: Mapped[dict] = mapped_column(JSONB, default=dict)
    secret_ref: Mapped[str | None] = mapped_column(Text)
    secret_maj_at: Mapped[dt.datetime | None]
    # Identité SSH (« type base64 ») : retenue à la première connexion, exigée ensuite avant tout mot de passe
    cle_ssh: Mapped[str] = mapped_column(Text, default="", server_default="")
    cle_ssh_refusee: Mapped[str] = mapped_column(Text, default="", server_default="")   # autre identité, à accepter ou non
    etat: Mapped[str] = mapped_column(String(12), default="inconnu")   # inconnu | ok | injoignable
    derniere_vue: Mapped[dt.datetime | None]
    derniere_erreur: Mapped[str | None] = mapped_column(Text)
    max_ops: Mapped[int] = mapped_column(Integer, default=2)
    created_at: Mapped[dt.datetime] = created()
    profil: Mapped[ProfilConstructeur | None] = relationship()
    __table_args__ = (UniqueConstraint("tenant_id", "ip", "type"),)


class Borne(Base):
    __tablename__ = "borne"
    id: Mapped[uuid.UUID] = pk()
    tenant_id: Mapped[uuid.UUID] = tenant_fk()
    libelle: Mapped[str] = mapped_column(String(200))
    switch_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("equipement.id", ondelete="RESTRICT"), index=True)
    port: Mapped[str | None] = mapped_column(String(50))
    controleur_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("equipement.id", ondelete="SET NULL"))
    ap_ref: Mapped[str | None] = mapped_column(String(100))
    pilotage: Mapped[str] = mapped_column(String(6), default="poe")    # poe | radio
    puissance_w: Mapped[float | None] = mapped_column(Float)          # saisie si le switch ne la mesure pas
    # état observé (écrit par le worker)
    etat_voulu: Mapped[bool | None] = mapped_column(Boolean)
    etat_reel: Mapped[bool | None] = mapped_column(Boolean)
    etat: Mapped[str] = mapped_column(String(12), default="inconnu")   # inconnu|eteint|demarrage|actif|injoignable
    clients: Mapped[int | None] = mapped_column(Integer)
    puissance_mesuree: Mapped[float | None] = mapped_column(Float)
    allume_depuis: Mapped[dt.datetime | None]
    derniere_lecture: Mapped[dt.datetime | None]
    derniere_mesure: Mapped[dt.datetime | None]
    test_jusqu_a: Mapped[dt.datetime | None]
    created_at: Mapped[dt.datetime] = created()
    switch: Mapped[Equipement | None] = relationship(foreign_keys=[switch_id])
    controleur: Mapped[Equipement | None] = relationship(foreign_keys=[controleur_id])
    salles: Mapped[list[Salle]] = relationship(secondary="salle_borne", back_populates="bornes")


class SalleBorne(Base):
    __tablename__ = "salle_borne"
    salle_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("salle.id", ondelete="CASCADE"), primary_key=True)
    borne_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("borne.id", ondelete="CASCADE"), primary_key=True)
    tenant_id: Mapped[uuid.UUID] = tenant_fk()


class Bail(Base):
    """Bail d'un worker sur un équipement (partage du travail en HA)."""
    __tablename__ = "bail"
    equipement_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("equipement.id", ondelete="CASCADE"), primary_key=True)
    tenant_id: Mapped[uuid.UUID] = tenant_fk()
    worker_id: Mapped[str | None] = mapped_column(String(100))
    expire: Mapped[dt.datetime] = mapped_column(DateTime(timezone=True), server_default=text("'epoch'"))


TACHE_RETIREE = "eteindre_retiree"       # port d'une borne supprimée ou déplacée, éteint par la boucle


class Tache(Base):
    """Opération ponctuelle demandée par le web, exécutée par le worker (jeu fermé)."""
    __tablename__ = "tache"
    id: Mapped[uuid.UUID] = pk()
    tenant_id: Mapped[uuid.UUID] = tenant_fk()
    type: Mapped[str] = mapped_column(String(30))
    params: Mapped[dict] = mapped_column(JSONB, default=dict)
    statut: Mapped[str] = mapped_column(String(10), default="attente")   # attente|encours|ok|erreur
    resultat: Mapped[dict | None] = mapped_column(JSONB)
    erreur: Mapped[str | None] = mapped_column(Text)
    auteur_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))
    created_at: Mapped[dt.datetime] = created()
    started_at: Mapped[dt.datetime | None]
    finished_at: Mapped[dt.datetime | None]


# ---------------------------------------------------------------------------
# Traçabilité, alertes, API, statistiques
# ---------------------------------------------------------------------------
class Journal(Base):
    __tablename__ = "journal"
    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    tenant_id: Mapped[uuid.UUID] = tenant_fk()
    ts: Mapped[dt.datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    categorie: Mapped[str] = mapped_column(String(16))  # etat|pilotage|config|auth|plateforme|alerte|import|api
    action: Mapped[str] = mapped_column(String(60))
    origine: Mapped[str] = mapped_column(String(12), default="")  # clic|creneau|boucle|admin|api|test|plage|fin
    borne_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))
    salle_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))
    equipement_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))
    utilisateur_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))
    acteur: Mapped[str] = mapped_column(String(255), default="")
    jeton_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))
    details: Mapped[dict] = mapped_column(JSONB, default=dict)
    __table_args__ = (Index("ix_journal_tenant_ts", "tenant_id", "ts"),
                      Index("ix_journal_borne_ts", "borne_id", "ts"))


class Alerte(Base):
    __tablename__ = "alerte"
    id: Mapped[uuid.UUID] = pk()
    tenant_id: Mapped[uuid.UUID] = tenant_fk()
    type: Mapped[str] = mapped_column(String(20))       # injoignable | ecart | hors_plage
    cle: Mapped[str] = mapped_column(String(120))        # dédoublonnage
    equipement_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))
    borne_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))
    message: Mapped[str] = mapped_column(Text)
    ouverte: Mapped[bool] = mapped_column(Boolean, default=True)
    notifiee: Mapped[bool] = mapped_column(Boolean, default=False)
    created_at: Mapped[dt.datetime] = created()
    resolue_at: Mapped[dt.datetime | None]


class JetonApi(Base):
    __tablename__ = "jeton_api"
    id: Mapped[uuid.UUID] = pk()
    tenant_id: Mapped[uuid.UUID] = tenant_fk()
    utilisateur_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("utilisateur.id", ondelete="CASCADE"))
    nom: Mapped[str] = mapped_column(String(100))
    prefixe: Mapped[str] = mapped_column(String(16), unique=True)
    hash: Mapped[str] = mapped_column(String(64))
    portees: Mapped[list[str]] = mapped_column(ARRAY(Text))
    expire_at: Mapped[dt.datetime | None]
    revoque_at: Mapped[dt.datetime | None]
    derniere_utilisation: Mapped[dt.datetime | None]
    created_at: Mapped[dt.datetime] = created()
    utilisateur: Mapped[Utilisateur] = relationship()


class JetonIndex(Base):
    """Index plateforme préfixe → tenant (hors RLS) pour router un jeton vers son tenant."""
    __tablename__ = "jeton_index"
    prefixe: Mapped[str] = mapped_column(String(16), primary_key=True)
    tenant_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("tenant.id", ondelete="CASCADE"))


class AgregatJour(Base):
    __tablename__ = "agregat_jour"
    borne_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True)
    jour: Mapped[dt.date] = mapped_column(Date, primary_key=True)
    tenant_id: Mapped[uuid.UUID] = tenant_fk()
    emission_s: Mapped[int] = mapped_column(Integer, default=0)
    hors_plage_s: Mapped[int] = mapped_column(Integer, default=0)
    allumages_clic: Mapped[int] = mapped_column(Integer, default=0)
    allumages_creneau: Mapped[int] = mapped_column(Integer, default=0)
    allumages_autres: Mapped[int] = mapped_column(Integer, default=0)
    sessions: Mapped[int] = mapped_column(Integer, default=0)
    sessions_vides: Mapped[int] = mapped_column(Integer, default=0)
    clients_moy: Mapped[float | None] = mapped_column(Float)
    clients_pic: Mapped[int | None] = mapped_column(Integer)
    energie_evitee_wh: Mapped[float] = mapped_column(Float, default=0)
    indisponible_s: Mapped[int] = mapped_column(Integer, default=0)
    ecarts_corriges: Mapped[int] = mapped_column(Integer, default=0)


# Table partitionnée par mois (créée en SQL brut dans la migration ; hors autogénération)
from sqlalchemy import Column, MetaData, Table  # noqa: E402

mesure_metadata = MetaData()
mesure = Table(
    "mesure", mesure_metadata,
    Column("tenant_id", UUID(as_uuid=True), nullable=False),
    Column("borne_id", UUID(as_uuid=True), nullable=False),
    Column("ts", DateTime(timezone=True), nullable=False),
    Column("clients", Integer),
    Column("puissance_w", Float),
)

# Tables sans tenant_id ou avec une politique particulière
TABLES_HORS_RLS = {"tenant", "platform_user", "web_session", "jeton_index"}
