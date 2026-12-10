"""Revocación de sesión con `users.tokenVersion` (#8): claim `tv`, logoutAllSessions, caché y fallo abierto."""
import asyncio
import os
from datetime import datetime, timedelta
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

os.environ.setdefault("MONGODB_URL", "mongodb://localhost:27017")
os.environ.setdefault("GEMINI_API_KEY", "test-gemini-key")
os.environ.setdefault("AWS_ACCESS_KEY_ID", "test")
os.environ.setdefault("AWS_SECRET_ACCESS_KEY", "test")
os.environ.setdefault("AWS_DEFAULT_REGION", "us-east-1")
os.environ.setdefault("AWS_ENDPOINT_URL", "https://s3.amazonaws.com")
os.environ.setdefault("S3_BUCKET_NAME", "test-bucket")

import pytest
from bson import ObjectId
from graphql import GraphQLError
from jose import jwt as jose_jwt

import repositories.user_repository as user_repository
import schema.auth.mutations as auth_mutations
import utils.token_version as tv
from core.config import settings
from utils import auth
from utils.graphql_auth import apply_optional_jwt

UID = "507f1f77bcf86cd799439011"


class Usuarios:
    """Colección falsa con la cara síncrona (lectura de utils/token_version) y la async (repo)."""

    def __init__(self):
        self.versiones = {}
        self.lecturas = 0
        self.caida = False

    def find_one(self, filtro, proyeccion=None):
        self.lecturas += 1
        if self.caida:
            raise RuntimeError("mongo caído")
        if filtro["_id"] not in self.versiones:
            return None  # el usuario no existe
        return {"tokenVersion": self.versiones[filtro["_id"]]}

    async def update_one(self, filtro, cambio):
        v = self.versiones.get(filtro["_id"], 0) + cambio["$inc"]["tokenVersion"]
        self.versiones[filtro["_id"]] = v
        return SimpleNamespace(matched_count=1)


@pytest.fixture
def usuarios(monkeypatch):
    col = Usuarios()
    col.versiones[ObjectId(UID)] = 0  # el usuario de los tests existe
    monkeypatch.setattr(tv, "_coleccion", lambda: col)
    monkeypatch.setattr(user_repository, "get_database", lambda: {"users": col})
    tv._cache.clear()
    monkeypatch.setattr(tv, "_sin_mongo_hasta", 0.0)
    with patch.object(settings, "jwt_secret", "test-jwt-secret-sesiones-0123456789abcdef"):
        yield col
    tv._cache.clear()


@pytest.fixture
def reloj(monkeypatch):
    t = [1000.0]
    monkeypatch.setattr(tv, "time", SimpleNamespace(monotonic=lambda: t[0]))
    return t


def _info():
    info = MagicMock()
    info.context = {"user_id": None, "user_role": None, "request": None}
    return info


def _token(**extra):
    return auth.create_access_token({"user_id": UID, "role": "customer", **extra})


def _sin_tv():
    """Token como los emitidos antes del cambio: firmado, sin claim `tv`."""
    return jose_jwt.encode(
        {"user_id": UID, "role": "customer", "exp": datetime.utcnow() + timedelta(days=1)},
        auth._get_jwt_secret(),
        algorithm=auth.ALGORITHM,
    )


def _valida(token):
    return apply_optional_jwt(token, _info())


def test_token_nuevo_lleva_tv(usuarios):
    assert auth.decode_access_token(_token())["tv"] == 0
    usuarios.versiones[ObjectId(UID)] = 3
    assert auth.decode_access_token(_token())["tv"] == 3


def test_token_nuevo_ignora_la_cache_de_otro_worker(usuarios):
    assert tv.version_actual(UID) == 0  # cacheada
    usuarios.versiones[ObjectId(UID)] = 2  # otro worker hizo logout
    assert auth.decode_access_token(_token())["tv"] == 2


def test_logout_all_sessions_invalida_los_tokens_anteriores(usuarios):
    viejo = _token()
    assert _valida(viejo) == UID
    assert asyncio.run(auth_mutations.AuthMutation().logout_all_sessions(info=_info(), jwt=viejo)) is True
    assert usuarios.versiones[ObjectId(UID)] == 1
    with pytest.raises(GraphQLError, match="Sesión caducada") as e:
        _valida(viejo)
    assert e.value.extensions["code"] == "UNAUTHENTICATED"
    assert _valida(_token()) == UID  # el login posterior lleva tv=1


def test_token_sin_tv_se_acepta(usuarios):
    usuarios.versiones[ObjectId(UID)] = 5
    assert _valida(_sin_tv()) == UID


def test_token_con_tv_viejo_se_rechaza(usuarios):
    usuarios.versiones[ObjectId(UID)] = 2
    with pytest.raises(GraphQLError, match="Sesión caducada"):
        _valida(_token(tv=1))
    assert _valida(_token(tv=2)) == UID


def test_rest_rechaza_token_revocado(usuarios):
    viejo = _token()
    assert auth.get_current_user_id_from_header(f"Bearer {viejo}") == UID
    asyncio.run(user_repository.UserRepository().bump_token_version(UID))
    assert auth.get_current_user_id_from_header(f"Bearer {viejo}") is None


def test_la_cache_expira(usuarios, reloj):
    assert tv.version_actual(UID) == 0
    assert tv.version_actual(UID) == 0
    assert usuarios.lecturas == 1
    usuarios.versiones[ObjectId(UID)] = 1  # cambio hecho por otro worker
    reloj[0] += tv.TTL_S - 1
    assert tv.version_actual(UID) == 0  # aún cacheada
    reloj[0] += 2
    assert tv.version_actual(UID) == 1  # caducó: relee
    assert usuarios.lecturas == 2


def test_la_cache_tiene_tope(usuarios, monkeypatch):
    monkeypatch.setattr(tv, "MAX_ENTRADAS", 3)
    for _ in range(10):
        tv.version_actual(str(ObjectId()))
    assert len(tv._cache) <= 3


def test_mongo_caido_falla_abierto_sin_reintentar(usuarios, reloj, caplog):
    token = _token(tv=0)
    usuarios.versiones[ObjectId(UID)] = 9
    usuarios.caida = True
    with caplog.at_level("WARNING"):
        assert _valida(token) == UID  # firma y caducidad válidas: pasa
    assert "tokenVersion" in caplog.text
    lecturas = usuarios.lecturas
    assert _valida(token) == UID
    assert usuarios.lecturas == lecturas  # no reintenta durante FALLO_S
    # emitir un token sin Mongo no lleva tv
    assert "tv" not in auth.decode_access_token(_token())
    usuarios.caida = False
    reloj[0] += tv.FALLO_S + 1
    with pytest.raises(GraphQLError, match="Sesión caducada"):
        _valida(token)  # recuperado Mongo, el token revocado deja de valer


def test_token_con_tv_de_usuario_inexistente_se_rechaza(usuarios):
    del usuarios.versiones[ObjectId(UID)]  # cuenta borrada
    with pytest.raises(GraphQLError, match="Sesión caducada"):
        _valida(_token(tv=0))
    assert tv.version_actual(UID) == 0  # sigue siendo un int para quien firma tokens
    lecturas = usuarios.lecturas
    with pytest.raises(GraphQLError, match="Sesión caducada"):
        _valida(_token(tv=0))
    assert usuarios.lecturas == lecturas  # el "no existe" también se cachea


def test_token_sin_tv_de_usuario_inexistente_se_acepta(usuarios):
    del usuarios.versiones[ObjectId(UID)]
    assert _valida(_sin_tv()) == UID


def test_mongo_caido_no_se_confunde_con_usuario_inexistente(usuarios, reloj):
    del usuarios.versiones[ObjectId(UID)]
    usuarios.caida = True
    assert _valida(_token(tv=0)) == UID  # no pude consultar: falla abierto
    usuarios.caida = False
    reloj[0] += tv.FALLO_S + 1
    with pytest.raises(GraphQLError, match="Sesión caducada"):
        _valida(_token(tv=0))


def test_id_que_no_es_objectid_no_consulta(usuarios):
    t = auth.create_access_token({"user_id": "u1", "role": "customer"})
    assert auth.decode_access_token(t)["tv"] == 0
    assert usuarios.lecturas == 0
