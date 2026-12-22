"""API REST v1 : tout ce que fait l'interface, sans l'interface.

Authentification : jeton personnel ou de compte de service (« Authorization: Bearer qh_… »),
ou jeton client credentials du fournisseur OIDC du tenant. Un jeton n'a jamais plus de
droits que son propriétaire ; ses portées (lecture, pilotage, admin) restreignent encore.
"""
from __future__ import annotations

import datetime as dt
import hmac
import uuid
from typing import Any, AsyncIterator

from fastapi import APIRouter, Body, Depends, File, HTTPException, Query, Request, UploadFile
from fastapi.responses import Response
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy import select
from sqlalchemy.orm import selectinload

from ... import db as dbm
from ...auth import confirmation
from ...auth import oidc as oidcm
from ...auth.base import sha256
from ...config import settings
from ...drivers import profil as profilm
from ...drivers.base import empreinte
from ...models import AuthProvider, JetonApi, JetonIndex, Tenant, Utilisateur
from ...services import admin as svc
from ...services import affiches, alertes_texte, calendrier, fichiers, rapport, salles, stats
from ...services import schemas as sc
from ...services.ctx import Ctx, Introuvable, Invalide
from ...services.temps import local
from ..ratelimit import Fenetre
from ..site import site

router = APIRouter(prefix="/api/v1")
bearer = HTTPBearer(auto_error=False, description="Jeton d'API QuietHive (qh_…) ou jeton OIDC client credentials")
_limite: Fenetre | None = None


def limiteur() -> Fenetre:
    global _limite
    if _limite is None:
        _limite = Fenetre(settings().qh_rate_limit_per_min, 60)
    return _limite


async def _jeton_qh(token: str) -> tuple[Tenant, Utilisateur, JetonApi]:
    parts = token.split("_")
    if len(parts) < 3:
        raise HTTPException(401, "jeton invalide")
    prefixe = parts[1]
    async with dbm.session() as s:
        idx = await s.get(JetonIndex, prefixe)
        tenant = await s.get(Tenant, idx.tenant_id) if idx else None
    if tenant is None or not tenant.actif:
        raise HTTPException(401, "jeton invalide")
    async with dbm.session(tenant.id) as s:
        j = await s.scalar(select(JetonApi).where(JetonApi.prefixe == prefixe)
                           .options(selectinload(JetonApi.utilisateur).selectinload(Utilisateur.etablissement),
                                    selectinload(JetonApi.utilisateur).selectinload(Utilisateur.provider)))
        now = dt.datetime.now(dt.UTC)
        if (j is None or not hmac.compare_digest(j.hash, sha256(token)) or j.revoque_at
                or (j.expire_at and j.expire_at < now) or not j.utilisateur.actif):
            raise HTTPException(401, "jeton invalide, expiré ou révoqué")
        motif = await confirmation.motif_refus(s, tenant, j.utilisateur, confirmation.JETON_J)
        if motif:
            raise HTTPException(401, "jeton suspendu : l'annuaire ne reconnaît plus son propriétaire" if motif == "annuaire"
                                else f"jeton suspendu : son propriétaire ne s'est pas connecté depuis {confirmation.JETON_J}"
                                     " jours ; il lui suffit de se reconnecter à QuietHive")
        if j.derniere_utilisation is None or (now - j.derniere_utilisation).total_seconds() > 60:
            j.derniere_utilisation = now
            await s.commit()
        return tenant, j.utilisateur, j


async def _jeton_oidc(token: str, tenant: Tenant | None) -> tuple[Tenant, Utilisateur, set[str]]:
    """Jeton OIDC client credentials : seuls les fournisseurs de la collectivité de l'adresse sont essayés."""
    for t in [tenant] if tenant else []:
        async with dbm.session(t.id) as s:
            provs = (await s.scalars(select(AuthProvider).where(AuthProvider.type == "oidc",
                                                                AuthProvider.actif.is_(True)))).all()
            for p in provs:
                cfg = oidcm.OidcConfig(**p.config)
                if not cfg.api_client_credentials:
                    continue
                try:
                    claims = await oidcm.valider_jeton_api(cfg, token)
                except oidcm.OidcError:
                    continue
                cid = claims.get("azp") or claims.get("client_id") or claims.get("sub")
                u = await s.scalar(select(Utilisateur).where(Utilisateur.provider_id == p.id,
                                                             Utilisateur.external_id == f"client:{cid}")
                                   .options(selectinload(Utilisateur.etablissement)))
                if u is None or not u.actif:
                    raise HTTPException(403, f"aucun compte de service pour le client « {cid} »")
                scopes = set(str(claims.get("scope", "")).split())
                portees = {x for x in ("lecture", "pilotage", "admin") if x in scopes or f"quiethive:{x}" in scopes}
                return t, u, portees or {"lecture"}
    raise HTTPException(401, "jeton invalide")


async def api_ctx(request: Request, cred: HTTPAuthorizationCredentials | None = Depends(bearer)) -> AsyncIterator[Ctx]:
    if cred is None:
        raise HTTPException(401, "authentification requise (Authorization: Bearer …)",
                            headers={"WWW-Authenticate": "Bearer"})
    token = cred.credentials
    jeton_id = None
    if token.startswith("qh_"):
        tenant, user, j = await _jeton_qh(token)
        portees, jeton_id = set(j.portees), j.id
        cle = str(j.id)
    else:
        tenant, user, portees = await _jeton_oidc(token, site(request).tenant)
        cle = f"oidc:{user.id}"
    st = site(request)
    if st.tenant is None or st.tenant.id != tenant.id:
        # un jeton ne vaut que sur l'adresse de sa collectivité
        raise HTTPException(401, "jeton invalide pour cette adresse", headers={"WWW-Authenticate": "Bearer"})
    if not limiteur().prendre(cle):
        raise HTTPException(429, "trop de requêtes pour ce jeton", headers={"Retry-After": "60"})
    async with dbm.session(tenant.id) as s:
        user = await s.get(Utilisateur, user.id, options=[selectinload(Utilisateur.etablissement),
                                                          selectinload(Utilisateur.provider)])
        ctx = Ctx(db=s, tenant=tenant, user=user, canal="api", jeton_id=jeton_id, portees=portees,
                  ip=request.client.host if request.client else "")
        if request.method not in ("GET", "HEAD", "OPTIONS"):
            if "pilotage" not in portees and "admin" not in portees:
                raise HTTPException(403, "jeton en lecture seule")
            ctx.journal("api", f"{request.method} {request.url.path}"[:60], details={"chemin": request.url.path})
        yield ctx


C = Depends(api_ctx)


def ser(o: Any, *fields: str, **extra: Any) -> dict:
    out = {}
    for f in fields:
        v = getattr(o, f)
        if isinstance(v, (uuid.UUID, dt.datetime, dt.date, dt.time)):
            v = v.isoformat() if not isinstance(v, uuid.UUID) else str(v)
        out[f] = v
    out.update(extra)
    return out


def admin(ctx: Ctx) -> None:
    ctx.exiger("admin", "admin")


# ---------------------------------------------------------------------------
# Identité, salles, pilotage
# ---------------------------------------------------------------------------
@router.get("/moi", tags=["identité"])
async def moi(ctx: Ctx = C):
    u = ctx.user
    return {"tenant": ctx.tenant.slug, "login": u.login, "role": u.role, "portees": sorted(ctx.portees),
            "etablissement_id": str(u.etablissement_id) if u.etablissement_id else None}


@router.get("/salles", tags=["pilotage"])
async def lister_salles(ctx: Ctx = C, etablissement: uuid.UUID | None = None):
    return [c.as_dict() for c in await salles.cartes(ctx, etablissement)]


@router.get("/salles/{salle_id}", tags=["pilotage"])
async def une_salle(salle_id: uuid.UUID, ctx: Ctx = C):
    return (await salles.carte(ctx, salle_id)).as_dict()


@router.post("/salles/{salle_id}/allumage", tags=["pilotage"])
async def allumer(salle_id: uuid.UUID, d: sc.AllumageIn, ctx: Ctx = C):
    return (await salles.allumer(ctx, salle_id, d.duree_min)).as_dict()


@router.post("/salles/{salle_id}/code", tags=["référentiel"])
async def renouveler_code(salle_id: uuid.UUID, ctx: Ctx = C):
    """Nouvelle adresse courte pour l'affiche QR de la salle : les anciennes affiches ne mènent plus à rien."""
    s = await svc.renouveler_code(ctx, salle_id)
    return {"code": s.code, "adresse": affiches.adresse(ctx.tenant.slug, s.code)}


@router.get("/salles/{salle_id}/qr.svg", tags=["référentiel"], response_class=Response)
async def qr_salle(salle_id: uuid.UUID, taille_cm: float = Query(7, ge=2, le=15), noir_blanc: bool = False,
                   ctx: Ctx = C):
    """QR code de l'affiche de la salle (SVG, logo au centre)."""
    ctx.exiger("directeur")
    s = await svc.salle(ctx, salle_id)
    return Response(affiches.svg(affiches.adresse(ctx.tenant.slug, s.code), taille_cm * 10, noir_blanc),
                    media_type="image/svg+xml")


@router.post("/salles/{salle_id}/prolongation", tags=["pilotage"])
async def prolonger(salle_id: uuid.UUID, d: sc.ProlongationIn = Body(default_factory=sc.ProlongationIn), ctx: Ctx = C):
    """Repousse l'extinction d'une salle allumée (15 min par défaut), dans la limite de la plage autorisée."""
    return (await salles.prolonger(ctx, salle_id, d.minutes)).as_dict()


@router.post("/salles/{salle_id}/extinction", tags=["pilotage"])
async def eteindre(salle_id: uuid.UUID, ctx: Ctx = C):
    return (await salles.eteindre(ctx, salle_id)).as_dict()


def _creneau_json(c) -> dict:
    return ser(c, "id", "salle_id", "debut", "fin", "hebdo", "jusqu_au", "commentaire", "auteur_id",
               exceptions=[d.isoformat() for d in (c.exceptions or [])])


@router.get("/salles/{salle_id}/creneaux", tags=["pilotage"])
async def creneaux_salle(salle_id: uuid.UUID, ctx: Ctx = C, jours: int = 14):
    return [{**{k: (str(v) if isinstance(v, uuid.UUID) else v.isoformat() if hasattr(v, "isoformat") else v)
                for k, v in o.items()}} for o in await salles.creneaux(ctx, salle_id, jours)]


@router.post("/salles/{salle_id}/creneaux", tags=["pilotage"], status_code=201)
async def planifier(salle_id: uuid.UUID, d: sc.CreneauIn, ctx: Ctx = C):
    return _creneau_json(await salles.planifier(ctx, salle_id, **d.model_dump()))


@router.get("/creneaux", tags=["pilotage"])
async def creneaux(ctx: Ctx = C, jours: int = 14):
    return [{k: (str(v) if isinstance(v, uuid.UUID) else v.isoformat() if hasattr(v, "isoformat") else v)
             for k, v in o.items()} for o in await salles.creneaux(ctx, None, jours)]


@router.put("/creneaux/{creneau_id}", tags=["pilotage"])
async def modifier_creneau(creneau_id: uuid.UUID, d: sc.CreneauIn, ctx: Ctx = C):
    return _creneau_json(await salles.modifier_creneau(ctx, creneau_id, **d.model_dump()))


@router.delete("/creneaux/{creneau_id}", tags=["pilotage"], status_code=204)
async def annuler_creneau(creneau_id: uuid.UUID, ctx: Ctx = C, occurrence: dt.date | None = None):
    await salles.annuler_creneau(ctx, creneau_id, occurrence)


# ---------------------------------------------------------------------------
# Référentiel
# ---------------------------------------------------------------------------
@router.get("/etablissements", tags=["référentiel"])
async def etablissements(ctx: Ctx = C):
    return [ser(e, "id", "nom", "code", "profil", "calendrier_officiel") for e in await svc.etablissements(ctx)]


@router.post("/etablissements", tags=["référentiel"], status_code=201)
async def creer_etablissement(d: sc.EtablissementCreation, ctx: Ctx = C):
    """Crée un établissement et ses horaires autorisés : `modele_horaires` (ecole, ecole_mercredi, college),
    ou `horaires` explicites ; sans l'un ni l'autre, le modèle du profil."""
    return ser(await svc.creer_etablissement(ctx, d), "id", "nom", "code", "profil", "calendrier_officiel")


@router.put("/etablissements/{etablissement_id}", tags=["référentiel"])
async def modifier_etablissement(etablissement_id: uuid.UUID, d: sc.EtablissementIn, ctx: Ctx = C):
    return ser(await svc.modifier_etablissement(ctx, etablissement_id, d), "id", "nom", "code", "profil", "calendrier_officiel")


@router.delete("/etablissements/{etablissement_id}", tags=["référentiel"], status_code=204)
async def supprimer_etablissement(etablissement_id: uuid.UUID, ctx: Ctx = C):
    await svc.supprimer_etablissement(ctx, etablissement_id)


@router.post("/salles", tags=["référentiel"], status_code=201)
async def creer_salle(d: sc.SalleIn, ctx: Ctx = C):
    return ser(await svc.creer_salle(ctx, d), "id", "nom", "etablissement_id")


@router.put("/salles/{salle_id}", tags=["référentiel"])
async def modifier_salle(salle_id: uuid.UUID, d: sc.SalleIn, ctx: Ctx = C):
    return ser(await svc.modifier_salle(ctx, salle_id, d), "id", "nom", "etablissement_id")


@router.delete("/salles/{salle_id}", tags=["référentiel"], status_code=204)
async def supprimer_salle(salle_id: uuid.UUID, ctx: Ctx = C):
    await svc.supprimer_salle(ctx, salle_id)


@router.post("/salles/{salle_id}/bornes/{borne_id}", tags=["référentiel"], status_code=204)
async def associer(salle_id: uuid.UUID, borne_id: uuid.UUID, ctx: Ctx = C):
    await svc.associer(ctx, salle_id, borne_id)


@router.delete("/salles/{salle_id}/bornes/{borne_id}", tags=["référentiel"], status_code=204)
async def dissocier(salle_id: uuid.UUID, borne_id: uuid.UUID, ctx: Ctx = C):
    await svc.dissocier(ctx, salle_id, borne_id)


@router.get("/plages", tags=["référentiel"])
async def plages(etablissement: uuid.UUID, ctx: Ctx = C):
    return [ser(p, "id", "etablissement_id", "jours", "debut", "fin") for p in await svc.plages(ctx, etablissement)]


@router.post("/plages", tags=["référentiel"], status_code=201)
async def creer_plage(d: sc.PlageIn, ctx: Ctx = C):
    return ser(await svc.creer_plage(ctx, d), "id", "etablissement_id", "jours", "debut", "fin")


@router.post("/etablissements/{etablissement_id}/plages/modele", tags=["référentiel"])
async def appliquer_modele(etablissement_id: uuid.UUID, modele: str = Query(..., pattern="^(ecole|ecole_mercredi|college)$"),
                           ctx: Ctx = C):
    """Remplace toutes les plages autorisées de l'établissement par celles du modèle."""
    return [ser(p, "id", "etablissement_id", "jours", "debut", "fin")
            for p in await svc.appliquer_modele(ctx, etablissement_id, modele)]


@router.delete("/plages/{plage_id}", tags=["référentiel"], status_code=204)
async def supprimer_plage(plage_id: uuid.UUID, ctx: Ctx = C):
    await svc.supprimer_plage(ctx, plage_id)


@router.get("/fermetures", tags=["référentiel"])
async def fermetures(ctx: Ctx = C):
    return [ser(f, "id", "etablissement_id", "libelle", "debut", "fin") for f in await svc.fermetures(ctx)]


@router.post("/fermetures", tags=["référentiel"], status_code=201)
async def creer_fermeture(d: sc.FermetureIn, ctx: Ctx = C):
    return ser(await svc.creer_fermeture(ctx, d), "id", "etablissement_id", "libelle", "debut", "fin")


@router.delete("/fermetures/{fermeture_id}", tags=["référentiel"], status_code=204)
async def supprimer_fermeture(fermeture_id: uuid.UUID, ctx: Ctx = C):
    await svc.supprimer_fermeture(ctx, fermeture_id)


@router.get("/calendrier-officiel", tags=["référentiel"])
async def calendrier_officiel(ctx: Ctx = C):
    """Vacances de l'académie et jours fériés de la zone choisies dans les paramètres (à venir et en cours)."""
    periodes = await calendrier.periodes(ctx.db, ctx.tenant, depuis=local(ctx.now).date())
    return {"academie": ctx.tenant.academie, "feries_zone": ctx.tenant.feries_zone,
            "periodes": [{"type": p.source, "libelle": p.libelle, "debut": p.debut, "fin": p.fin} for p in periodes]}


@router.get("/calendrier-officiel/academies", tags=["référentiel"])
async def academies(ctx: Ctx = C):
    """Académies dont le calendrier est connu, et zones de jours fériés."""
    return {"academies": [{"nom": a, "zone": z} for a, z in await calendrier.academies(ctx.db)],
            "feries_zones": calendrier.ZONES_FERIES}


# ---------------------------------------------------------------------------
# Équipements et bornes
# ---------------------------------------------------------------------------
EQ = ("id", "nom", "ip", "type", "methode", "driver", "netmiko_type", "profil_id", "params", "etat",
      "derniere_vue", "derniere_erreur", "max_ops", "secret_maj_at")


def _eq(e) -> dict:
    return ser(e, *EQ, secret_defini=bool(e.secret_ref), empreinte_ssh=empreinte(e.cle_ssh),
               empreinte_ssh_refusee=empreinte(e.cle_ssh_refusee))


@router.get("/equipements", tags=["équipements"])
async def equipements(ctx: Ctx = C):
    return [_eq(e) for e in await svc.equipements(ctx)]


@router.post("/equipements", tags=["équipements"], status_code=201)
async def creer_equipement(d: sc.EquipementIn, ctx: Ctx = C):
    """Les secrets se déposent ensuite par PUT /equipements/{id}/secret (écriture seule)."""
    e = await svc.creer_equipement(ctx, d)
    return _eq(e)


@router.get("/equipements/{equipement_id}", tags=["équipements"])
async def un_equipement(equipement_id: uuid.UUID, ctx: Ctx = C):
    e = next((x for x in await svc.equipements(ctx) if x.id == equipement_id), None)
    if e is None:
        raise Introuvable("équipement introuvable")
    return _eq(e)


@router.put("/equipements/{equipement_id}", tags=["équipements"])
async def modifier_equipement(equipement_id: uuid.UUID, d: sc.EquipementIn, ctx: Ctx = C):
    return _eq(await svc.modifier_equipement(ctx, equipement_id, d))


@router.put("/equipements/{equipement_id}/secret", tags=["équipements"], status_code=204,
            description="Écriture seule : le secret part dans OpenBao et n'est jamais renvoyé.")
async def secret(equipement_id: uuid.UUID, d: dict = Body(...), ctx: Ctx = C):
    await svc.remplacer_secret(ctx, equipement_id, d)


@router.post("/equipements/{equipement_id}/identite", tags=["équipements"])
async def accepter_identite(equipement_id: uuid.UUID, d: sc.IdentiteIn, ctx: Ctx = C):
    """Accepte la nouvelle identité SSH d'un équipement remplacé ou réinitialisé (`empreinte_ssh_refusee`)."""
    return _eq(await svc.accepter_identite(ctx, equipement_id, d.empreinte))


@router.delete("/equipements/{equipement_id}", tags=["équipements"], status_code=204)
async def supprimer_equipement(equipement_id: uuid.UUID, ctx: Ctx = C):
    await svc.supprimer_equipement(ctx, equipement_id)


def _tache_json(t) -> dict:
    return ser(t, "id", "type", "statut", "resultat", "erreur", "created_at", "finished_at")


@router.post("/equipements/{equipement_id}/test", tags=["équipements"], status_code=202)
async def tester_equipement(equipement_id: uuid.UUID, ctx: Ctx = C):
    return _tache_json(await svc.creer_tache(ctx, "test_connexion", {"equipement_id": str(equipement_id)}))


@router.post("/equipements/{equipement_id}/detection", tags=["équipements"], status_code=202)
async def detecter(equipement_id: uuid.UUID, ctx: Ctx = C):
    return _tache_json(await svc.creer_tache(ctx, "detecter", {"equipement_id": str(equipement_id)}))


@router.get("/taches/{tache_id}", tags=["équipements"])
async def tache(tache_id: uuid.UUID, ctx: Ctx = C):
    return _tache_json(await svc.tache(ctx, tache_id))


BO = ("id", "libelle", "switch_id", "port", "controleur_id", "ap_ref", "pilotage", "puissance_w", "etat_voulu",
      "etat_reel", "etat", "clients", "puissance_mesuree", "derniere_lecture")


@router.get("/bornes", tags=["équipements"])
async def bornes(ctx: Ctx = C):
    return [ser(b, *BO, salles=[str(s.id) for s in b.salles]) for b in await svc.bornes(ctx)]


@router.post("/bornes", tags=["équipements"], status_code=201)
async def creer_borne(d: sc.BorneIn, ctx: Ctx = C):
    return ser(await svc.creer_borne(ctx, d), *BO)


@router.put("/bornes/{borne_id}", tags=["équipements"])
async def modifier_borne(borne_id: uuid.UUID, d: sc.BorneIn, ctx: Ctx = C):
    return ser(await svc.modifier_borne(ctx, borne_id, d), *BO)


@router.delete("/bornes/{borne_id}", tags=["équipements"], status_code=204)
async def supprimer_borne(borne_id: uuid.UUID, ctx: Ctx = C):
    await svc.supprimer_borne(ctx, borne_id)


@router.post("/bornes/{borne_id}/test", tags=["équipements"])
async def tester_borne(borne_id: uuid.UUID, ctx: Ctx = C, secondes: int = Query(30, ge=5, le=120)):
    b = await svc.tester_borne(ctx, borne_id, secondes)
    return {"borne": str(b.id), "coupee_jusqu_a": b.test_jusqu_a.isoformat()}


@router.post("/bornes/{borne_id}/localisation", tags=["équipements"], status_code=202)
async def localiser(borne_id: uuid.UUID, ctx: Ctx = C):
    return _tache_json(await svc.creer_tache(ctx, "localiser", {"borne_id": str(borne_id), "secondes": 30}))


# ---------------------------------------------------------------------------
# Profils constructeurs (JSON ou YAML)
# ---------------------------------------------------------------------------
@router.get("/profils/schema", tags=["profils"], description="Schéma JSON d'un profil (pour un éditeur ou une IA)")
async def profil_schema():
    return profilm.json_schema()


@router.get("/profils", tags=["profils"])
async def profils(ctx: Ctx = C):
    return [{"id": str(p.id), "nom": p.nom, "portee": "plateforme" if p.tenant_id is None else "tenant",
             "data": p.data} for p in await svc.profils(ctx)]


@router.get("/profils/{profil_id}", tags=["profils"])
async def un_profil(profil_id: uuid.UUID, request: Request, ctx: Ctx = C):
    p = next((x for x in await svc.profils(ctx) if x.id == profil_id), None)
    if p is None:
        raise Introuvable("profil introuvable")
    if "yaml" in request.headers.get("accept", ""):
        return Response(profilm.to_yaml(p.data), media_type="application/yaml")
    return {"id": str(p.id), "nom": p.nom, "portee": "plateforme" if p.tenant_id is None else "tenant", "data": p.data}


@router.put("/profils/{profil_id}", tags=["profils"],
            description="Crée ou remplace un profil. Corps JSON (le profil) ou YAML (Content-Type: application/yaml).")
async def enregistrer_profil(profil_id: uuid.UUID, request: Request, ctx: Ctx = C):
    body = await request.body()
    if "yaml" in request.headers.get("content-type", ""):
        data: Any = body.decode("utf-8")
    else:
        import json
        try:
            data = json.loads(body or b"{}")
        except ValueError as e:
            raise Invalide("JSON illisible") from e
    existing = next((x for x in await svc.profils(ctx) if x.id == profil_id), None)
    p = await svc.enregistrer_profil(ctx, data, profil_id if existing else None)
    if existing is None and p.id != profil_id:
        p.id = profil_id
        await ctx.db.commit()
    return {"id": str(p.id), "nom": p.nom, "data": p.data}


@router.delete("/profils/{profil_id}", tags=["profils"], status_code=204)
async def supprimer_profil(profil_id: uuid.UUID, ctx: Ctx = C):
    await svc.supprimer_profil(ctx, profil_id)


@router.post("/profils/test", tags=["profils"], status_code=202)
async def tester_profil(ctx: Ctx = C, equipement_id: uuid.UUID = Body(...), port: str = Body(...),
                        action: str = Body("etat"), profil: dict = Body(...)):
    if action not in ("etat", "couper", "rallumer"):
        raise Invalide("action : etat, couper ou rallumer")
    p = svc.valider_profil(profil)
    return _tache_json(await svc.creer_tache(ctx, "tester_profil", {
        "equipement_id": str(equipement_id), "port": port, "action": action, "profil": p.model_dump(exclude_none=True)}))


# ---------------------------------------------------------------------------
# Utilisateurs, droits, groupes, fournisseurs, jetons
# ---------------------------------------------------------------------------
US = ("id", "login", "nom", "email", "role", "etablissement_id", "actif", "totp_actif", "secours", "last_login")


@router.get("/utilisateurs", tags=["utilisateurs"])
async def utilisateurs(ctx: Ctx = C, etablissement: uuid.UUID | None = None):
    return [ser(u, *US, fournisseur=u.provider.slug) for u in await svc.utilisateurs(ctx, etablissement)]


@router.post("/utilisateurs", tags=["utilisateurs"], status_code=201)
async def creer_utilisateur(d: sc.UtilisateurIn, ctx: Ctx = C):
    u, pw = await svc.creer_utilisateur(ctx, d)
    return ser(u, *US, mot_de_passe_initial=pw)


@router.patch("/utilisateurs/{utilisateur_id}", tags=["utilisateurs"])
async def modifier_utilisateur(utilisateur_id: uuid.UUID, d: sc.UtilisateurMaj, ctx: Ctx = C):
    u, pw = await svc.modifier_utilisateur(ctx, utilisateur_id, d)
    return ser(u, *US, mot_de_passe_initial=pw)


@router.delete("/utilisateurs/{utilisateur_id}", tags=["utilisateurs"], status_code=204)
async def supprimer_utilisateur(utilisateur_id: uuid.UUID, ctx: Ctx = C):
    await svc.supprimer_utilisateur(ctx, utilisateur_id)


@router.delete("/utilisateurs/{utilisateur_id}/totp", tags=["utilisateurs"], status_code=204)
async def reinit_totp(utilisateur_id: uuid.UUID, ctx: Ctx = C):
    await svc.reinitialiser_totp(ctx, utilisateur_id)


@router.get("/droits", tags=["utilisateurs"])
async def droits(ctx: Ctx = C):
    return [ser(d, "id", "utilisateur_id", "groupe_utilisateurs_id", "salle_id", "groupe_salles_id", "allumer", "planifier", "debut", "fin", "motif") for d in await svc.droits(ctx)]


@router.post("/droits", tags=["utilisateurs"], status_code=201)
async def creer_droit(d: sc.DroitIn, ctx: Ctx = C):
    return ser(await svc.creer_droit(ctx, d), "id", "utilisateur_id", "groupe_utilisateurs_id", "salle_id", "groupe_salles_id", "allumer", "planifier", "debut", "fin", "motif")


@router.post("/droits/remplacement", tags=["utilisateurs"], status_code=201)
async def creer_remplacement(d: sc.RemplacementIn, ctx: Ctx = C):
    """Remplaçant : mêmes salles que l'enseignant remplacé, jusqu'à la date de fin (retirées automatiquement)."""
    return [ser(x, "id", "utilisateur_id", "groupe_utilisateurs_id", "salle_id", "groupe_salles_id", "allumer", "planifier", "debut", "fin", "motif") for x in await svc.creer_remplacement(ctx, d)]


@router.delete("/droits/{droit_id}", tags=["utilisateurs"], status_code=204)
async def supprimer_droit(droit_id: uuid.UUID, ctx: Ctx = C):
    await svc.supprimer_droit(ctx, droit_id)


@router.get("/groupes/{kind}", tags=["utilisateurs"])
async def groupes(kind: str, ctx: Ctx = C):
    if kind == "utilisateurs":
        return [ser(g, "id", "etablissement_id", "nom", membres=[str(m.id) for m in g.membres])
                for g in await svc.groupes_utilisateurs(ctx)]
    if kind == "salles":
        return [ser(g, "id", "etablissement_id", "nom", membres=[str(m.id) for m in g.salles])
                for g in await svc.groupes_salles(ctx)]
    raise Introuvable("type de groupe : utilisateurs ou salles")


@router.post("/groupes/{kind}", tags=["utilisateurs"], status_code=201)
async def creer_groupe(kind: str, d: sc.GroupeIn, ctx: Ctx = C, id: uuid.UUID | None = None):
    if kind not in ("utilisateurs", "salles"):
        raise Introuvable("type de groupe : utilisateurs ou salles")
    g = await svc.enregistrer_groupe(ctx, kind, d, id)
    return ser(g, "id", "etablissement_id", "nom")


@router.delete("/groupes/{kind}/{groupe_id}", tags=["utilisateurs"], status_code=204)
async def supprimer_groupe(kind: str, groupe_id: uuid.UUID, ctx: Ctx = C):
    await svc.supprimer_groupe(ctx, kind, groupe_id)


PR = ("id", "type", "nom", "slug", "actif", "ordre", "config", "role_map")


@router.get("/fournisseurs", tags=["authentification"])
async def fournisseurs(ctx: Ctx = C):
    return [ser(p, *PR, secret_defini=bool(p.secret_ref)) for p in await svc.providers(ctx)]


@router.post("/fournisseurs", tags=["authentification"], status_code=201)
async def creer_fournisseur(d: sc.ProviderIn, ctx: Ctx = C, secret: str | None = Body(None)):
    return ser(await svc.enregistrer_provider(ctx, d, None, secret), *PR)


@router.put("/fournisseurs/{fournisseur_id}", tags=["authentification"])
async def modifier_fournisseur(fournisseur_id: uuid.UUID, d: sc.ProviderIn, ctx: Ctx = C,
                               secret: str | None = Body(None)):
    return ser(await svc.enregistrer_provider(ctx, d, fournisseur_id, secret), *PR)


@router.delete("/fournisseurs/{fournisseur_id}", tags=["authentification"], status_code=204)
async def supprimer_fournisseur(fournisseur_id: uuid.UUID, ctx: Ctx = C):
    await svc.supprimer_provider(ctx, fournisseur_id)


@router.post("/fournisseurs/{fournisseur_id}/test", tags=["authentification"])
async def tester_fournisseur(fournisseur_id: uuid.UUID, ctx: Ctx = C):
    return {"resultat": await svc.tester_provider(ctx, fournisseur_id)}


JT = ("id", "nom", "prefixe", "portees", "expire_at", "revoque_at", "derniere_utilisation", "created_at")


@router.get("/jetons", tags=["authentification"])
async def jetons(ctx: Ctx = C):
    return [ser(j, *JT, proprietaire=j.utilisateur.login, suspendu=not j.utilisateur.confirme(confirmation.JETON_J))
            for j in await svc.jetons(ctx)]


@router.post("/jetons", tags=["authentification"], status_code=201,
             description="Jetons de comptes de service uniquement (vos jetons personnels se créent dans l'interface).")
async def creer_jeton(d: sc.JetonIn, ctx: Ctx = C):
    j, full = await svc.creer_jeton(ctx, d)
    return ser(j, *JT, jeton=full)


@router.delete("/jetons/{jeton_id}", tags=["authentification"], status_code=204)
async def revoquer_jeton(jeton_id: uuid.UUID, ctx: Ctx = C):
    await svc.revoquer_jeton(ctx, jeton_id)


# ---------------------------------------------------------------------------
# Paramètres, journal, alertes, statistiques, fichiers
# ---------------------------------------------------------------------------
TP = ("slug", "nom", "totp_politique", "prealumage_min", "demarrage_s", "duree_max_min", "durees_min",
      "retention_mesures_j", "retention_journal_j", "alertes_emails", "academie", "feries_zone", "session_appareil_j",
      "rapport_mensuel")


@router.get("/parametres", tags=["administration"])
async def lire_parametres(ctx: Ctx = C):
    admin(ctx)
    return ser(ctx.tenant, *TP)


@router.patch("/parametres", tags=["administration"])
async def parametres(d: sc.TenantParams, ctx: Ctx = C):
    await svc.parametres(ctx, d)
    return ser(ctx.tenant, *TP)


@router.get("/journal", tags=["administration"])
async def journal(ctx: Ctx = C, du: dt.date | None = None, au: dt.date | None = None, categorie: str | None = None,
                  format: str = "json", limite: int = Query(500, le=10000)):
    entries = await svc.journal(ctx, categorie, du, au, limite=limite)
    if format == "csv":
        return Response(("﻿" + await svc.journal_csv(ctx, entries)).encode(), media_type="text/csv; charset=utf-8")
    from ...services.journal_texte import lignes
    return [{**ser(x.j, "id", "ts", "categorie", "action", "origine", "acteur", "salle_id", "borne_id",
                   "equipement_id", "jeton_id", "details"),
             "texte": {"type": x.type, "evenement": x.phrase, "precision": x.precision, "par": x.qui,
                       "comment": x.comment}} for x in await lignes(ctx, entries)]


@router.get("/rapport-conformite", tags=["statistiques"], response_class=Response)
async def rapport_conformite(mois: str | None = Query(None, pattern=r"^\d{4}-\d{2}$", description="AAAA-MM ; "
                             "vide : le mois précédent"), etablissement_id: uuid.UUID | None = None, ctx: Ctx = C):
    """Rapport de conformité mensuel en PDF (synthèse, heures par jour, par salle, horaires, fermetures, incidents)."""
    r = await rapport.construire(ctx, rapport.mois_de(mois, local(ctx.now).date()), etablissement_id)
    return Response(rapport.pdf(r), media_type="application/pdf",
                    headers={"Content-Disposition": f'attachment; filename="{rapport.nom_fichier(r)}"'})


@router.get("/alertes", tags=["administration"])
async def alertes(ctx: Ctx = C, toutes: bool = False):
    """Alertes, avec leur texte lisible (titre, explication, conseil, salles concernées) et le message technique."""
    al = await svc.alertes(ctx, not toutes)
    tx = await alertes_texte.rediger_toutes(ctx.db, al)
    return [{**ser(a, "id", "type", "message", "ouverte", "equipement_id", "borne_id", "created_at", "resolue_at"),
             "titre": tx[a.id].titre, "explication": tx[a.id].explication, "conseil": tx[a.id].conseil,
             "lieu": tx[a.id].lieu} for a in al]


@router.post("/alertes/{alerte_id}/cloture", tags=["administration"], status_code=204)
async def clore_alerte(alerte_id: uuid.UUID, ctx: Ctx = C):
    await svc.clore_alerte(ctx, alerte_id)


@router.get("/stats", tags=["statistiques"])
async def statistiques(ctx: Ctx = C, etablissement: uuid.UUID | None = None, salle: uuid.UUID | None = None,
                       borne: uuid.UUID | None = None, du: dt.date | None = None, au: dt.date | None = None,
                       format: str = "json"):
    ctx.exiger("directeur")
    if not ctx.au_moins("admin"):
        etablissement = ctx.user.etablissement_id
    au = au or local(ctx.now).date()
    du = du or au - dt.timedelta(days=29)
    if (au - du).days > 800:
        raise Invalide("période limitée à 800 jours")
    ind = await stats.indicateurs(ctx.db, ctx.tenant, du, au, etablissement, salle, borne)
    if format == "csv":
        return Response(("﻿" + stats.csv_indicateurs(ind)).encode(), media_type="text/csv; charset=utf-8")
    d = ind.as_dict()
    d["par_semaine"] = stats.par_semaine(d["par_jour"])
    return d


@router.get("/exports/{type_}", tags=["fichiers"])
async def exporter(type_: str, ctx: Ctx = C, format: str = "csv"):
    rows = await fichiers.exporter(ctx, type_)
    data, mime = fichiers.ecrire(type_, rows, "xlsx" if format == "xlsx" else "csv")
    return Response(data, media_type=mime,
                    headers={"Content-Disposition": f'attachment; filename="quiethive-{type_}.{format}"'})


@router.post("/imports/{type_}", tags=["fichiers"])
async def importer(type_: str, fichier: UploadFile = File(...), simulation: bool = True, ctx: Ctx = C):
    rapport = await fichiers.importer(ctx, type_, await fichier.read(fichiers.TAILLE_MAX + 1), fichier.filename or "import.csv", simulation)
    return rapport.as_dict()
