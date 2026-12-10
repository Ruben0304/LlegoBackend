"""#55: no se elimina un negocio si alguna sucursal tiene pedidos en curso."""

import asyncio
import os
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

os.environ.setdefault("MONGODB_URL", "mongodb://localhost:27017")
os.environ.setdefault("GEMINI_API_KEY", "test")
os.environ.setdefault("AWS_ACCESS_KEY_ID", "test")
os.environ.setdefault("AWS_DEFAULT_REGION", "us-east-1")
os.environ.setdefault("AWS_ENDPOINT_URL", "http://localhost")
os.environ.setdefault("AWS_SECRET_ACCESS_KEY", "test")
os.environ.setdefault("S3_BUCKET_NAME", "test")

import schema.businesses.mutations as busm


def _patch(monkeypatch, active):
    def _auth(jwt, info):
        info.context["user_id"] = "user-1"

    monkeypatch.setattr(busm, "apply_optional_jwt", _auth)
    monkeypatch.setattr(
        busm.businesses_repo, "get_by_id", AsyncMock(return_value=SimpleNamespace(ownerId="user-1"))
    )
    monkeypatch.setattr(
        busm.branches_repo,
        "get_by_business",
        AsyncMock(return_value=[SimpleNamespace(id="b1"), SimpleNamespace(id="b2")]),
    )
    count = AsyncMock(return_value=active)
    monkeypatch.setattr(busm.orders_repo, "count_active_for_branches", count)
    branch_delete = AsyncMock(return_value=True)
    business_delete = AsyncMock(return_value=True)
    monkeypatch.setattr(busm.branches_repo, "delete", branch_delete)
    monkeypatch.setattr(busm.businesses_repo, "delete", business_delete)
    monkeypatch.setattr(busm.users_repo, "remove_business_id", AsyncMock())
    return count, branch_delete, business_delete


def _delete():
    return asyncio.run(
        busm.BusinessMutation().delete_business(info=SimpleNamespace(context={}), business_id="x")
    )


def test_delete_business_bloqueado_con_pedidos_en_curso(monkeypatch):
    count, branch_delete, business_delete = _patch(monkeypatch, active=1)
    with pytest.raises(Exception, match="No puedes eliminar el negocio mientras sus sucursales"):
        _delete()
    count.assert_awaited_once_with(["b1", "b2"])
    branch_delete.assert_not_awaited()
    business_delete.assert_not_awaited()


def test_delete_business_sin_pedidos_en_curso_borra(monkeypatch):
    _, branch_delete, business_delete = _patch(monkeypatch, active=0)
    assert _delete() is True
    assert branch_delete.await_count == 2
    business_delete.assert_awaited_once()
