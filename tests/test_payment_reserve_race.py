"""Carrera real contra MongoDB: dos initiate_payment simultáneos sobre el mismo pedido.

Usa el índice único parcial verdadero (no un doble en memoria). Una barrera obliga a
que ambas peticiones pasen la comprobación «¿hay intento activo?» antes de insertar,
de modo que el perdedor choca con el índice y no con la comprobación previa.
"""

import asyncio
import os

os.environ.setdefault("MONGODB_URL", "mongodb://localhost:27017")
os.environ.setdefault("GEMINI_API_KEY", "test")
os.environ.setdefault("AWS_ACCESS_KEY_ID", "test")
os.environ.setdefault("AWS_DEFAULT_REGION", "us-east-1")
os.environ.setdefault("AWS_ENDPOINT_URL", "http://localhost")
os.environ.setdefault("AWS_SECRET_ACCESS_KEY", "test")
os.environ.setdefault("S3_BUCKET_NAME", "test")

import pytest
from bson import ObjectId
from motor.motor_asyncio import AsyncIOMotorClient

import repositories.payments_attempt_repository as repo_module
import services.payments_service as payments_module
from repositories.payments_attempt_repository import (
    ACTIVE_ATTEMPT_STATUSES,
    ACTIVE_ATTEMPT_UNIQUE_INDEX,
    PaymentAttemptRepository,
)
from services.payments_service import PaymentService

USER_ID = str(ObjectId())
BRANCH_ID = str(ObjectId())
TRANSFER_METHOD_ID = str(ObjectId())
CASH_METHOD_ID = str(ObjectId())


async def _scenario(monkeypatch, method_id, method_type):
    order_id = str(ObjectId())
    client = AsyncIOMotorClient(os.environ["MONGODB_URL"], serverSelectionTimeoutMS=2000)
    db = client[f"test_reserve_race_{ObjectId()}"]
    try:
        await db.payment_attempts.create_index(
            "orderId",
            unique=True,
            name=ACTIVE_ATTEMPT_UNIQUE_INDEX,
            partialFilterExpression={"status": {"$in": sorted(ACTIVE_ATTEMPT_STATUSES)}},
        )
        monkeypatch.setattr(repo_module, "get_database", lambda: db)

        repo = PaymentAttemptRepository()
        barrier = asyncio.Barrier(2)
        calls = 0
        real_get_active = repo.get_active_by_order_id

        async def get_active_then_wait(oid):
            nonlocal calls
            calls += 1
            first_check = calls <= 2  # las siguientes llamadas son las de reserve()
            found = await real_get_active(oid)
            if first_check:
                await barrier.wait()  # ambas ven "ninguno" antes de que alguna inserte
            return found

        repo.get_active_by_order_id = get_active_then_wait

        async def noop(*a, **k):
            return None

        async def get_order(oid):
            return {
                "_id": oid, "customerId": USER_ID, "status": "pending_payment",
                "branchId": BRANCH_ID, "currency": "CUP", "subtotal": 100.0,
                "deliveryFee": 10.0, "orderNumber": "TST-1",
            }

        async def get_method(mid):
            return {"_id": mid, "method": method_type, "currency": "CUP", "isActive": True}

        async def get_branch(bid):
            return {"_id": bid, "acceptedCurrency": "both", "isDemoStore": False}

        service = PaymentService()
        service.payment_attempts_repo = repo
        service._get_order = get_order
        service._get_payment_method = get_method
        service._get_branch = get_branch
        service._update_order_payment_attempt = noop
        monkeypatch.setattr(payments_module.settings, "cash_kyc_feature_enabled", False)

        from services.orders_service import order_service

        monkeypatch.setattr(order_service, "extend_payment_deadline", noop, raising=False)

        results = await asyncio.gather(
            service.initiate_payment(order_id, method_id, USER_ID),
            service.initiate_payment(order_id, method_id, USER_ID),
            return_exceptions=True,
        )
        stored = await db.payment_attempts.find({"orderId": ObjectId(order_id)}).to_list(10)
        return results, stored
    finally:
        await client.drop_database(db.name)
        client.close()


@pytest.mark.parametrize(
    "method_id,method_type,both_succeed",
    # transfer queda reutilizable (awaiting_proof): el perdedor recibe el mismo intento.
    # cash pasa a awaiting_delivery (no reutilizable): igual que en el camino secuencial,
    # el perdedor recibe un error de negocio claro.
    [(TRANSFER_METHOD_ID, "transfer", True), (CASH_METHOD_ID, "cash", False)],
)
def test_simultaneous_initiate_payment_leaves_one_active_attempt(
    monkeypatch, method_id, method_type, both_succeed
):
    results, stored = asyncio.run(_scenario(monkeypatch, method_id, method_type))

    errors = [r for r in results if isinstance(r, BaseException)]
    assert all(type(e) is ValueError for e in errors), errors  # nunca DuplicateKeyError crudo
    assert len(stored) == 1
    winners = [r for r in results if not isinstance(r, BaseException)]
    assert winners and {str(r.id) for r in winners} == {str(stored[0]["_id"])}
    assert (not errors) == both_succeed
