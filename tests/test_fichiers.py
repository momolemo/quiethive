"""Import : même format que l'export, simulation sans écriture, erreurs par ligne."""
from sqlalchemy import func, select

from quiethive.models import Salle
from quiethive.services import fichiers


async def test_aller_retour_et_simulation(ctx_de):
    ctx = await ctx_de("beaulieu", "admin")
    lignes = await fichiers.exporter(ctx, "salles-bornes")
    csv, _ = fichiers.ecrire("salles-bornes", lignes, "csv")
    r = await fichiers.importer(ctx, "salles-bornes", csv, "x.csv", simulation=True)
    assert r.compte("erreur") == 0 and r.compte("inchange") == len(lignes)
    avant = await ctx.db.scalar(select(func.count()).select_from(Salle))
    ajout = csv + "École élémentaire Jean-Jaurès;Salle 99;10.99.12.3;20;AP-JAU-S99;\n".encode()
    ajout += "École élémentaire Jean-Jaurès;Salle 98;10.0.0.1;1;AP-X;\n".encode()
    r = await fichiers.importer(ctx, "salles-bornes", ajout, "x.csv", simulation=True)
    assert r.compte("ajout") == 1 and r.compte("erreur") == 1
    assert await ctx.db.scalar(select(func.count()).select_from(Salle)) == avant     # rien d'écrit
    xlsx, _ = fichiers.ecrire("salles-bornes", lignes, "xlsx")
    r = await fichiers.importer(ctx, "salles-bornes", xlsx, "x.xlsx", simulation=True)
    assert r.compte("erreur") == 0
