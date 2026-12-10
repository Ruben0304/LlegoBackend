"""Roles privilegiados vigentes, leídos de la base (M6).

El JWT dura 30 días y lleva el rol: a quien se le quitaba el rol de admin (o se le borraba
la cuenta) seguía entrando con su token hasta que caducara. `require_role` y
`apply_optional_jwt` son síncronos y tienen más de cien llamadas, así que en vez de consultar
la base en cada petición se guarda en memoria quién tiene cada rol privilegiado y se refresca
cada `INTERVALO_S` segundos (worker en clients/lifespan.py).
"""
import asyncio
import logging
from typing import Dict, Optional, Set

from clients.mongodb_client import get_database

logger = logging.getLogger(__name__)

ROLES_PRIVILEGIADOS = ("admin", "manager", "risk_admin")
INTERVALO_S = 60
REINTENTO_MAX_S = 30  # tope del backoff (1, 2, 4... s) mientras no haya una primera lectura

# None hasta la primera lectura.
_vigentes: Optional[Dict[str, Set[str]]] = None
# El servidor (lifespan) lo activa: sin lectura válida los roles privilegiados NO se conceden
# (falla cerrada). Apagado, None confía en el token (pruebas unitarias sin arranque).
_exigir_carga = False


def exigir_carga() -> None:
    global _exigir_carga
    _exigir_carga = True


async def refrescar(db=None) -> None:
    """Relee de `users` quién tiene cada rol privilegiado. Si falla, se queda la lectura anterior."""
    global _vigentes
    db = db if db is not None else get_database()
    nuevos: Dict[str, Set[str]] = {rol: set() for rol in ROLES_PRIVILEGIADOS}
    cursor = db["users"].find({"role": {"$in": list(ROLES_PRIVILEGIADOS)}}, {"role": 1})
    for doc in await cursor.to_list(length=None):
        nuevos[doc["role"]].add(str(doc["_id"]))
    _vigentes = nuevos


async def mantener() -> None:
    """Worker: relee cada `INTERVALO_S`; mientras no haya una primera lectura reintenta con backoff corto."""
    backoff = 1
    while True:
        if _vigentes is None:
            espera, backoff = backoff, min(backoff * 2, REINTENTO_MAX_S)
        else:
            espera = INTERVALO_S
        await asyncio.sleep(espera)
        try:
            await refrescar()
        except Exception as e:
            logger.error(f"Error refreshing roles: {e}", exc_info=True)


def rol_vigente(user_id: Optional[str], rol_del_token: Optional[str]) -> Optional[str]:
    """El rol con que se atiende la petición.

    Un rol privilegiado del token solo vale si la base lo confirma; si la base le da otro rol
    privilegiado se usa ese, y si no tiene ninguno pasa a `customer`. Los demás roles
    (customer, merchant...) no dan permisos especiales y se dejan como vienen.
    """
    if rol_del_token not in ROLES_PRIVILEGIADOS:
        return rol_del_token
    if _vigentes is None:
        return "customer" if _exigir_carga else rol_del_token
    # El sandbox E2E usa otra base (sus admins no están en la caché) y firma sus tokens con
    # otro secreto, así que no sirven fuera de él (core/sandbox.py)
    from core.sandbox import is_sandbox

    if is_sandbox():
        return rol_del_token
    uid = str(user_id)
    if uid in _vigentes[rol_del_token]:
        return rol_del_token
    for rol in ROLES_PRIVILEGIADOS:
        if uid in _vigentes[rol]:
            return rol
    return "customer"
