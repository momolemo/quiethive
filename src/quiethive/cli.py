"""Commandes : web, worker, migrate, création de tenant et d'admin plateforme, démo."""
from __future__ import annotations

import argparse
import asyncio
import os
import sys


def _migrate() -> None:
    from alembic import command
    from alembic.config import Config
    from importlib.resources import files
    cfg = Config()
    cfg.set_main_option("script_location", str(files("quiethive") / "migrations"))
    command.upgrade(cfg, "head")
    from .services.plateforme import installer_profils
    n = asyncio.run(installer_profils())
    print(f"migrations appliquées ; {n} profil(s) constructeur fourni(s) installé(s)")


def _sante_worker(max_s: int = 600) -> int:
    """0 si la boucle a réussi un passage depuis moins de `max_s` secondes (métrique du worker local)."""
    import time
    import urllib.request
    port = os.environ.get("QH_METRICS_PORT", "9100")
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/metrics", timeout=4) as r:
            lignes = r.read().decode().splitlines()
    except OSError as e:
        print(f"worker injoignable : {e}", file=sys.stderr)
        return 1
    dernier = next((float(x.split()[1]) for x in lignes
                    if x.startswith("quiethive_dernier_passage_timestamp_secondes ")), 0.0)
    if time.time() - dernier > max_s:
        print("aucun passage réussi de la boucle " + (f"depuis {int(time.time() - dernier)} s" if dernier else
                                                      "depuis le démarrage"), file=sys.stderr)
        return 1
    return 0


def main(argv: list[str] | None = None) -> None:
    import warnings
    warnings.filterwarnings("ignore", category=DeprecationWarning, message=r".*(httpx2|joserfc)")  # Authlib
    p = argparse.ArgumentParser(prog="quiethive")
    sub = p.add_subparsers(dest="cmd", required=True)
    sub.add_parser("web", help="lancer l'interface et l'API")
    sub.add_parser("worker", help="lancer la boucle de réconciliation")
    sub.add_parser("sante-worker", help="contrôle de santé du worker : échoue si la boucle ne tourne plus")
    sub.add_parser("migrate", help="appliquer les migrations Alembic et installer les profils fournis")
    t = sub.add_parser("create-tenant", help="créer une collectivité et son compte admin de secours")
    t.add_argument("slug")
    t.add_argument("nom")
    t.add_argument("--admin", default="admin")
    t.add_argument("--email", default="")
    a = sub.add_parser("create-platform-admin", help="créer un admin plateforme")
    a.add_argument("login")
    a.add_argument("--password", default=os.environ.get("QH_PLATFORM_PASSWORD"))
    sub.add_parser("calendrier", help="télécharger tout de suite le calendrier officiel (vacances, jours fériés)")
    d = sub.add_parser("demo", help="charger les données de démonstration du labo simulé")
    d.add_argument("--labsim-ip-prefix", default="")
    args = p.parse_args(argv)

    if args.cmd == "web":
        from .web.app import main as web
        web()
    elif args.cmd == "worker":
        from .worker.main import main as worker
        worker()
    elif args.cmd == "sante-worker":
        sys.exit(_sante_worker())
    elif args.cmd == "migrate":
        _migrate()
    elif args.cmd == "create-tenant":
        from .services.plateforme import creer_tenant
        from .services.schemas import TenantIn
        tn, pw = asyncio.run(creer_tenant(TenantIn(slug=args.slug, nom=args.nom, admin_login=args.admin,
                                                   admin_email=args.email)))
        print(f"tenant {tn.slug} créé ; admin de secours : {args.admin} / {pw}")
    elif args.cmd == "create-platform-admin":
        from .services.plateforme import creer_platform_user
        try:
            u, pw = asyncio.run(creer_platform_user(args.login, args.password))
        except Exception as e:
            print(f"erreur : {getattr(e, 'message', e)}", file=sys.stderr)
            sys.exit(1)
        print(f"admin plateforme {u.login} créé ; mot de passe : {pw}")
    elif args.cmd == "calendrier":
        from .services.calendrier import synchroniser
        try:
            n = asyncio.run(synchroniser())
        except Exception as e:
            print(f"erreur : {e}", file=sys.stderr)
            sys.exit(1)
        print(f"calendrier officiel : {n['vacances']} périodes de vacances, {n['feries']} jours fériés")
    elif args.cmd == "demo":
        from .demo import charger
        asyncio.run(charger())


if __name__ == "__main__":
    main()
