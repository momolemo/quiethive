"""Mots de passe, TOTP, jetons d'API, sessions web."""
from __future__ import annotations

import datetime as dt
import hashlib
import io
import re
import secrets as pysecrets
import time
import uuid

import pyotp
import qrcode
import qrcode.image.svg
from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerificationError
from sqlalchemy import delete, or_
from sqlalchemy.ext.asyncio import AsyncSession

from ..config import settings
from ..models import WebSession
from ..secrets import vault

_ph = PasswordHasher()
TOTP_KEY = "totp"


# -- mots de passe --------------------------------------------------------------
def hash_password(pw: str) -> str:
    return _ph.hash(pw)


def verify_password(h: str | None, pw: str) -> bool:
    if not h:
        _ph.hash("leurre")          # temps constant approximatif
        return False
    try:
        return _ph.verify(h, pw)
    except (VerificationError, InvalidHashError):
        return False


def politique_mot_de_passe(pw: str) -> str | None:
    """Renvoie un message d'erreur, ou None si le mot de passe est acceptable."""
    if len(pw) < 12:
        return "12 caractères minimum"
    classes = sum(bool(re.search(r, pw)) for r in (r"[a-z]", r"[A-Z]", r"\d", r"[^A-Za-z0-9]"))
    if classes < 3:
        return "au moins 3 types parmi minuscules, majuscules, chiffres, symboles"
    return None


def mot_de_passe_aleatoire() -> str:
    alphabet = "abcdefghjkmnpqrstuvwxyzABCDEFGHJKLMNPQRSTUVWXYZ23456789"
    while True:
        pw = "".join(pysecrets.choice(alphabet) for _ in range(14)) + pysecrets.choice("!#%+=?") + str(pysecrets.randbelow(10))
        if politique_mot_de_passe(pw) is None:
            return pw


# -- TOTP -----------------------------------------------------------------------------
def nouveau_totp() -> str:
    return pyotp.random_base32()


def totp_uri(secret: str, login: str, emetteur: str) -> str:
    return pyotp.TOTP(secret).provisioning_uri(name=login, issuer_name=emetteur)


def qr_svg(data: str) -> str:
    img = qrcode.make(data, image_factory=qrcode.image.svg.SvgPathImage, box_size=8)
    buf = io.BytesIO()
    img.save(buf)
    return buf.getvalue().decode()


# Codes déjà acceptés (sujet, code) → instant : un code TOTP ne sert qu'une fois pendant sa durée de validité.
_CODES_UTILISES: dict[tuple[str, str], float] = {}
_DUREE_CODE = 120     # fenêtre de ±30 s autour d'une période de 30 s, avec marge


def verifier_totp(secret: str, code: str, sujet: str = "") -> bool:
    """Vérifie un code à 6 chiffres. Avec `sujet` (compte), refuse un code déjà utilisé (rejeu)."""
    code = re.sub(r"\s", "", code or "")
    if not (re.fullmatch(r"\d{6}", code) and pyotp.TOTP(secret).verify(code, valid_window=1)):
        return False
    if sujet:
        maintenant = time.monotonic()
        for k in [k for k, t in _CODES_UTILISES.items() if maintenant - t > _DUREE_CODE]:
            del _CODES_UTILISES[k]
        if (sujet, code) in _CODES_UTILISES:
            return False
        _CODES_UTILISES[(sujet, code)] = maintenant
    return True


async def chiffrer_totp(secret: str) -> str:
    return await vault().encrypt(TOTP_KEY, secret)


async def dechiffrer_totp(ct: str) -> str:
    return await vault().decrypt(TOTP_KEY, ct)


# -- jetons ----------------------------------------------------------------------------
def sha256(s: str) -> str:
    return hashlib.sha256(s.encode()).hexdigest()


def nouveau_jeton() -> tuple[str, str, str]:
    """(jeton complet, préfixe, hash). Format : qh_<préfixe>_<secret>."""
    prefixe = pysecrets.token_hex(5)
    secret = pysecrets.token_urlsafe(32)
    full = f"qh_{prefixe}_{secret}"
    return full, prefixe, sha256(full)


# -- sessions web ------------------------------------------------------------------------
COOKIE = "qh_session"


async def creer_session(s: AsyncSession, **kw) -> tuple[str, WebSession]:
    tok = pysecrets.token_urlsafe(32)
    ws = WebSession(id_hash=sha256(tok), csrf=pysecrets.token_urlsafe(24), **kw)
    s.add(ws)
    await s.commit()
    return tok, ws


async def lire_session(s: AsyncSession, tok: str | None) -> WebSession | None:
    if not tok:
        return None
    ws = await s.get(WebSession, sha256(tok))
    if ws is None:
        return None
    now = dt.datetime.now(dt.UTC)
    idle = dt.timedelta(minutes=settings().qh_session_idle_min)
    if ws.expire_at is not None:            # appareil mémorisé : une date de fin, pas de limite d'inactivité
        perimee = now >= ws.expire_at
    else:
        perimee = now - ws.last_seen > idle or now - ws.created_at > dt.timedelta(hours=12)
    if perimee:
        await s.delete(ws)
        await s.commit()
        return None
    if (now - ws.last_seen).total_seconds() > 30:
        ws.last_seen = now
        await s.commit()
    return ws


async def fermer_sessions(s: AsyncSession, utilisateur_id: uuid.UUID, sauf: str | None = None) -> None:
    """Ferme les sessions d'un utilisateur (mot de passe changé ou réinitialisé), sauf éventuellement la courante."""
    q = delete(WebSession).where(WebSession.utilisateur_id == utilisateur_id)
    if sauf:
        q = q.where(WebSession.id_hash != sha256(sauf))
    await s.execute(q)


async def detruire_session(s: AsyncSession, tok: str | None) -> None:
    if tok:
        await s.execute(delete(WebSession).where(WebSession.id_hash == sha256(tok)))
        await s.commit()


async def purger_sessions(s: AsyncSession) -> None:
    now = dt.datetime.now(dt.UTC)
    limite = now - dt.timedelta(minutes=settings().qh_session_idle_min)
    await s.execute(delete(WebSession).where(or_(
        (WebSession.expire_at.is_(None)) & (WebSession.last_seen < limite), WebSession.expire_at < now)))
    await s.commit()


def new_uuid() -> uuid.UUID:
    return uuid.uuid4()
