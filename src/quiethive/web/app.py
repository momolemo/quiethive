"""Application web : interface HTMX + API REST, mêmes services."""
from __future__ import annotations

import logging
from pathlib import Path

from fastapi import FastAPI, HTTPException, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from sqlalchemy import text

from .. import __version__
from .. import db as dbm
from ..config import settings
from ..secrets import vault
from ..services.ctx import ServiceError
from .common import NonConnecte, Redirect, is_htmx, render, toast

log = logging.getLogger("quiethive.web")


def create_app() -> FastAPI:
    app = FastAPI(
        title="QuietHive", version=__version__,
        description="Pilotage du Wi-Fi des écoles (loi Abeille). Toute action de l'interface est disponible ici.",
        docs_url=None, redoc_url=None, openapi_url="/api/v1/openapi.json",
    )

    @app.get("/api/docs", include_in_schema=False)
    async def api_docs():
        """Swagger UI servi par l'application (static/vendor/swagger-ui), sous la même CSP que le reste."""
        return HTMLResponse(
            '<!DOCTYPE html><html lang="fr"><head><meta charset="utf-8"><title>QuietHive — API</title>'
            '<meta name="viewport" content="width=device-width, initial-scale=1">'
            '<link rel="icon" href="/static/favicon.svg">'
            '<link rel="stylesheet" href="/static/vendor/swagger-ui/swagger-ui.css"></head>'
            '<body><div id="swagger-ui"></div>'
            '<script src="/static/vendor/swagger-ui/swagger-ui-bundle.js"></script>'
            '<script src="/static/vendor/swagger-ui/init.js"></script></body></html>')
    from .api import v1
    from .ui import admin, auth, enseignant, plateforme

    app.include_router(auth.router)
    app.include_router(enseignant.router)
    app.include_router(admin.router)
    app.include_router(plateforme.router)
    app.include_router(v1.router)
    app.mount("/static", StaticFiles(directory=str(Path(__file__).parent / "static")), name="static")

    from .common import TEMPLATES
    from .site import domaine_autorise, resoudre

    LIBRES = ("/static/", "/sante", "/_tls/")
    HSTS = settings().qh_public_url.startswith("https://")

    @app.middleware("http")
    async def entetes(request: Request, call_next):
        resp = await _par_site(request, call_next)
        h = resp.headers
        h.setdefault("X-Content-Type-Options", "nosniff")
        h.setdefault("X-Frame-Options", "DENY")
        h.setdefault("Referrer-Policy", "same-origin")
        h.setdefault("Content-Security-Policy",
                     "default-src 'self'; img-src 'self' data:; style-src 'self' 'unsafe-inline'; "
                     "script-src 'self'; frame-ancestors 'none'; form-action 'self' https: http:")
        h.setdefault("Permissions-Policy", "camera=(), microphone=(), geolocation=(), payment=(), usb=()")
        if request.url.path.startswith(("/admin", "/plateforme", "/compte", "/api")):
            h.setdefault("Cache-Control", "no-store")
        if HSTS:
            h.setdefault("Strict-Transport-Security", "max-age=31536000")
        return resp

    async def _par_site(request: Request, call_next):
        """Route selon l'hôte : collectivité, administration de la plateforme ou page neutre."""
        path = request.url.path
        if path.startswith(LIBRES):
            return await call_next(request)
        st = await resoudre(request)
        refus = None
        if st.kind == "neutre":
            refus = 200 if path == "/" else 404
        elif st.kind == "tenant" and st.tenant is None:
            refus = 404
        elif st.kind == "tenant" and path.startswith("/plateforme"):
            refus = 404
        elif st.kind == "plateforme" and path.startswith("/api/v1") and not path.startswith("/api/v1/openapi"):
            refus = 404
        if refus is None:
            return await call_next(request)
        if path.startswith("/api/"):
            return JSONResponse({"detail": "introuvable"}, 404)
        return TEMPLATES.TemplateResponse(request, "neutre.html", {"request": request, "inconnu": refus == 404},
                                          status_code=refus)

    @app.get("/_tls/ask", include_in_schema=False)
    async def tls_ask(domain: str = ""):
        """Caddy (TLS à la demande) ne délivre un certificat qu'aux hôtes servis ; bloqué de l'extérieur.
        Inutile avec un certificat fourni ou un front existant : il répond alors toujours 404."""
        ok = settings().qh_tls_ask and await domaine_autorise(domain)
        return JSONResponse({}, 200 if ok else 404)

    def api(request: Request) -> bool:
        return request.url.path.startswith("/api/")

    @app.exception_handler(NonConnecte)
    async def _nc(request: Request, exc: NonConnecte):
        if api(request):
            return JSONResponse({"detail": "non authentifié"}, 401)
        erreur = f"?erreur={exc.code}" if exc.code else ""
        if is_htmx(request):
            return HTMLResponse("", 204, headers={"HX-Redirect": f"/connexion{erreur}"})
        if request.method == "GET" and request.url.path != "/":
            # après la connexion, retour à la page demandée (affiche QR d'une salle, lien d'un courriel)
            from urllib.parse import quote
            demande = request.url.path + (f"?{request.url.query}" if request.url.query else "")
            return RedirectResponse(f"/connexion{erreur}{'&' if erreur else '?'}suite={quote(demande, safe='/')}", 303)
        return RedirectResponse(f"/connexion{erreur}", 303)

    @app.exception_handler(Redirect)
    async def _redir(request: Request, exc: Redirect):
        return RedirectResponse(exc.url, 303)

    @app.exception_handler(ServiceError)
    async def _svc(request: Request, exc: ServiceError):
        if api(request):
            return JSONResponse({"detail": exc.message, "champ": exc.champ}, exc.status)
        if is_htmx(request):
            return toast(exc.message)
        return await render(request, "erreur.html", status=exc.status, message=exc.message)

    @app.exception_handler(RequestValidationError)
    async def _val(request: Request, exc: RequestValidationError):
        if api(request):
            return JSONResponse({"detail": exc.errors()}, 422)
        msg = "; ".join(f"{'.'.join(str(x) for x in e['loc'][1:])} : {e['msg']}" for e in exc.errors())
        if is_htmx(request):
            return toast(f"Saisie invalide : {msg}")
        return await render(request, "erreur.html", status=422, message=f"Saisie invalide : {msg}")

    @app.exception_handler(HTTPException)
    async def _http(request: Request, exc: HTTPException):
        if api(request) or exc.status_code == 401:
            return JSONResponse({"detail": exc.detail}, exc.status_code, headers=exc.headers)
        if is_htmx(request):
            return toast(str(exc.detail))
        return await render(request, "erreur.html", status=exc.status_code, message=str(exc.detail))

    @app.get("/sante", include_in_schema=False)
    async def sante():
        ok_db = True
        try:
            async with dbm.session() as s:
                await s.execute(text("SELECT 1"))
        except Exception:
            ok_db = False
        ok_bao = await vault().health()
        code = 200 if ok_db else 503
        return JSONResponse({"base": ok_db, "coffre": ok_bao, "version": __version__}, code)

    return app


def ips_de_confiance() -> list[str]:
    """Proxys dont uvicorn croit X-Forwarded-For / X-Forwarded-Proto (QH_PROXY_IPS, séparés par des virgules)."""
    return [x.strip() for x in settings().qh_proxy_ips.split(",") if x.strip()] or ["127.0.0.1"]


def main() -> None:
    import uvicorn
    cfg = settings()
    logging.basicConfig(level=cfg.qh_log_level, format="%(asctime)s %(name)s %(levelname)s %(message)s")
    for bruyant in ("httpx", "httpcore", "paramiko", "netmiko", "asyncio"):
        logging.getLogger(bruyant).setLevel(logging.WARNING)
    uvicorn.run("quiethive.web.app:create_app", factory=True, host="0.0.0.0", port=8000, proxy_headers=True,
                forwarded_allow_ips=ips_de_confiance(), access_log=False)
