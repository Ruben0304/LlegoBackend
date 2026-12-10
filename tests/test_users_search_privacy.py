"""searchUsers: un cliente no ve direcciones ni datos de cuenta ajenos y tiene límite de tasa."""

import asyncio
import os
from datetime import datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

os.environ.setdefault("MONGODB_URL", "mongodb://localhost:27017")
os.environ.setdefault("GEMINI_API_KEY", "test-gemini-key")
os.environ.setdefault("AWS_ACCESS_KEY_ID", "test")
os.environ.setdefault("AWS_SECRET_ACCESS_KEY", "test")
os.environ.setdefault("AWS_DEFAULT_REGION", "us-east-1")
os.environ.setdefault("AWS_ENDPOINT_URL", "https://s3.amazonaws.com")
os.environ.setdefault("S3_BUCKET_NAME", "test-bucket")

import pytest

import schema.users.queries as user_queries
import utils.rate_limit as rate_limit
from core.config import settings
from domain.models import SavedAddress, User
from utils.auth import create_access_token

USER_ID = "507f1f77bcf86cd799439011"


@pytest.fixture(autouse=True)
def entorno(monkeypatch):
    monkeypatch.setattr(rate_limit, "redis_client", None)
    rate_limit._memory_fallback.clear()
    with patch.object(settings, "jwt_secret", "test-jwt-secret-search-0123456789abcdef"):
        yield


def _info():
    info = MagicMock()
    info.context = {"user_id": None, "user_role": None, "request": None}
    return info


def _token(role):
    return create_access_token({"user_id": USER_ID, "role": role})


def _victima():
    # User real: pasa por to_strawberry_dict y UserType(**datos) sin mocks
    return User(
        _id="507f1f77bcf86cd799439022",
        name="Ana",
        email="ana@gmail.com",
        username="ana",
        phone="+5355555555",
        createdAt=datetime(2026, 1, 1),
        applePrivateEmail="x@privaterelay.appleid.com",
        providerUserId="apple-123",
        lastSeenAt=datetime(2026, 11, 1),
        defaultAddressId="a1",
        savedAddresses=[
            SavedAddress(id="a1", label="Casa", street="Calle 23 #45", latitude=23.1, longitude=-82.3)
        ],
    )


def _buscar(monkeypatch, rol, query="ana"):
    monkeypatch.setattr(user_queries, "users_repo", SimpleNamespace(search=AsyncMock(return_value=[_victima()])))
    return asyncio.run(user_queries.UserQuery().search_users(info=_info(), query=query, jwt=_token(rol)))


def test_cliente_no_ve_direcciones_ni_datos_de_cuenta(monkeypatch):
    [u] = _buscar(monkeypatch, "customer")
    assert u.savedAddresses == []
    assert u.defaultAddressId is None
    assert u.phone is None
    assert u.email == "a***@gmail.com"
    assert u.applePrivateEmail is None and u.providerUserId is None and u.lastSeenAt is None


def test_admin_si_ve_las_direcciones(monkeypatch):
    [u] = _buscar(monkeypatch, "admin")
    assert [d.street for d in u.savedAddresses] == ["Calle 23 #45"]
    assert (u.savedAddresses[0].latitude, u.savedAddresses[0].longitude) == (23.1, -82.3)
    assert u.email == "ana@gmail.com"


def test_search_users_tiene_limite_de_tasa(monkeypatch):
    for _ in range(30):
        _buscar(monkeypatch, "customer")
    with pytest.raises(Exception, match="Rate limit"):
        _buscar(monkeypatch, "customer")
