"""Limiteurs de débit en mémoire (par instance web)."""
from __future__ import annotations

import time
from collections import defaultdict, deque


class Fenetre:
    """Au plus `n` événements par `secondes` pour une clé."""

    def __init__(self, n: int, secondes: float):
        self.n, self.secondes = n, secondes
        self.ev: dict[str, deque] = defaultdict(deque)

    def _purge(self, key: str) -> deque:
        q = self.ev[key]
        limite = time.monotonic() - self.secondes
        while q and q[0] < limite:
            q.popleft()
        return q

    def depasse(self, key: str) -> bool:
        return len(self._purge(key)) >= self.n

    def ajouter(self, key: str) -> None:
        if len(self.ev) > 50_000:       # clés vides ou anciennes : on fait le ménage plutôt que de grossir sans fin
            for k in [k for k in self.ev if not self._purge(k)]:
                del self.ev[k]
        self._purge(key).append(time.monotonic())

    def prendre(self, key: str) -> bool:
        """Consomme un jeton ; renvoie False si la limite est atteinte."""
        if self.depasse(key):
            return False
        self.ajouter(key)
        return True

    def reset(self, key: str) -> None:
        self.ev.pop(key, None)


ECHECS_CONNEXION = Fenetre(8, 300)          # par compte et par adresse
# Par adresse, tous comptes confondus : large, car une école entière sort souvent par une seule adresse IP.
ECHECS_ADRESSE = Fenetre(60, 300)
# Codes de double authentification faux, par compte (et non par session : une reconnexion ne remet pas à zéro).
ECHECS_TOTP = Fenetre(5, 900)
