"""Chargement des drivers par entry points (groupe « quiethive.drivers »)."""
from __future__ import annotations

import logging
from functools import lru_cache
from importlib.metadata import entry_points

from .base import Driver

log = logging.getLogger(__name__)


@lru_cache
def drivers() -> dict[str, type[Driver]]:
    out: dict[str, type[Driver]] = {}
    for ep in entry_points(group="quiethive.drivers"):
        try:
            cls = ep.load()
        except Exception as e:  # un driver cassé ne doit pas empêcher le démarrage
            log.error("driver %s non chargé : %s", ep.name, e)
            continue
        out[cls.name or ep.name] = cls
    return out


def get(name: str) -> type[Driver]:
    try:
        return drivers()[name]
    except KeyError:
        raise KeyError(f"driver inconnu : {name}") from None


def catalogue() -> list[dict]:
    """Description des drivers, sans les charger côté web au-delà des métadonnées."""
    return [{"name": c.name, "label": c.label, "methode": c.methode, "type": c.type,
             "capabilities": sorted(c.capabilities), "params": c.Params.model_json_schema(),
             "secret": c.Secret.model_json_schema()} for c in drivers().values()]
