"""Isolation des collectivités par la sécurité au niveau des lignes (le rôle applicatif ne peut pas la contourner)."""
import uuid

import pytest
from sqlalchemy import select, text
from sqlalchemy.exc import DBAPIError

from quiethive import db as dbm
from quiethive.models import Equipement, Salle, Utilisateur


async def test_chaque_tenant_ne_voit_que_ses_salles(demo):
    vus = {}
    for slug, t in demo.items():
        async with dbm.session(t.id) as s:
            salles = (await s.scalars(select(Salle))).all()
            assert salles and all(x.tenant_id == t.id for x in salles)
            vus[slug] = {x.id for x in salles}
    assert not vus["beaulieu"] & vus["valdeloire"]


async def test_sans_tenant_aucune_ligne(demo):
    async with dbm.session() as s:
        assert (await s.scalars(select(Salle))).all() == []
        assert (await s.scalars(select(Equipement))).all() == []
        assert (await s.scalars(select(Utilisateur))).all() == []


async def test_ecriture_vers_un_autre_tenant_refusee(demo):
    a, b = demo["beaulieu"], demo["valdeloire"]
    async with dbm.session(a.id) as s:
        etab = (await s.execute(text("SELECT id FROM etablissement LIMIT 1"))).scalar()
    with pytest.raises(DBAPIError):
        async with dbm.session(b.id) as s:
            # établissement de A, ligne étiquetée A, mais session de B : WITH CHECK refuse
            await s.execute(text("INSERT INTO salle (id, tenant_id, etablissement_id, nom) VALUES (:i, :t, :e, 'intrus')"),
                            {"i": uuid.uuid4(), "t": a.id, "e": etab})
            await s.commit()


async def test_role_applicatif_sans_bypassrls(demo):
    async with dbm.session() as s:
        r = (await s.execute(text("SELECT rolsuper, rolbypassrls FROM pg_roles WHERE rolname = current_user"))).one()
        assert r == (False, False)
