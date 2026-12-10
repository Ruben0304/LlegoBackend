"""#55: no se borra una sucursal con pedidos en curso."""

import asyncio
import os
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest
from bson import ObjectId

os.environ.setdefault("MONGODB_URL", "mongodb://localhost:27017")
os.environ.setdefault("GEMINI_API_KEY", "test")
os.environ.setdefault("AWS_ACCESS_KEY_ID", "test")
os.environ.setdefault("AWS_DEFAULT_REGION", "us-east-1")
os.environ.setdefault("AWS_ENDPOINT_URL", "http://localhost")
os.environ.setdefault("AWS_SECRET_ACCESS_KEY", "test")
os.environ.setdefault("S3_BUCKET_NAME", "test")

import repositories.orders_repository as orders_module
import schema.branches.mutations as branch_mutations
from repositories.orders_repository import OrderRepository


class _Coleccion:
    def __init__(self, n):
        self.n = n
        self.query = None

    async def count_documents(self, query):
        self.query = query
        return self.n


def test_count_active_excluye_solo_estados_finales():
    col = _Coleccion(2)
    repo = OrderRepository()
    bid = str(ObjectId())
    with patch.object(repo, "_get_collection", return_value=col):
        assert asyncio.run(repo.count_active_for_branch(bid)) == 2
    assert col.query["branchId"] == {"$in": [ObjectId(bid)]}
    assert set(col.query["status"]["$nin"]) == {"delivered", "cancelled", "rejected_by_store"}


def test_count_active_sin_ids_no_consulta():
    col = _Coleccion(5)
    repo = OrderRepository()
    with patch.object(repo, "_get_collection", return_value=col):
        assert asyncio.run(repo.count_active_for_branches([])) == 0
    assert col.query is None


def _patch(monkeypatch, active):
    def _auth(jwt, info):
        info.context["user_id"] = "user-1"

    monkeypatch.setattr(branch_mutations, "apply_optional_jwt", _auth)
    monkeypatch.setattr(
        branch_mutations.access_checker, "require_branch_access", AsyncMock(return_value=None)
    )
    branch = SimpleNamespace(id="b1", businessId="biz", isActive=True, avatar="a.png", coverImage=None)
    otra = SimpleNamespace(id="b2", isActive=True)
    monkeypatch.setattr(branch_mutations.branches_repo, "get_by_id", AsyncMock(return_value=branch))
    monkeypatch.setattr(
        branch_mutations.branches_repo, "get_by_business", AsyncMock(return_value=[branch, otra])
    )
    monkeypatch.setattr(
        branch_mutations.orders_repo, "count_active_for_branch", AsyncMock(return_value=active)
    )
    borrar = AsyncMock(return_value=True)
    monkeypatch.setattr(branch_mutations.branches_repo, "delete", borrar)
    monkeypatch.setattr(branch_mutations.products_repo, "get_by_branch", AsyncMock(return_value=[]))
    monkeypatch.setattr(branch_mutations.store_locations_repo, "delete", AsyncMock())
    monkeypatch.setattr(branch_mutations, "delete_file", AsyncMock())
    return borrar


def _delete():
    return asyncio.run(
        branch_mutations.BranchMutation().delete_branch(
            info=SimpleNamespace(context={}), branch_id="b1"
        )
    )


def test_delete_branch_bloqueado_con_pedidos_en_curso(monkeypatch):
    borrar = _patch(monkeypatch, active=1)
    with pytest.raises(Exception, match="pedidos en curso"):
        _delete()
    borrar.assert_not_awaited()
    branch_mutations.delete_file.assert_not_awaited()


def test_delete_branch_sin_pedidos_en_curso_borra(monkeypatch):
    borrar = _patch(monkeypatch, active=0)
    assert _delete() is True
    borrar.assert_awaited_once()
