# DESACTIVADO (Stripe): código comentado a propósito, no se importa ni se monta en ningún sitio.
# Para reactivarlo: descomentar este archivo y los puntos marcados «DESACTIVADO-STRIPE» (grep).
#
# """Stripe as a Grupo A digital payment provider.
#
# Lógica movida tal cual desde services/payments_service.py
# (_create_stripe_payment_intent, handle_stripe_webhook,
# _process_stripe_payment_completion, _process_stripe_refund) — mismo
# comportamiento, solo reubicada detrás del contrato DigitalPaymentProvider.
# """
#
# import asyncio
# import functools
# import logging
# from datetime import datetime
# from typing import Any, Dict
#
# import stripe
# from bson import ObjectId
# from pymongo.errors import DuplicateKeyError
#
# from clients.mongodb_client import get_database
# from core.config import settings
# from domain.payments import PaymentAttempt, PaymentAttemptStatus
# from repositories.payments_attempt_repository import payment_attempts_repo
# from services.payments import support as payments_support
# from services.payments.providers.base import DigitalPaymentProvider
#
# logger = logging.getLogger(__name__)
#
# stripe.api_key = settings.stripe_secret_key
#
#
# class StripeProvider(DigitalPaymentProvider):
#     method_code = "stripe"
#
#     async def initiate(
#         self,
#         payment_attempt: PaymentAttempt,
#         order: dict,
#         payment_method: dict,
#         user_id: str,
#     ) -> PaymentAttempt:
#         try:
#             amount_cents = int(payment_attempt.totalAmount * 100)
#
#             intent = await asyncio.to_thread(
#                 functools.partial(
#                     stripe.PaymentIntent.create,
#                     amount=amount_cents,
#                     currency=payment_attempt.currency,
#                     description=f"Pedido #{order.get('orderNumber', '')} - Llego",
#                     metadata={
#                         "user_id": user_id,
#                         "order_id": str(order.get("_id")),
#                         "payment_attempt_id": payment_attempt.id,
#                         "type": "order_payment",
#                     },
#                     automatic_payment_methods={"enabled": True},
#                     # Un reintento del mismo intento (p. ej. tras un timeout de
#                     # red) devuelve el mismo PaymentIntent en vez de crear otro.
#                     idempotency_key=f"attempt_{payment_attempt.id}",
#                 )
#             )
#
#             payment_attempt.providerReference = intent.id
#             payment_attempt.providerPayload = {"clientSecret": intent.client_secret}
#             # Compat: poblar también los campos legacy (ver domain/payments.py).
#             payment_attempt.stripePaymentIntentId = intent.id
#             payment_attempt.stripeClientSecret = intent.client_secret
#             payment_attempt.stripeAtomicEligible = True
#             payment_attempt.status = PaymentAttemptStatus.PROCESSING
#
#             logger.info(
#                 f"Created Stripe Payment Intent: {intent.id} for order {order.get('_id')}"
#             )
#
#         except stripe.error.StripeError as e:
#             logger.error(f"Stripe error: {e}")
#             payment_attempt.status = PaymentAttemptStatus.FAILED
#             payment_attempt.failedReason = f"Error de Stripe: {str(e)}"
#
#         return payment_attempt
#
#     async def handle_confirmed_event(self, event: Dict[str, Any]) -> PaymentAttempt:
#         """Procesa el evento y la liquidación en una sola transacción Mongo."""
#         payment_intent_id = event["payment_intent_id"]
#         event_type = event["event_type"]
#         event_id = event["event_id"]
#         db = get_database()
#         from services.orders_service import order_service
#         from domain.orders import OrderActor, OrderStatus
#
#         async def process(session):
#             if await db.stripe_events.find_one({"_id": event_id}, session=session):
#                 return None
#             doc = await db.payment_attempts.find_one(
#                 {"stripePaymentIntentId": payment_intent_id}, session=session
#             )
#             if not doc:
#                 raise RuntimeError("Intento Stripe todavía no disponible")
#             attempt = payment_attempts_repo._doc_to_payment_attempt(doc)
#             protected = {"completed", "refunded", "disputed", "refund_requested", "refund_processing"}
#             status = getattr(attempt.status, "value", attempt.status)
#             if event_type == "payment_intent.succeeded":
#                 if await db.stripe_settlements.find_one({"_id": payment_intent_id}, session=session):
#                     await db.stripe_events.insert_one({"_id": event_id, "paymentIntentId": payment_intent_id}, session=session)
#                     return None
#                 if not getattr(attempt, "stripeAtomicEligible", False):
#                     raise RuntimeError("Pago Stripe histórico ambiguo: requiere conciliación")
#                 if status in protected or await db.wallet_transactions.find_one(
#                     {"$or": [{"metadata.stripePaymentIntentId": payment_intent_id},
#                              {"metadata.paymentAttemptId": str(attempt.id)}]}, session=session
#                 ):
#                     raise RuntimeError("Pago Stripe histórico ambiguo: requiere conciliación")
#                 order = await db.orders.find_one({"_id": payments_support.to_object_id(attempt.orderId)}, session=session)
#                 if not order:
#                     raise RuntimeError("Pedido del pago Stripe no disponible")
#                 previous = await order_service.orders_repo.get_by_id(str(attempt.orderId), session=session)
#                 await self._process_payment_completion(attempt, order, session=session)
#                 paid = await order_service.mark_order_paid(str(attempt.orderId), str(attempt.id), session=session, notify=False)
#                 if not paid:
#                     raise RuntimeError("No se pudo registrar el pago en el pedido")
#                 updated = await db.payment_attempts.update_one({"_id": payments_support.to_object_id(attempt.id)},
#                     {"$set": {"status": "completed", "completedAt": datetime.utcnow(), "updatedAt": datetime.utcnow()}}, session=session)
#                 if updated.matched_count != 1:
#                     raise RuntimeError("Intento Stripe no disponible para completar")
#                 await db.stripe_settlements.insert_one({"_id": payment_intent_id, "eventId": event_id}, session=session)
#             else:
#                 previous = paid = None
#                 if status not in protected:
#                     await db.payment_attempts.update_one({"_id": payments_support.to_object_id(attempt.id)},
#                         {"$set": {"status": "failed", "failedReason": "Pago rechazado por Stripe", "failedAt": datetime.utcnow(), "updatedAt": datetime.utcnow()}}, session=session)
#             await db.stripe_events.insert_one({"_id": event_id, "paymentIntentId": payment_intent_id}, session=session)
#             return previous, paid
#
#         try:
#             async with await db.client.start_session() as session:
#                 result = await session.with_transaction(process)
#         except DuplicateKeyError:
#             if await db.stripe_events.find_one({"_id": event_id}) or (
#                 event_type == "payment_intent.succeeded" and await db.stripe_settlements.find_one({"_id": payment_intent_id})
#             ):
#                 return None
#             raise
#         if result and result[1]:
#             previous, paid = result
#             if previous.status in {OrderStatus.PENDING_PAYMENT, OrderStatus.PAYMENT_IN_PROGRESS}:
#                 await order_service._emit_tracking_event(paid)
#                 await order_service._notify_couriers(previous, paid, OrderActor.SYSTEM)
#             else:
#                 await order_service._publish_branch_order_event(paid)
#         return None
#
#     async def _process_payment_completion(self, attempt: PaymentAttempt, order: dict, *, session):
#         """Credita el wallet interno de Llego tras un pago Stripe exitoso."""
#         db = get_database()
#         now = datetime.utcnow()
#
#         amount_to_business = attempt.subtotal + attempt.deliveryFee
#         commission = attempt.commissionAmount
#         currency = attempt.currency
#
#         branch_id = order.get("branchId")
#         branch_result = await db.branches.update_one(
#             {"_id": payments_support.to_object_id(branch_id)},
#             {"$inc": {f"wallet.{currency}": amount_to_business}}, session=session,
#         )
#         if branch_result.matched_count != 1:
#             raise RuntimeError("Sucursal del pago Stripe no encontrada")
#
#         if commission > 0:
#             platform_result = await db.platform.update_one(
#                 {"_id": "platform"},
#                 {
#                     "$inc": {
#                         f"wallet.{currency}": commission,
#                         "totalCommissionsCollected": commission
#                         if currency == "usd"
#                         else 0,
#                     }
#                 }, session=session,
#             )
#             if platform_result.matched_count != 1:
#                 raise RuntimeError("Wallet de plataforma no encontrada")
#
#         business_tx = {
#             "_id": ObjectId(),
#             "fromOwnerId": "stripe",
#             "fromOwnerType": "external",
#             "toOwnerId": payments_support.to_object_id(order.get("branchId")),
#             "toOwnerType": "branch",
#             "amount": amount_to_business,
#             "currency": currency,
#             "type": "stripe_payment",
#             "status": "completed",
#             "description": f"Pago Stripe pedido #{order.get('orderNumber', '')}",
#             "metadata": {
#                 "orderId": str(order.get("_id")),
#                 "paymentAttemptId": attempt.id,
#                 "stripePaymentIntentId": attempt.providerReference,
#             },
#             "createdAt": now,
#             "completedAt": now,
#         }
#         await db.wallet_transactions.insert_one(business_tx, session=session)
#
#         if commission > 0:
#             commission_tx = {
#                 "_id": ObjectId(),
#                 "fromOwnerId": "stripe",
#                 "fromOwnerType": "external",
#                 "toOwnerId": "platform",
#                 "toOwnerType": "platform",
#                 "amount": commission,
#                 "currency": currency,
#                 "type": "commission",
#                 "status": "completed",
#                 "description": f"Comisión Stripe pedido #{order.get('orderNumber', '')}",
#                 "metadata": {
#                     "orderId": str(order.get("_id")),
#                     "paymentAttemptId": attempt.id,
#                 },
#                 "createdAt": now,
#                 "completedAt": now,
#             }
#             await db.wallet_transactions.insert_one(commission_tx, session=session)
#
#         platform_result = await db.platform.update_one(
#             {"_id": "platform"}, {"$inc": {"totalOrdersProcessed": 1}}, session=session
#         )
#         if platform_result.matched_count != 1:
#             raise RuntimeError("Wallet de plataforma no encontrada")
#
#     async def refund(self, payment_attempt: PaymentAttempt) -> PaymentAttempt:
#         reference = payment_attempt.providerReference or payment_attempt.stripePaymentIntentId
#         if not reference:
#             raise ValueError("No hay Payment Intent de Stripe asociado")
#
#         try:
#             refund = await asyncio.to_thread(
#                 functools.partial(
#                     stripe.Refund.create,
#                     payment_intent=reference,
#                 )
#             )
#
#             logger.info(f"Stripe refund created: {refund.id}")
#
#             return await payment_attempts_repo.complete_refund(
#                 payment_attempt.id, payment_attempt.totalAmount, refund.id
#             )
#
#         except stripe.error.StripeError as e:
#             logger.error(f"Stripe refund error: {e}")
#             raise ValueError(f"Error de Stripe: {str(e)}")
