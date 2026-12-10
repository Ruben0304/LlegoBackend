"""Correo normalizado (sin espacios, minúsculas) al buscar y al guardar usuarios."""
import re
from datetime import datetime
from unittest.mock import patch

import pytest
from bson import ObjectId

from repositories import auth_repository as modulo
from repositories.auth_repository import AuthRepository


class _Cursor:
    def __init__(self, docs):
        self._docs = docs

    def limit(self, _n):
        return self

    async def to_list(self, length=None):
        return [dict(d) for d in self._docs[:length]]


class _Usuarios:
    """Colección en memoria con lo justo: find (exacto y $regex), find_one e insert_one."""

    def __init__(self, docs=None):
        self.docs = docs or []

    def find(self, filtro, **kwargs):
        cond = filtro.get("email", {})
        if isinstance(cond, dict) and "$regex" in cond:
            flags = re.IGNORECASE if "i" in cond.get("$options", "") else 0
            patron = re.compile(cond["$regex"], flags)
            return _Cursor([d for d in self.docs if patron.match(d.get("email", ""))])
        return _Cursor([d for d in self.docs if d.get("email") == cond])

    async def find_one(self, filtro):
        for d in self.docs:
            if all(d.get(k) == v for k, v in filtro.items()):
                return dict(d)
        return None

    async def insert_one(self, doc):
        doc = dict(doc)
        doc["_id"] = ObjectId()
        self.docs.append(doc)
        return type("R", (), {"inserted_id": doc["_id"]})()

    async def update_one(self, filtro, update, **kwargs):
        for d in self.docs:
            if all(d.get(k) == v for k, v in filtro.items()):
                d.update(update.get("$set", {}))
        return None


def _cuenta(email="ana@x.com", **extra):
    doc = {
        "_id": ObjectId(),
        "name": "Ana",
        "email": email,
        "username": "ana",
        "role": "customer",
        "wallet": {"local": 0.0, "usd": 0.0},
        "walletStatus": "active",
        "createdAt": datetime(2026, 1, 1),
    }
    doc.update(extra)
    return doc


def _mock_db(usuarios):
    return patch.object(modulo, "get_database", return_value={"users": usuarios})


def test_normalize_email_quita_espacios_y_mayusculas():
    repo = AuthRepository()
    assert repo._normalize_email("  Ana@X.Com ") == "ana@x.com"
    assert repo._normalize_email(None) == ""
    assert repo._normalize_email("   ") == ""


@pytest.mark.asyncio
async def test_login_con_mayusculas_y_espacios_encuentra_cuenta_en_minusculas():
    usuarios = _Usuarios([_cuenta("ana@x.com")])
    repo = AuthRepository()
    with _mock_db(usuarios):
        usuario = await repo.get_user_by_email("  ANA@X.COM  ")
    assert usuario is not None
    assert usuario.email == "ana@x.com"


@pytest.mark.asyncio
async def test_login_tambien_encuentra_cuentas_legacy_con_mayusculas():
    usuarios = _Usuarios([_cuenta("Ana@X.com")])
    repo = AuthRepository()
    with _mock_db(usuarios):
        usuario = await repo.get_user_by_email("ana@x.com")
    assert usuario is not None
    assert usuario.email == "Ana@X.com"
    assert str(usuario.id) == str(usuarios.docs[0]["_id"])


@pytest.mark.asyncio
async def test_create_user_guarda_el_correo_en_minusculas_y_username_normalizado():
    usuarios = _Usuarios()
    with _mock_db(usuarios):
        usuario = await AuthRepository().create_user(
            name="Ana", email="  Ana.Lopez@X.COM ", password="Secreta123!"
        )
    assert usuario.email == "ana.lopez@x.com"
    assert usuario.username == "ana.lopez"
    assert usuarios.docs[0]["email"] == "ana.lopez@x.com"


@pytest.mark.asyncio
async def test_upsert_social_enlaza_por_correo_sin_distinguir_mayusculas():
    cuenta = _cuenta("Ana@X.com")
    usuarios = _Usuarios([cuenta])
    with _mock_db(usuarios):
        usuario = await AuthRepository().upsert_social_user(
            email=" ANA@x.com", provider="google", provider_user_id="g-1"
        )
    assert str(usuario.id) == str(cuenta["_id"])
    assert cuenta["providerUserId"] == "g-1"
    assert len(usuarios.docs) == 1


@pytest.mark.asyncio
async def test_upsert_social_crea_con_correo_normalizado_y_username_derivado():
    usuarios = _Usuarios()
    with _mock_db(usuarios):
        usuario = await AuthRepository().upsert_social_user(
            email="  Luis.Perez@X.COM ", provider="apple", provider_user_id="a-1"
        )
    assert usuario.email == "luis.perez@x.com"
    assert usuario.username == "luis.perez"
    assert usuario.name == "luis.perez"
