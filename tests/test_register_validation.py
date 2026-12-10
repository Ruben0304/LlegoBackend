"""Validación del registro (#59): correo, contraseña, nombre y teléfono; el login no cambia."""
import asyncio
import os
from datetime import datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

os.environ.setdefault("MONGODB_URL", "mongodb://localhost:27017")
os.environ.setdefault("GEMINI_API_KEY", "test-gemini-key")
os.environ.setdefault("AWS_ACCESS_KEY_ID", "test")
os.environ.setdefault("AWS_SECRET_ACCESS_KEY", "test")
os.environ.setdefault("AWS_DEFAULT_REGION", "us-east-1")
os.environ.setdefault("AWS_ENDPOINT_URL", "https://s3.amazonaws.com")
os.environ.setdefault("S3_BUCKET_NAME", "test-bucket")

import pytest
from graphql import GraphQLError

import schema.auth.mutations as auth_mutations
import utils.rate_limit as rate_limit
from schema.auth.mutations import validar_registro

OK = dict(name="Ana", email="Ana@X.com", password="secreta123", phone=None)


def _validar(**cambios):
    return validar_registro(**{**OK, **cambios})


def test_datos_validos_se_normalizan():
    assert _validar(name="  Ana  ", phone="5555 5555") == ("Ana", "ana@x.com", "+5355555555")
    assert _validar(phone="+1 305 555 1234")[2] == "+13055551234"


@pytest.mark.parametrize("phone", [None, "", "   "])
def test_telefono_vacio_vale(phone):
    assert _validar(phone=phone)[2] is None


@pytest.mark.parametrize(
    "cambios,texto",
    [
        ({"name": ""}, "nombre es obligatorio"),
        ({"name": "   "}, "nombre es obligatorio"),
        ({"name": "x" * 101}, "nombre no puede superar 100"),
        ({"name": "x" * 100_000}, "nombre no puede superar 100"),
        ({"email": "abc"}, "correo"),
        ({"email": ""}, "correo"),
        ({"email": "a@b"}, "correo"),
        ({"email": "a b@c.com"}, "correo"),
        ({"email": "a@@c.com"}, "correo"),
        ({"email": "a@c..com"}, "correo"),
        ({"email": "a" * 250 + "@x.com"}, "correo"),
        ({"password": ""}, "contraseña"),
        ({"password": "x"}, "contraseña"),
        ({"password": "1234567"}, "contraseña"),
        ({"password": "x" * 129}, "contraseña"),
        ({"phone": "abc"}, "teléfono"),
        ({"phone": "123"}, "teléfono"),
        ({"phone": "5" * 5000}, "teléfono"),
    ],
)
def test_datos_invalidos(cambios, texto):
    with pytest.raises(GraphQLError, match=texto) as e:
        _validar(**cambios)
    assert e.value.extensions["code"] == "VALIDATION_ERROR"


def test_limites_exactos_validos():
    assert _validar(password="x" * 8)[0] == "Ana"
    assert _validar(password="x" * 128)[0] == "Ana"
    assert _validar(name="x" * 100)[0] == "x" * 100


def test_register_rechaza_antes_de_tocar_la_base(monkeypatch):
    monkeypatch.setattr(rate_limit, "redis_client", None)
    rate_limit._memory_fallback.clear()
    repo = SimpleNamespace(get_user_by_email=AsyncMock(), create_user=AsyncMock())
    monkeypatch.setattr(auth_mutations, "auth_repo", repo)
    info = MagicMock()
    info.context = {"user_id": None, "user_role": None, "request": None}
    entrada = SimpleNamespace(name="Ana", email="abc", password="1", phone=None)
    with pytest.raises(GraphQLError, match="correo"):
        asyncio.run(auth_mutations.AuthMutation().register(info=info, input=entrada))
    repo.get_user_by_email.assert_not_awaited()
    repo.create_user.assert_not_awaited()


def test_login_no_aplica_la_regla_de_8_caracteres(monkeypatch):
    monkeypatch.setattr(rate_limit, "redis_client", None)
    rate_limit._memory_fallback.clear()
    usuario = SimpleNamespace(id="507f1f77bcf86cd799439011", name="Ana", email="ana@x.com", phone=None,
                              role="customer", createdAt=datetime(2026, 1, 1))
    monkeypatch.setattr(auth_mutations, "auth_repo", SimpleNamespace(authenticate_user=AsyncMock(return_value=usuario)))
    monkeypatch.setattr(auth_mutations, "create_access_token", lambda data: "tok")
    info = MagicMock()
    info.context = {"user_id": None, "user_role": None, "request": None}
    r = asyncio.run(auth_mutations.AuthMutation().login(
        info=info, input=SimpleNamespace(email="ana@x.com", password="corta")))
    assert r.access_token == "tok"
