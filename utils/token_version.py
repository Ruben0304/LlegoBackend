"""Versión de sesión del usuario (`users.tokenVersion`) para revocar JWT (#8).

El JWT dura 30 días y no hay refresh token. Cada JWT nuevo lleva `tv` (la versión del usuario al
emitirlo) y `logoutAllSessions` / el borrado de cuenta suben `users.tokenVersion`: un token con
`tv` menor que el actual deja de valer, y también si el usuario ya no existe (cuenta borrada). Un token sin `tv` (anterior a este cambio) vale hasta que
caduque, para no echar a las apps ya publicadas. La versión NO está en el modelo `User` ni en
`UserType` (trampa de CLAUDE.md): vive solo en el documento Mongo y se lee/escribe directo.

`apply_optional_jwt` y los chequeos REST son síncronos y tienen más de cien llamadas, así que la
lectura usa un cliente pymongo síncrono propio (bloquea el event loop lo que tarde un `find_one`
por una proyección de un campo) y se cachea por usuario `TTL_S` segundos.

FALLA ABIERTA: si Mongo no responde al comprobar, se acepta el token (su firma y caducidad ya
están validadas) y se avisa en el log. Riesgo: durante la caída un token revocado vuelve a valer;
a cambio, una caída de Mongo no desloguea a todo el mundo ni cada petición espera el timeout
(tras un fallo no se reintenta durante `FALLO_S` segundos).
"""
import logging
import time
from typing import Dict, Optional, Tuple

from bson import ObjectId
from pymongo import MongoClient

from core.config import settings
from core.sandbox import is_sandbox, sandbox_database_name

logger = logging.getLogger(__name__)

TTL_S = 30
MAX_ENTRADAS = 10_000
FALLO_S = 10  # sin reintentar Mongo tras un fallo

_cache: Dict[str, Tuple[int, bool, float]] = {}  # user_id -> (versión, existe, caduca)
_sin_mongo_hasta = 0.0
_cliente: Optional[MongoClient] = None


def _coleccion():
    global _cliente
    if _cliente is None:
        _cliente = MongoClient(
            settings.mongodb_url,
            maxPoolSize=5,
            serverSelectionTimeoutMS=1000,
            connectTimeoutMS=1000,
            socketTimeoutMS=2000,
        )
    nombre = sandbox_database_name() if is_sandbox() else settings.mongodb_database
    return _cliente[nombre]["users"]


def invalidar(user_id: str) -> None:
    _cache.pop(str(user_id), None)


def _estado(user_id: str, fresca: bool = False) -> Optional[Tuple[int, bool]]:
    """(versión, existe) del usuario, o None si no se pudo comprobar. Cachea también el "no existe"."""
    global _sin_mongo_hasta
    uid = str(user_id)
    ahora = time.monotonic()
    if not fresca:
        hit = _cache.get(uid)
        if hit and hit[2] > ahora:
            return hit[0], hit[1]
    if not ObjectId.is_valid(uid):
        return 0, True  # no es un id de Mongo: no hay nada que consultar ni que revocar
    if ahora < _sin_mongo_hasta:
        return None
    try:
        doc = _coleccion().find_one({"_id": ObjectId(uid)}, {"tokenVersion": 1})
    except Exception as e:
        _sin_mongo_hasta = ahora + FALLO_S
        logger.warning(f"tokenVersion: Mongo no responde, se aceptan los tokens sin comprobar ({e})")
        return None
    version = int((doc or {}).get("tokenVersion") or 0)
    existe = doc is not None
    if len(_cache) >= MAX_ENTRADAS:
        for k in [k for k, (_, _, caduca) in _cache.items() if caduca <= ahora]:
            del _cache[k]
        if len(_cache) >= MAX_ENTRADAS:
            _cache.clear()
    _cache[uid] = (version, existe, ahora + TTL_S)
    return version, existe


def version_actual(user_id: str, fresca: bool = False) -> Optional[int]:
    """Versión vigente del usuario (0 si no tiene o no existe), o None si no se pudo comprobar."""
    estado = _estado(user_id, fresca)
    return None if estado is None else estado[0]


def sesion_vigente(payload: dict) -> bool:
    """False si el token trae `tv` y el usuario ya subió de versión o ya no existe (cuenta borrada)."""
    tv = payload.get("tv")
    if tv is None or not payload.get("user_id"):
        return True
    estado = _estado(payload["user_id"])
    return estado is None or (estado[1] and tv >= estado[0])
