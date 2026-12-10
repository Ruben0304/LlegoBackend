"""Las subscriptions revalidan el acceso mientras la conexion sigue abierta
(utils/subscription_guard.py + schema/orders/subscriptions.py).

Sin red ni Mongo: access_checker y repos sustituidos por fakes que pasan a
"denegado" a mitad de la conexion.
"""

import asyncio
import os
from types import SimpleNamespace
from unittest.mock import AsyncMock

os.environ.setdefault("MONGODB_URL", "mongodb://localhost:27017")
os.environ.setdefault("GEMINI_API_KEY", "test")
os.environ.setdefault("AWS_ACCESS_KEY_ID", "test")
os.environ.setdefault("AWS_DEFAULT_REGION", "us-east-1")
os.environ.setdefault("AWS_ENDPOINT_URL", "http://localhost")
os.environ.setdefault("AWS_SECRET_ACCESS_KEY", "test")
os.environ.setdefault("S3_BUCKET_NAME", "test")

import pytest

import schema.orders.subscriptions as subs
from utils import subscription_guard as guard_mod
from utils.subscription_guard import SubscriptionAccessRevoked, SubscriptionRevalidator

BRANCH_ID = "507f1f77bcf86cd799439012"
USER_ID = "507f1f77bcf86cd799439017"
ORDER_ID = "507f1f77bcf86cd799439011"


def run(coro):
    return asyncio.run(coro)


def test_helper_revalidates_without_events_and_closes_on_denial():
    allowed = {"ok": True}

    async def check():
        if not allowed["ok"]:
            raise Exception("No autorizado")

    async def scenario():
        guard = SubscriptionRevalidator(check, interval=0.05)
        queue = asyncio.Queue()
        await queue.put("evento")
        assert await guard.get(queue) == "evento"
        allowed["ok"] = False
        await asyncio.wait_for(guard.get(queue), timeout=1)  # nada en la cola

    with pytest.raises(SubscriptionAccessRevoked, match="No autorizado"):
        run(scenario())


def test_helper_revalidates_even_if_events_keep_arriving():
    calls = []

    async def check():
        calls.append(1)

    async def scenario():
        guard = SubscriptionRevalidator(check, interval=0.05)
        queue = asyncio.Queue()
        for _ in range(4):
            await queue.put("e")
            await guard.get(queue)
            await asyncio.sleep(0.06)

    run(scenario())
    assert len(calls) >= 2


def test_helper_does_not_check_before_interval():
    check = AsyncMock()

    async def scenario():
        guard = SubscriptionRevalidator(check, interval=60)
        queue = asyncio.Queue()
        await queue.put("e")
        await guard.get(queue)
        await guard.tick()

    run(scenario())
    check.assert_not_awaited()


def test_default_interval_is_at_most_60_seconds():
    assert guard_mod.REVALIDATION_INTERVAL_SECONDS <= 60


@pytest.fixture
def branch_env(monkeypatch):
    monkeypatch.setattr(subs, "_authenticate_subscription", lambda info, jwt: (USER_ID, "customer"))
    monkeypatch.setattr(subs, "SUBSCRIPTION_DENIED_DELAY_SECONDS", 0)
    monkeypatch.setattr(subs, "order_to_type", lambda o: o)
    monkeypatch.setattr(guard_mod, "REVALIDATION_INTERVAL_SECONDS", 0.05)
    monkeypatch.setattr(
        subs.users_repo,
        "get_by_id",
        AsyncMock(return_value=SimpleNamespace(role="customer", scheduledDeletionAt=None)),
    )
    state = {"allowed": True}

    async def access(user_id, branch_id, require_owner=False):
        return (True, None) if state["allowed"] else (False, "Tu acceso a este negocio ha sido revocado")

    monkeypatch.setattr(subs.access_checker, "check_branch_access", AsyncMock(side_effect=access))
    return state


def test_branch_subscription_closes_when_manager_is_removed(branch_env):
    async def scenario():
        stream = subs.OrderSubscription().branch_order_updated(
            info=SimpleNamespace(context={}), branchId=BRANCH_ID, jwt="t"
        )
        first = asyncio.ensure_future(stream.__anext__())
        await asyncio.sleep(0.02)
        await subs.publish_branch_order_update(BRANCH_ID, SimpleNamespace(id="x"))
        assert (await asyncio.wait_for(first, 1)).id == "x"
        branch_env["allowed"] = False  # le quitan la sucursal
        await asyncio.wait_for(stream.__anext__(), timeout=2)

    with pytest.raises(SubscriptionAccessRevoked, match="revocado"):
        run(scenario())


def test_presence_stream_closes_when_role_is_removed(monkeypatch):
    monkeypatch.setattr(subs, "_authenticate_subscription", lambda info, jwt: (USER_ID, "admin"))
    monkeypatch.setattr(guard_mod, "REVALIDATION_INTERVAL_SECONDS", 0.05)
    role = {"v": "admin"}
    monkeypatch.setattr(
        subs.users_repo,
        "get_by_id",
        AsyncMock(side_effect=lambda uid: SimpleNamespace(role=role["v"], scheduledDeletionAt=None)),
    )
    monkeypatch.setattr(subs, "_redis_fetch_courier_presence_snapshot_sync", lambda: [])
    monkeypatch.setattr(subs, "_enrich_courier_snapshot", AsyncMock(return_value=[]))

    async def scenario():
        stream = subs.OrderSubscription().couriers_presence_stream(
            info=SimpleNamespace(context={}), jwt="t", intervalSeconds=0.5
        )
        assert await stream.__anext__() == []
        role["v"] = "customer"  # le quitan el rol
        for _ in range(5):
            await asyncio.wait_for(stream.__anext__(), timeout=2)

    with pytest.raises(SubscriptionAccessRevoked):
        run(scenario())


def test_order_check_denies_deleted_user(monkeypatch):
    monkeypatch.setattr(subs.users_repo, "get_by_id", AsyncMock(return_value=None))
    with pytest.raises(Exception, match="No autorizado"):
        run(subs._order_revalidator(USER_ID, ORDER_ID)._check())
