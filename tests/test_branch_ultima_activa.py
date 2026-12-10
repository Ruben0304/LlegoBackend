"""#48: no se borra ni se desactiva la última sucursal activa de un negocio."""

import asyncio
import os
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from graphql import GraphQLError

os.environ.setdefault("MONGODB_URL", "mongodb://localhost:27017")
os.environ.setdefault("GEMINI_API_KEY", "test")
os.environ.setdefault("AWS_ACCESS_KEY_ID", "test")
os.environ.setdefault("AWS_DEFAULT_REGION", "us-east-1")
os.environ.setdefault("AWS_ENDPOINT_URL", "http://localhost")
os.environ.setdefault("AWS_SECRET_ACCESS_KEY", "test")
os.environ.setdefault("S3_BUCKET_NAME", "test")

import schema.branches.mutations as branch_mutations
from schema.branches.inputs import UpdateBranchInput


def _branch(id_, active=True):
    return SimpleNamespace(
        id=id_, businessId="biz", isActive=active, avatar=None, coverImage=None,
        useAppMessaging=False,
    )


def _patch(monkeypatch, branch, hermanas):
    def _auth(jwt, info):
        info.context["user_id"] = "user-1"

    m = branch_mutations
    monkeypatch.setattr(m, "apply_optional_jwt", _auth)
    monkeypatch.setattr(m.access_checker, "require_branch_access", AsyncMock())
    monkeypatch.setattr(m.branches_repo, "get_by_id", AsyncMock(return_value=branch))
    monkeypatch.setattr(m.branches_repo, "get_by_business", AsyncMock(return_value=[branch, *hermanas]))
    monkeypatch.setattr(m.orders_repo, "count_active_for_branch", AsyncMock(return_value=0))
    borrar = AsyncMock(return_value=True)
    monkeypatch.setattr(m.branches_repo, "delete", borrar)
    monkeypatch.setattr(m.branches_repo, "update", AsyncMock(return_value=None))
    monkeypatch.setattr(m.products_repo, "get_by_branch", AsyncMock(return_value=[]))
    monkeypatch.setattr(m.store_locations_repo, "delete", AsyncMock())
    monkeypatch.setattr(m.store_locations_repo, "set_active", AsyncMock())
    monkeypatch.setattr(m, "delete_file", AsyncMock())
    return borrar


def _delete():
    return asyncio.run(
        branch_mutations.BranchMutation().delete_branch(info=SimpleNamespace(context={}), branch_id="b1")
    )


def _desactivar():
    return asyncio.run(
        branch_mutations.BranchMutation().update_branch(
            info=SimpleNamespace(context={}), branch_id="b1", input=UpdateBranchInput(isActive=False)
        )
    )


def test_delete_ultima_activa_rechaza(monkeypatch):
    borrar = _patch(monkeypatch, _branch("b1"), [_branch("b2", active=False)])
    with pytest.raises(GraphQLError, match="última sucursal activa") as exc:
        _delete()
    assert exc.value.extensions["code"] == "VALIDATION_ERROR"
    borrar.assert_not_awaited()


def test_delete_unica_sucursal_rechaza(monkeypatch):
    borrar = _patch(monkeypatch, _branch("b1"), [])
    with pytest.raises(GraphQLError, match="última sucursal activa"):
        _delete()
    borrar.assert_not_awaited()


def test_delete_con_otra_activa_borra(monkeypatch):
    borrar = _patch(monkeypatch, _branch("b1"), [_branch("b2")])
    assert _delete() is True
    borrar.assert_awaited_once()


def test_delete_sucursal_inactiva_se_permite(monkeypatch):
    borrar = _patch(monkeypatch, _branch("b1", active=False), [_branch("b2")])
    assert _delete() is True
    borrar.assert_awaited_once()


def test_desactivar_ultima_activa_rechaza(monkeypatch):
    _patch(monkeypatch, _branch("b1"), [_branch("b2", active=False)])
    with pytest.raises(GraphQLError, match="desactivar la última sucursal activa") as exc:
        _desactivar()
    assert exc.value.extensions["code"] == "VALIDATION_ERROR"
    branch_mutations.store_locations_repo.set_active.assert_not_awaited()
    branch_mutations.branches_repo.update.assert_not_awaited()


def test_desactivar_con_otra_activa_pasa_el_guard(monkeypatch):
    _patch(monkeypatch, _branch("b1"), [_branch("b2")])
    # update devuelve None -> "Error al actualizar": prueba que llegó a escribir
    with pytest.raises(Exception, match="Error al actualizar la sucursal"):
        _desactivar()
    branch_mutations.branches_repo.update.assert_awaited_once()
