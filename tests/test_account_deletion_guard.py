"""#56: no se pide borrar la cuenta con pedidos activos y el worker no borra
a quien aún los tiene (desactiva sus negocios en vez de dejarlos huérfanos)."""

import asyncio
import os
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
from bson import ObjectId

os.environ.setdefault("MONGODB_URL", "mongodb://localhost:27017")
os.environ.setdefault("GEMINI_API_KEY", "test")
os.environ.setdefault("AWS_ACCESS_KEY_ID", "test")
os.environ.setdefault("AWS_DEFAULT_REGION", "us-east-1")
os.environ.setdefault("AWS_ENDPOINT_URL", "http://localhost")
os.environ.setdefault("AWS_SECRET_ACCESS_KEY", "test")
os.environ.setdefault("S3_BUCKET_NAME", "test")

import schema.users.mutations as user_mutations
import services.account_deletion_worker as worker


def _repos(monkeypatch, *, customer=0, courier=0, branch=0, has_courier=True):
    """Parchea los repos del worker. Devuelve (business_update, branch_update, delete)."""
    business = SimpleNamespace(id=ObjectId(), isActive=True)
    br = SimpleNamespace(id=ObjectId(), isActive=True, acceptingOrders=True)
    monkeypatch.setattr(worker.orders_repo, "count_active_for_customer", AsyncMock(return_value=customer))
    monkeypatch.setattr(worker.orders_repo, "count_active_for_delivery_person", AsyncMock(return_value=courier))
    monkeypatch.setattr(worker.orders_repo, "count_active_for_branches", AsyncMock(return_value=branch))
    monkeypatch.setattr(
        worker.delivery_persons_repo,
        "get_by_user_id",
        AsyncMock(return_value=SimpleNamespace(id=ObjectId()) if has_courier else None),
    )
    monkeypatch.setattr(worker.businesses_repo, "get_by_owner", AsyncMock(return_value=[business]))
    monkeypatch.setattr(worker.branches_repo, "get_by_business_ids", AsyncMock(return_value=[br]))
    monkeypatch.setattr(worker.branches_repo, "get_by_business", AsyncMock(return_value=[br]))
    b_update = AsyncMock()
    br_update = AsyncMock()
    monkeypatch.setattr(worker.businesses_repo, "update", b_update)
    monkeypatch.setattr(worker.branches_repo, "update", br_update)
    monkeypatch.setattr(worker.store_locations_repo, "set_active", AsyncMock())
    delete = AsyncMock(return_value=True)
    monkeypatch.setattr(worker.users_repo, "delete", delete)
    monkeypatch.setattr(worker.users_repo, "bump_token_version", AsyncMock(return_value=True))
    return b_update, br_update, delete


@pytest.mark.parametrize("kw", [{"customer": 1}, {"courier": 1}, {"branch": 1}])
def test_has_active_orders_por_cada_rol(monkeypatch, kw):
    _repos(monkeypatch, **kw)
    assert asyncio.run(worker.user_has_active_orders("u1")) is True


def test_has_active_orders_limpio(monkeypatch):
    _repos(monkeypatch, has_courier=False)
    assert asyncio.run(worker.user_has_active_orders("u1")) is False


def _request(monkeypatch, active):
    def _auth(jwt, info):
        info.context["user_id"] = "u1"

    monkeypatch.setattr(user_mutations, "apply_optional_jwt", _auth)
    monkeypatch.setattr(user_mutations.users_repo, "get_by_id", AsyncMock(return_value=SimpleNamespace()))
    update = AsyncMock(return_value=None)
    monkeypatch.setattr(user_mutations.users_repo, "update", update)
    monkeypatch.setattr(user_mutations, "user_has_active_orders", AsyncMock(return_value=active))
    monkeypatch.setattr(user_mutations, "_user_to_type", lambda u: u)
    return update


def _call():
    return asyncio.run(
        user_mutations.UserMutation().request_account_deletion(info=SimpleNamespace(context={}))
    )


def test_request_account_deletion_bloqueada_con_pedidos_activos(monkeypatch):
    update = _request(monkeypatch, active=True)
    with pytest.raises(Exception, match="pedidos en curso"):
        _call()
    update.assert_not_awaited()


def test_request_account_deletion_sin_pedidos_programa(monkeypatch):
    update = _request(monkeypatch, active=False)
    update.return_value = SimpleNamespace()
    _call()
    assert "scheduledDeletionAt" in update.await_args.args[1]


def _run_worker(monkeypatch):
    cursor = MagicMock()
    cursor.to_list = AsyncMock(return_value=[{"_id": ObjectId(), "avatar": None}])
    db = {"users": MagicMock(find=MagicMock(return_value=cursor))}
    monkeypatch.setattr(worker, "get_database", lambda: db)
    return asyncio.run(worker.delete_expired_accounts())


def test_worker_desactiva_negocios_y_pospone_con_pedidos_activos(monkeypatch):
    b_update, br_update, delete = _repos(monkeypatch, branch=1)
    assert _run_worker(monkeypatch) == 0
    b_update.assert_awaited_once()
    assert b_update.await_args.args[1] == {"isActive": False}
    assert br_update.await_args.args[1] == {"isActive": False, "acceptingOrders": False}
    delete.assert_not_awaited()


def test_worker_borra_cuando_no_hay_pedidos_y_deja_negocios_desactivados(monkeypatch):
    b_update, br_update, delete = _repos(monkeypatch)
    assert _run_worker(monkeypatch) == 1
    b_update.assert_awaited_once()
    br_update.assert_awaited_once()
    delete.assert_awaited_once()
