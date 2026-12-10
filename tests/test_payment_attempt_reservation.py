"""Un solo intento de pago activo por pedido.

La reserva se hace insertando el intento en Mongo (índice único parcial sobre
orderId limitado a los estados activos) ANTES de invocar al proveedor externo.
Estos tests usan un repositorio falso con la misma semántica que el índice.
"""

import asyncio
import os
from datetime import datetime
from types import SimpleNamespace

os.environ.setdefault("MONGODB_URL", "mongodb://localhost:27017")
os.environ.setdefault("GEMINI_API_KEY", "test")
os.environ.setdefault("AWS_ACCESS_KEY_ID", "test")
os.environ.setdefault("AWS_DEFAULT_REGION", "us-east-1")
os.environ.setdefault("AWS_ENDPOINT_URL", "http://localhost")
os.environ.setdefault("AWS_SECRET_ACCESS_KEY", "test")
os.environ.setdefault("S3_BUCKET_NAME", "test")

import pytest
from bson import ObjectId
from pymongo.errors import DuplicateKeyError

import services.payments_service as payments_module
from domain.payments import PaymentAttempt, PaymentAttemptStatus
from repositories.payments_attempt_repository import (
    ACTIVE_ATTEMPT_STATUSES,
    REUSABLE_ATTEMPT_STATUSES,
    PaymentAttemptRepository,
)
from services.payments_service import PaymentService

ORDER_ID = str(ObjectId())
USER_ID = str(ObjectId())
BRANCH_ID = str(ObjectId())
STRIPE_METHOD_ID = str(ObjectId())
TRANSFER_METHOD_ID = str(ObjectId())

STRIPE_PROVIDER = SimpleNamespace(
    initiate=None,  # cada test pone el suyo
)


async def _run_async(coro):
    if asyncio.iscoroutine(coro):
        return await coro
    return coro


def run(coro):
    # los dobles sincrónicos (p. ej. un método monkeypatcheado con return_value)
    # devuelven un objeto plano, no una corrutina
    return asyncio.run(_run_async(coro))


def _status(attempt):
    return getattr(attempt.status, "value", attempt.status)


def make_attempt(order_id=ORDER_ID, method_id=TRANSFER_METHOD_ID, status="pending"):
    return PaymentAttempt(
        _id=str(ObjectId()),
        orderId=order_id,
        paymentMethodId=method_id,
        subtotal=100.0,
        deliveryFee=10.0,
        commissionAmount=0.0,
        totalAmount=110.0,
        currency="local",
        status=status,
    )


class FakeAttemptCollection:
    """Colección en memoria con el índice único parcial real (una operación a la vez)."""

    def __init__(self):
        self.docs = {}

    def _insert_doc(self, doc):
        for existing in self.docs.values():
            if (
                existing["orderId"] == doc["orderId"]
                and existing["status"] in ACTIVE_ATTEMPT_STATUSES
                and doc["status"] in ACTIVE_ATTEMPT_STATUSES
            ):
                raise DuplicateKeyError("idx_payment_attempt_order_active_unique")
        self.docs[doc["_id"]] = dict(doc)

    async def insert_one(self, doc):
        self._insert_doc(doc)

    async def find_one(self, query):
        for doc in self.docs.values():
            if doc["orderId"] != query["orderId"]:
                continue
            if "status" in query:
                if "$in" in query["status"] and doc["status"] not in query["status"]["$in"]:
                    continue
            return dict(doc)
        return None

    async def update_one(self, query, update):
        for doc in self.docs.values():
            if doc["_id"] != query["_id"]:
                continue
            if "status" in query:
                if doc["status"] not in query["status"]["$in"]:
                    return SimpleNamespace(matched_count=0, modified_count=0)
            doc.update(update["$set"])
            return SimpleNamespace(matched_count=1, modified_count=1)
        return SimpleNamespace(matched_count=0, modified_count=0)


class FakeAttemptRepo(PaymentAttemptRepository):
    def __init__(self):
        self.collection = FakeAttemptCollection()

    def _get_collection(self):
        return self.collection

    async def create(self, payment_attempt):
        doc = payment_attempt.model_dump(by_alias=True)
        doc["_id"] = ObjectId(str(doc["_id"]))
        doc["orderId"] = ObjectId(str(doc["orderId"]))
        doc["paymentMethodId"] = ObjectId(str(doc["paymentMethodId"]))
        await self.collection.insert_one(doc)
        return payment_attempt

    @property
    def attempts(self):
        return self.collection.docs


class FakeProvider:
    """Cuenta llamadas externas y responde como Stripe."""

    def __init__(self):
        self.calls = []
        self.gate = None

    async def initiate(self, payment_attempt, order, payment_method, user_id):
        self.calls.append(str(payment_attempt.id))
        if self.gate is not None:
            await self.gate.wait()
        payment_attempt.providerReference = f"pi_{payment_attempt.id}"
        payment_attempt.stripePaymentIntentId = payment_attempt.providerReference
        payment_attempt.stripeAtomicEligible = True
        payment_attempt.status = PaymentAttemptStatus.PROCESSING
        return payment_attempt


@pytest.fixture
def env(monkeypatch):
    repo = FakeAttemptRepo()
    provider = FakeProvider()

    async def fake_get_order(order_id):
        return {
            "_id": order_id,
            "customerId": USER_ID,
            "status": "pending_payment",
            "branchId": BRANCH_ID,
            "currency": "CUP",
            "subtotal": 100.0,
            "deliveryFee": 10.0,
            "orderNumber": "TST-1",
        }

    async def fake_get_payment_method(method_id):
        is_stripe = str(method_id) == STRIPE_METHOD_ID
        return {
            "_id": method_id,
            "method": "stripe" if is_stripe else "transfer",
            "currency": "CUP",
            "isActive": True,
        }

    async def fake_get_branch(branch_id):
        return {"_id": branch_id, "acceptedCurrency": "both", "isDemoStore": False}

    async def noop(*args, **kwargs):
        return None

    service = PaymentService()
    service.payment_attempts_repo = repo
    service._get_order = fake_get_order
    service._get_payment_method = fake_get_payment_method
    service._get_branch = fake_get_branch
    service._update_order_payment_attempt = noop

    monkeypatch.setitem(payments_module.DIGITAL_PAYMENT_PROVIDERS, "stripe", provider)
    monkeypatch.setattr(
        payments_module,
        "ENABLED_PAYMENT_METHOD_TYPES",
        {"cash", "transfer", "stripe"},
    )

    from services.orders_service import order_service

    monkeypatch.setattr(order_service, "extend_payment_deadline", noop, raising=False)

    return SimpleNamespace(service=service, repo=repo, provider=provider)


# (a) reserve inserta y devuelve el intento


def test_reserve_inserts_attempt(env):
    attempt = make_attempt()

    reserved = run(env.repo.reserve(attempt))

    assert str(reserved.id) == str(attempt.id)
    assert list(env.repo.attempts) == [ObjectId(str(attempt.id))]
    assert env.repo.attempts[ObjectId(str(attempt.id))]["status"] == "pending"


# (b) colisión: se reutiliza el intento existente y no se llamó al proveedor


def test_second_initiate_reuses_attempt_without_calling_provider(env):
    previous = make_attempt(method_id=STRIPE_METHOD_ID, status="pending")
    run(env.repo.create(previous))

    returned = run(
        env.service.initiate_payment(ORDER_ID, STRIPE_METHOD_ID, USER_ID)
    )

    assert str(returned.id) == str(previous.id)
    assert env.provider.calls == []
    assert list(env.repo.attempts) == [ObjectId(str(previous.id))]


def test_reserve_returns_existing_attempt_on_duplicate_key(env):
    existing = make_attempt(status="awaiting_proof")
    run(env.repo.create(existing))

    reserved = run(env.repo.reserve(make_attempt()))

    assert str(reserved.id) == str(existing.id)
    assert _status(reserved) == "awaiting_proof"
    assert len(env.repo.attempts) == 1


# (c) dos initiate_payment simultáneos → una sola llamada externa


def test_concurrent_initiate_payment_calls_provider_once(env):
    env.provider.gate = asyncio.Event()

    async def scenario():
        first = asyncio.create_task(
            env.service.initiate_payment(ORDER_ID, STRIPE_METHOD_ID, USER_ID)
        )
        second = asyncio.create_task(
            env.service.initiate_payment(ORDER_ID, STRIPE_METHOD_ID, USER_ID)
        )
        await asyncio.sleep(0)
        await asyncio.sleep(0)
        env.provider.gate.set()
        return await asyncio.gather(first, second)

    first, second = run(scenario())

    assert env.provider.calls == [str(first.id)]
    assert str(second.id) == str(first.id)
    assert len(env.repo.attempts) == 1
    stored = env.repo.attempts[ObjectId(str(first.id))]
    assert stored["status"] == "processing"
    assert stored["providerReference"] == f"pi_{first.id}"


# (d) cambio de método con CAS


def test_change_method_cancels_previous_only_if_reusable(env):
    previous = run(
        env.service.initiate_payment(ORDER_ID, TRANSFER_METHOD_ID, USER_ID)
    )
    assert _status(previous) == "awaiting_proof"

    new_attempt = run(
        env.service.initiate_payment(ORDER_ID, STRIPE_METHOD_ID, USER_ID)
    )

    assert str(new_attempt.id) != str(previous.id)
    previous_doc = env.repo.attempts[ObjectId(str(previous.id))]
    assert previous_doc["status"] == "cancelled"
    assert previous_doc["failedReason"] == "Reemplazado por otro metodo de pago"
    assert env.provider.calls == [str(new_attempt.id)]


def test_change_method_refuses_when_previous_is_not_reusable(env):
    # El intento existente ya tiene dinero de por medio (el cliente declaró pago).
    existing = make_attempt(method_id=TRANSFER_METHOD_ID, status="awaiting_business")
    run(env.repo.create(existing))

    with pytest.raises(ValueError):
        run(env.service.initiate_payment(ORDER_ID, STRIPE_METHOD_ID, USER_ID))

    assert env.repo.attempts[ObjectId(str(existing.id))]["status"] == "awaiting_business"
    assert env.provider.calls == []


def test_cancel_if_reusable_is_compare_and_set(env):
    existing = make_attempt(status="awaiting_business")
    run(env.repo.create(existing))

    cancelled = run(
        env.repo.cancel_if_reusable(str(existing.id), "Reemplazado")
    )

    assert cancelled is False
    assert env.repo.attempts[ObjectId(str(existing.id))]["status"] == "awaiting_business"
