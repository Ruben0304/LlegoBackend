# DESACTIVADO (Stripe): tests comentados porque el código que prueban está desactivado.
# Para reactivarlos: descomentar junto con el código marcado «DESACTIVADO-STRIPE».
#
# """Stripe webhook regression tests; integration uses only an explicit local test URI."""
# import asyncio
# import os
# from types import SimpleNamespace
# from unittest.mock import AsyncMock, MagicMock
#
# import pytest
# from fastapi import HTTPException
#
# from api.endpoints import stripe_payments
# from repositories import wallet_repository
#
#
# def run(coro):
#     return asyncio.run(coro)
#
#
# def test_webhook_invalid_payload_is_400_and_processing_error_is_500(monkeypatch):
#     request = SimpleNamespace(headers={"stripe-signature": "test"}, body=AsyncMock(return_value=b"{}"))
#     monkeypatch.setattr(stripe_payments.stripe.Webhook, "construct_event", MagicMock(side_effect=ValueError("bad JSON")))
#     with pytest.raises(HTTPException) as error:
#         run(stripe_payments.stripe_webhook(request))
#     assert error.value.status_code == 400
#     monkeypatch.setattr(stripe_payments.stripe.Webhook, "construct_event", MagicMock(return_value={
#         "id": "evt_test", "type": "payment_intent.succeeded", "data": {"object": {"id": "pi_test"}}
#     }))
#     with pytest.raises(HTTPException) as error:
#         run(stripe_payments.stripe_webhook(request))
#     assert error.value.status_code == 400
#     monkeypatch.setattr(stripe_payments.stripe.Webhook, "construct_event", MagicMock(return_value={
#         "id": "evt_test", "type": "payment_intent.succeeded", "data": {"object": {"id": "pi_test", "amount": 500}}
#     }))
#     with pytest.raises(HTTPException) as error:
#         run(stripe_payments.stripe_webhook(request))
#     assert error.value.status_code == 500
#
#
# def test_webhook_accepts_stripe_event_object(monkeypatch):
#     event = stripe_payments.stripe.Event.construct_from({"id": "evt_1", "type": "payment_intent.succeeded", "data": {"object": {"id": "pi_1", "amount": 500}}}, None)
#     monkeypatch.setattr(stripe_payments.stripe.Webhook, "construct_event", MagicMock(return_value=event))
#     handler = AsyncMock()
#     monkeypatch.setattr(stripe_payments, "handle_payment_success", handler)
#     request = SimpleNamespace(headers={"stripe-signature": "test"}, body=AsyncMock(return_value=b"{}"))
#     assert run(stripe_payments.stripe_webhook(request)) == {"received": True}
#     handler.assert_awaited_once_with({"id": "pi_1", "amount": 500}, "evt_1")
#
#
# def test_recharge_ledger_failure_propagates_without_completion_markers(monkeypatch):
#     class Session:
#         async def __aenter__(self): return self
#         async def __aexit__(self, *args): pass
#         async def with_transaction(self, callback): return await callback(self)
#     session = Session()
#     db = MagicMock()
#     db.client.start_session = AsyncMock(return_value=session)
#     db.stripe_events.find_one = AsyncMock(return_value=None)
#     db.stripe_settlements.find_one = AsyncMock(return_value=None)
#     db.wallet_transactions.find_one = AsyncMock(return_value=None)
#     db.users.update_one = AsyncMock(return_value=SimpleNamespace(matched_count=1))
#     db.wallet_transactions.insert_one = AsyncMock(side_effect=RuntimeError("ledger failed"))
#     db.stripe_settlements.insert_one = AsyncMock()
#     db.stripe_events.insert_one = AsyncMock()
#     monkeypatch.setattr(wallet_repository, "get_database", lambda: db)
#     with pytest.raises(RuntimeError, match="ledger failed"):
#         run(wallet_repository.WalletRepository().credit_stripe_payment("user", 5, "stripe_recharge", "pi_1", "evt_1"))
#     db.stripe_settlements.insert_one.assert_not_awaited()
#     db.stripe_events.insert_one.assert_not_awaited()
#
#
# def test_new_recharge_propagates_failure_and_legacy_is_not_credited(monkeypatch):
#     credit = AsyncMock(side_effect=RuntimeError("database failure"))
#     monkeypatch.setattr(stripe_payments.WalletRepository, "credit_stripe_payment", credit)
#     intent = {"id": "pi_1", "amount": 500, "metadata": {"user_id": "u1", "atomic_version": "1"}}
#     with pytest.raises(RuntimeError, match="database failure"):
#         run(stripe_payments.handle_payment_success(intent, "evt_1"))
#     credit.assert_awaited_once()
#     credit.reset_mock()
#     acknowledge = AsyncMock(side_effect=RuntimeError("conciliación"))
#     monkeypatch.setattr(stripe_payments, "_acknowledge_settled_intent", acknowledge)
#     intent["metadata"].pop("atomic_version")
#     with pytest.raises(RuntimeError, match="conciliación"):
#         run(stripe_payments.handle_payment_success(intent, "evt_2"))
#     credit.assert_not_awaited()
#
#
# def test_recharge_duplicate_event_does_not_write(monkeypatch):
#     class Session:
#         async def __aenter__(self): return self
#         async def __aexit__(self, *args): pass
#         async def with_transaction(self, callback): return await callback(self)
#     db = MagicMock()
#     db.client.start_session = AsyncMock(return_value=Session())
#     db.stripe_events.find_one = AsyncMock(return_value={"_id": "evt_1"})
#     db.users.update_one = AsyncMock()
#     monkeypatch.setattr(wallet_repository, "get_database", lambda: db)
#     assert run(wallet_repository.WalletRepository().credit_stripe_payment("user", 5, "stripe_recharge", "pi_1", "evt_1")) is False
#     db.users.update_one.assert_not_awaited()
#
#
# @pytest.mark.skipif(not os.getenv("STRIPE_TEST_MONGODB_URI"), reason="requires isolated replica set")
# def test_recharge_mongo_rollback_retry_and_concurrent_duplicates(monkeypatch):
#     from motor.motor_asyncio import AsyncIOMotorClient
#     from bson import ObjectId
#     uri = os.environ["STRIPE_TEST_MONGODB_URI"]
#     assert uri.startswith("mongodb://127.0.0.1:27029/") and "replicaSet=llego-remediation-rs" in uri
#
#     async def check():
#         client = AsyncIOMotorClient(uri, serverSelectionTimeoutMS=3000)
#         db = client["llego_remediation_test"]
#         user_id, suffix = ObjectId(), str(ObjectId())
#         intent, events = "pi_test_" + suffix, ["evt_test_" + suffix + str(i) for i in range(3)]
#         monkeypatch.setattr(wallet_repository, "get_database", lambda: db)
#         repo = wallet_repository.WalletRepository()
#         await db.users.insert_one({"_id": user_id, "wallet": {"usd": 0}})
#         try:
#             with monkeypatch.context() as scoped:
#                 # Fail after the balance update, so Mongo must roll it back.
#                 scoped.setattr(type(db.wallet_transactions), "insert_one", AsyncMock(side_effect=RuntimeError("injected")))
#                 with pytest.raises(RuntimeError, match="injected"):
#                     await repo.credit_stripe_payment(str(user_id), 5, "stripe_recharge", intent, events[0])
#             assert (await db.users.find_one({"_id": user_id}))["wallet"]["usd"] == 0
#             assert await db.stripe_events.find_one({"_id": events[0]}) is None
#             results = await asyncio.gather(*(repo.credit_stripe_payment(str(user_id), 5, "stripe_recharge", intent, event) for event in events))
#             assert sorted(results) == [False, False, True]
#             assert (await db.users.find_one({"_id": user_id}))["wallet"]["usd"] == 5
#             assert await db.wallet_transactions.count_documents({"externalReference": intent}) == 1
#         finally:
#             await db.users.delete_one({"_id": user_id})
#             await db.wallet_transactions.delete_many({"externalReference": intent})
#             await db.stripe_settlements.delete_one({"_id": intent})
#             await db.stripe_events.delete_many({"_id": {"$in": events}})
#             client.close()
#     run(check())
#
#
# @pytest.mark.parametrize("status", ["completed", "refunded", "disputed", "refund_requested", "refund_processing"])
# def test_order_duplicate_event_and_failure_cannot_degrade_completed(monkeypatch, status):
#     from services.payments.providers import stripe_provider
#     class Session:
#         async def __aenter__(self): return self
#         async def __aexit__(self, *args): pass
#         async def with_transaction(self, callback): return await callback(self)
#     db = MagicMock()
#     db.client.start_session = AsyncMock(return_value=Session())
#     db.stripe_events.find_one = AsyncMock(return_value=None)
#     db.stripe_events.insert_one = AsyncMock()
#     db.payment_attempts.find_one = AsyncMock(return_value={"_id": "test"})
#     db.payment_attempts.update_one = AsyncMock()
#     monkeypatch.setattr(stripe_provider, "get_database", lambda: db)
#     monkeypatch.setattr(stripe_provider.payment_attempts_repo, "_doc_to_payment_attempt", lambda doc: SimpleNamespace(status=status))
#     event = {"payment_intent_id": "pi_1", "event_type": "payment_intent.payment_failed", "event_id": "evt_1"}
#     run(stripe_provider.StripeProvider().handle_confirmed_event(event))
#     db.payment_attempts.update_one.assert_not_awaited()
#     db.stripe_events.insert_one.assert_awaited_once()
#     db.stripe_events.find_one.return_value = {"_id": "evt_1"}
#     db.stripe_events.insert_one.reset_mock()
#     run(stripe_provider.StripeProvider().handle_confirmed_event(event))
#     db.stripe_events.insert_one.assert_not_awaited()
#
#
# def test_missing_order_attempt_propagates_for_retry(monkeypatch):
#     from services.payments.providers import stripe_provider
#     class Session:
#         async def __aenter__(self): return self
#         async def __aexit__(self, *args): pass
#         async def with_transaction(self, callback): return await callback(self)
#     db = MagicMock()
#     db.client.start_session = AsyncMock(return_value=Session())
#     db.stripe_events.find_one = AsyncMock(return_value=None)
#     db.payment_attempts.find_one = AsyncMock(return_value=None)
#     db.stripe_events.insert_one = AsyncMock()
#     monkeypatch.setattr(stripe_provider, "get_database", lambda: db)
#     with pytest.raises(RuntimeError, match="no disponible"):
#         run(stripe_provider.StripeProvider().handle_confirmed_event({"payment_intent_id": "pi_1", "event_type": "payment_intent.succeeded", "event_id": "evt_1"}))
#     db.stripe_events.insert_one.assert_not_awaited()
#
#
# @pytest.mark.skipif(not os.getenv("STRIPE_TEST_MONGODB_URI"), reason="requires isolated replica set")
# @pytest.mark.parametrize("cancelled", [False, True])
# def test_order_mongo_failure_rollback_retry_and_duplicate_intent(monkeypatch, cancelled):
#     from bson import ObjectId
#     from motor.motor_asyncio import AsyncIOMotorClient
#     from domain.orders import OrderStatus
#     from services.payments.providers import stripe_provider
#     from services.orders_service import order_service
#     import repositories.orders_repository as orders_repository
#     from tests.test_order_payment_flow import make_order
#
#     uri = os.environ["STRIPE_TEST_MONGODB_URI"]
#     assert uri.startswith("mongodb://127.0.0.1:27029/") and "replicaSet=llego-remediation-rs" in uri
#
#     async def check():
#         client = AsyncIOMotorClient(uri, serverSelectionTimeoutMS=3000)
#         db = client["llego_remediation_test"]
#         if await db.platform.find_one({"_id": "platform"}):
#             client.close()
#             pytest.skip("platform fixture already exists in test database")
#         order = make_order(OrderStatus.CANCELLED if cancelled else OrderStatus.PENDING_PAYMENT)
#         order_id, branch_id, attempt_id = ObjectId(order.id), ObjectId(order.branchId), ObjectId()
#         suffix = str(ObjectId())
#         intent, events = "pi_order_" + suffix, ["evt_order_" + suffix + str(i) for i in range(4)]
#         order_doc = order.model_dump(by_alias=True)
#         order_doc["_id"] = order_id
#         attempt = {"_id": attempt_id, "orderId": order_id, "paymentMethodId": str(ObjectId()),
#                    "subtotal": 10, "deliveryFee": 2, "commissionAmount": 1, "totalAmount": 13,
#                    "currency": "usd", "status": "processing", "stripePaymentIntentId": intent,
#                    "providerReference": intent, "stripeAtomicEligible": True}
#         monkeypatch.setattr(stripe_provider, "get_database", lambda: db)
#         monkeypatch.setattr(orders_repository, "get_database", lambda: db)
#         monkeypatch.setattr(order_service, "_emit_tracking_event", AsyncMock())
#         monkeypatch.setattr(order_service, "_notify_couriers", AsyncMock())
#         monkeypatch.setattr(order_service, "_publish_branch_order_event", AsyncMock())
#         await db.orders.insert_one(order_doc)
#         await db.payment_attempts.insert_one(attempt)
#         await db.branches.insert_one({"_id": branch_id, "wallet": {"usd": 0}})
#         await db.platform.insert_one({"_id": "platform", "wallet": {"usd": 0}})
#         provider = stripe_provider.StripeProvider()
#         original = provider._process_payment_completion
#         async def fail_after_credit(*args, **kwargs):
#             await original(*args, **kwargs)
#             raise RuntimeError("injected")
#         def event(n): return {"payment_intent_id": intent, "event_type": "payment_intent.succeeded", "event_id": events[n]}
#         try:
#             with monkeypatch.context() as scoped:
#                 scoped.setattr(provider, "_process_payment_completion", fail_after_credit)
#                 with pytest.raises(RuntimeError, match="injected"):
#                     await provider.handle_confirmed_event(event(0))
#             assert (await db.branches.find_one({"_id": branch_id}))["wallet"]["usd"] == 0
#             assert (await db.payment_attempts.find_one({"_id": attempt_id}))["status"] == "processing"
#             assert (await db.orders.find_one({"_id": order_id}))["status"] == ("cancelled" if cancelled else "pending_payment")
#             assert await db.wallet_transactions.count_documents({"metadata.paymentAttemptId": str(attempt_id)}) == 0
#             await asyncio.gather(*(provider.handle_confirmed_event(event(n)) for n in range(3)))
#             await provider.handle_confirmed_event({"payment_intent_id": intent, "event_type": "payment_intent.payment_failed", "event_id": events[3]})
#             assert (await db.branches.find_one({"_id": branch_id}))["wallet"]["usd"] == 12
#             assert (await db.platform.find_one({"_id": "platform"}))["wallet"]["usd"] == 1
#             assert (await db.payment_attempts.find_one({"_id": attempt_id}))["status"] == "completed"
#             paid_order = await db.orders.find_one({"_id": order_id})
#             assert paid_order["status"] == ("cancelled" if cancelled else "accepted")
#             assert paid_order["paymentStatus"] == "completed"
#             if cancelled:
#                 assert paid_order["requiresAttention"] is True
#             assert await db.wallet_transactions.count_documents({"metadata.paymentAttemptId": str(attempt_id)}) == 2
#         finally:
#             await db.orders.delete_one({"_id": order_id})
#             await db.payment_attempts.delete_one({"_id": attempt_id})
#             await db.branches.delete_one({"_id": branch_id})
#             await db.platform.delete_one({"_id": "platform"})
#             await db.wallet_transactions.delete_many({"metadata.paymentAttemptId": str(attempt_id)})
#             await db.stripe_settlements.delete_one({"_id": intent})
#             await db.stripe_events.delete_many({"_id": {"$in": events}})
#             client.close()
#     run(check())
#
#
# def test_order_duplicate_payment_intent_only_records_new_event(monkeypatch):
#     from services.payments.providers import stripe_provider
#     from domain.payments import PaymentAttemptStatus
#     class Session:
#         async def __aenter__(self): return self
#         async def __aexit__(self, *args): pass
#         async def with_transaction(self, callback): return await callback(self)
#     db = MagicMock()
#     db.client.start_session = AsyncMock(return_value=Session())
#     db.stripe_events.find_one = AsyncMock(return_value=None)
#     db.stripe_events.insert_one = AsyncMock()
#     db.stripe_settlements.find_one = AsyncMock(return_value={"_id": "pi_1"})
#     db.payment_attempts.find_one = AsyncMock(return_value={"_id": "attempt"})
#     db.payment_attempts.update_one = AsyncMock()
#     monkeypatch.setattr(stripe_provider, "get_database", lambda: db)
#     monkeypatch.setattr(stripe_provider.payment_attempts_repo, "_doc_to_payment_attempt", lambda doc: SimpleNamespace(status=PaymentAttemptStatus.COMPLETED))
#     run(stripe_provider.StripeProvider().handle_confirmed_event({"payment_intent_id": "pi_1", "event_type": "payment_intent.succeeded", "event_id": "evt_2"}))
#     db.stripe_events.insert_one.assert_awaited_once()
#     db.payment_attempts.update_one.assert_not_awaited()
#
#
# def test_order_legacy_completed_requires_manual_reconciliation(monkeypatch):
#     from services.payments.providers import stripe_provider
#     from domain.payments import PaymentAttemptStatus
#     class Session:
#         async def __aenter__(self): return self
#         async def __aexit__(self, *args): pass
#         async def with_transaction(self, callback): return await callback(self)
#     db = MagicMock()
#     db.client.start_session = AsyncMock(return_value=Session())
#     db.stripe_events.find_one = AsyncMock(return_value=None)
#     db.stripe_settlements.find_one = AsyncMock(return_value=None)
#     db.stripe_events.insert_one = AsyncMock()
#     db.payment_attempts.find_one = AsyncMock(return_value={"_id": "attempt"})
#     monkeypatch.setattr(stripe_provider, "get_database", lambda: db)
#     monkeypatch.setattr(stripe_provider.payment_attempts_repo, "_doc_to_payment_attempt", lambda doc: SimpleNamespace(status=PaymentAttemptStatus.COMPLETED))
#     with pytest.raises(RuntimeError, match="conciliación"):
#         run(stripe_provider.StripeProvider().handle_confirmed_event({"payment_intent_id": "pi_1", "event_type": "payment_intent.succeeded", "event_id": "evt_1"}))
#     db.stripe_events.insert_one.assert_not_awaited()
#
#
# def test_order_credit_failure_propagates_before_completion_markers(monkeypatch):
#     from services.payments.providers import stripe_provider
#     from services.orders_service import order_service
#     class Session:
#         async def __aenter__(self): return self
#         async def __aexit__(self, *args): pass
#         async def with_transaction(self, callback): return await callback(self)
#     db = MagicMock()
#     db.client.start_session = AsyncMock(return_value=Session())
#     db.stripe_events.find_one = AsyncMock(return_value=None)
#     db.stripe_events.insert_one = AsyncMock()
#     db.stripe_settlements.find_one = AsyncMock(return_value=None)
#     db.stripe_settlements.insert_one = AsyncMock()
#     db.wallet_transactions.find_one = AsyncMock(return_value=None)
#     db.payment_attempts.find_one = AsyncMock(return_value={"_id": "attempt"})
#     db.payment_attempts.update_one = AsyncMock()
#     db.orders.find_one = AsyncMock(return_value={"_id": "order"})
#     monkeypatch.setattr(stripe_provider, "get_database", lambda: db)
#     monkeypatch.setattr(stripe_provider.payment_attempts_repo, "_doc_to_payment_attempt", lambda doc: SimpleNamespace(status="processing", stripeAtomicEligible=True, id="attempt", orderId="order"))
#     monkeypatch.setattr(order_service.orders_repo, "get_by_id", AsyncMock(return_value=object()))
#     provider = stripe_provider.StripeProvider()
#     monkeypatch.setattr(provider, "_process_payment_completion", AsyncMock(side_effect=RuntimeError("injected failure")))
#     with pytest.raises(RuntimeError, match="injected failure"):
#         run(provider.handle_confirmed_event({"payment_intent_id": "pi_1", "event_type": "payment_intent.succeeded", "event_id": "evt_1"}))
#     db.payment_attempts.update_one.assert_not_awaited()
#     db.stripe_settlements.insert_one.assert_not_awaited()
#     db.stripe_events.insert_one.assert_not_awaited()

