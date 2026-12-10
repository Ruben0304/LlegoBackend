"""Payment attempt repository for database operations."""

from datetime import datetime
from typing import List, Optional, Dict, Any, Tuple

from bson import ObjectId
from pymongo.errors import DuplicateKeyError

from clients.mongodb_client import get_database
from domain.payments import PaymentAttempt, PaymentAttemptStatus

# Estados en los que el intento sigue "vivo" (ocupa el pedido). Los finales
# (completed, failed, expired, cancelled, refunded) liberan el pedido.
ACTIVE_ATTEMPT_STATUSES = {
    PaymentAttemptStatus.PENDING.value,
    PaymentAttemptStatus.PROCESSING.value,
    PaymentAttemptStatus.AWAITING_PROOF.value,
    PaymentAttemptStatus.AWAITING_BUSINESS.value,
    PaymentAttemptStatus.AWAITING_DELIVERY.value,
    PaymentAttemptStatus.AWAITING_KYC.value,
    PaymentAttemptStatus.DISPUTED.value,
    PaymentAttemptStatus.REFUND_REQUESTED.value,
    PaymentAttemptStatus.REFUND_PROCESSING.value,
}

# Estados que solo se pueden cancelar sin riesgo: el cliente todavía NO ha
# declarado haber pagado. Los demás activos tienen dinero de por medio y los
# resuelve una persona (no se cancelan automáticamente).
REUSABLE_ATTEMPT_STATUSES = {
    PaymentAttemptStatus.PENDING.value,
    PaymentAttemptStatus.AWAITING_PROOF.value,
    PaymentAttemptStatus.AWAITING_KYC.value,
}

# Nombre del índice único parcial que reserva el pedido para un solo intento.
ACTIVE_ATTEMPT_UNIQUE_INDEX = "idx_payment_attempt_order_active_unique"


class PaymentAttemptRepository:
    """Repository for payment attempt operations."""

    collection_name = "payment_attempts"

    def _get_collection(self):
        return get_database()[self.collection_name]

    @staticmethod
    def _to_object_id(value: str):
        try:
            return ObjectId(value)
        except Exception:
            return value

    @staticmethod
    def _doc_to_payment_attempt(doc: dict) -> PaymentAttempt:
        """Convert MongoDB document to PaymentAttempt model."""
        doc["_id"] = str(doc["_id"])
        return PaymentAttempt(**doc)

    async def create(self, payment_attempt: PaymentAttempt) -> PaymentAttempt:
        """Create a new payment attempt."""
        collection = self._get_collection()
        doc = payment_attempt.model_dump(by_alias=True)
        doc["_id"] = self._to_object_id(doc["_id"])
        doc["orderId"] = self._to_object_id(doc["orderId"])
        doc["paymentMethodId"] = self._to_object_id(doc["paymentMethodId"])
        if doc.get("deliveryPersonId") is not None:
            doc["deliveryPersonId"] = self._to_object_id(doc["deliveryPersonId"])
        if doc.get("latestKycVerificationId") is not None:
            doc["latestKycVerificationId"] = self._to_object_id(
                doc["latestKycVerificationId"]
            )
        await collection.insert_one(doc)
        return payment_attempt

    async def reserve(self, payment_attempt: PaymentAttempt) -> PaymentAttempt:
        """Reserva el pedido para este intento insertándolo en Mongo.

        Es lo que garantiza un único intento activo por pedido (índice único
        parcial sobre orderId limitado a ACTIVE_ATTEMPT_STATUSES). Si otro
        intento ya ocupaba el pedido, devuelve ese en vez del nuevo y NUNCA se
        llega a llamar al proveedor externo con el intento perdedor.
        """
        try:
            return await self.create(payment_attempt)
        except DuplicateKeyError:
            pass

        existing = await self.get_active_by_order_id(str(payment_attempt.orderId))
        if existing:
            return existing
        # El choque no fue con un intento activo (otra conexión lo acaba de
        # cerrar): se reintenta una vez; si vuelve a chocar, falla claro.
        try:
            return await self.create(payment_attempt)
        except DuplicateKeyError:
            raise ValueError("Ya existe un pago en curso para este pedido")

    async def cancel_if_reusable(self, attempt_id: str, reason: str) -> bool:
        """Compare-and-set: cancela el intento SOLO si sigue en un estado
        reutilizable. Devuelve True si este llamador fue quien lo canceló."""
        collection = self._get_collection()
        now = datetime.utcnow()
        result = await collection.update_one(
            {
                "_id": self._to_object_id(attempt_id),
                "status": {"$in": sorted(REUSABLE_ATTEMPT_STATUSES)},
            },
            {
                "$set": {
                    "status": PaymentAttemptStatus.CANCELLED.value,
                    "failedReason": reason,
                    "updatedAt": now,
                }
            },
        )
        return result.modified_count == 1

    async def save_provider_result(self, payment_attempt: PaymentAttempt) -> PaymentAttempt:
        """Persiste en el intento ya reservado el resultado del proveedor
        (referencia, payload, campos legacy y estado). Nunca inserta."""
        collection = self._get_collection()
        doc = payment_attempt.model_dump(by_alias=True)
        update_data = {
            "status": doc["status"],
            "providerReference": doc.get("providerReference"),
            "providerPayload": doc.get("providerPayload"),
            "stripePaymentIntentId": doc.get("stripePaymentIntentId"),
            "stripeClientSecret": doc.get("stripeClientSecret"),
            "stripeAtomicEligible": doc.get("stripeAtomicEligible", False),
            "failedReason": doc.get("failedReason"),
            "updatedAt": datetime.utcnow(),
        }
        result = await collection.update_one(
            {"_id": self._to_object_id(payment_attempt.id)},
            {"$set": update_data},
        )
        if result.matched_count != 1:
            raise ValueError("Intento de pago reservado no encontrado")
        return payment_attempt

    async def get_by_id(self, attempt_id: str) -> Optional[PaymentAttempt]:
        """Get payment attempt by ID."""
        collection = self._get_collection()
        try:
            doc = await collection.find_one({"_id": ObjectId(attempt_id)})
        except Exception:
            doc = await collection.find_one({"_id": attempt_id})
        return self._doc_to_payment_attempt(doc) if doc else None

    async def get_by_order_id(self, order_id: str) -> List[PaymentAttempt]:
        """Get all payment attempts for an order."""
        collection = self._get_collection()
        cursor = collection.find({"orderId": self._to_object_id(order_id)}).sort(
            "createdAt", -1
        )
        return [self._doc_to_payment_attempt(doc) async for doc in cursor]

    async def get_active_by_order_id(self, order_id: str) -> Optional[PaymentAttempt]:
        """Get the active payment attempt for an order."""
        collection = self._get_collection()
        doc = await collection.find_one(
            {
                "orderId": self._to_object_id(order_id),
                "status": {"$in": sorted(ACTIVE_ATTEMPT_STATUSES)},
            }
        )
        return self._doc_to_payment_attempt(doc) if doc else None

    async def cancel_open_attempts_for_order(self, order_id: str) -> int:
        """Cancela los intentos del pedido reutilizables (pending/awaiting_proof/
        awaiting_kyc/awaiting_delivery).

        Los intentos con dinero de por medio (awaiting_business, processing,
        disputed, completed...) no se tocan: los resuelve una persona.
        """
        collection = self._get_collection()
        now = datetime.utcnow()
        result = await collection.update_many(
            {
                "orderId": self._to_object_id(order_id),
                "status": {
                    "$in": [
                        PaymentAttemptStatus.PENDING.value,
                        PaymentAttemptStatus.AWAITING_PROOF.value,
                        PaymentAttemptStatus.AWAITING_KYC.value,
                        PaymentAttemptStatus.AWAITING_DELIVERY.value,
                    ]
                },
            },
            {
                "$set": {
                    "status": PaymentAttemptStatus.CANCELLED.value,
                    "failedReason": "Pedido cancelado",
                    "updatedAt": now,
                }
            },
        )
        return result.modified_count

    async def get_by_stripe_payment_intent(
        self, payment_intent_id: str
    ) -> Optional[PaymentAttempt]:
        """Get payment attempt by Stripe Payment Intent ID."""
        collection = self._get_collection()
        doc = await collection.find_one({"stripePaymentIntentId": payment_intent_id})
        return self._doc_to_payment_attempt(doc) if doc else None

    async def update_status(
        self, attempt_id: str, status: PaymentAttemptStatus, **extra_fields
    ) -> Optional[PaymentAttempt]:
        """Update payment attempt status and optional extra fields."""
        collection = self._get_collection()
        update_data = {
            "status": status.value,
            "updatedAt": datetime.utcnow(),
            **extra_fields,
        }

        # Handle completion timestamps
        if status == PaymentAttemptStatus.COMPLETED:
            update_data["completedAt"] = datetime.utcnow()
        elif status == PaymentAttemptStatus.FAILED:
            update_data["failedAt"] = datetime.utcnow()

        try:
            result = await collection.find_one_and_update(
                {"_id": ObjectId(attempt_id)},
                {"$set": update_data},
                return_document=True,
            )
        except Exception:
            result = await collection.find_one_and_update(
                {"_id": attempt_id},
                {"$set": update_data},
                return_document=True,
            )

        return self._doc_to_payment_attempt(result) if result else None

    async def set_proof(
        self, attempt_id: str, proof_url: Optional[str] = None
    ) -> Optional[PaymentAttempt]:
        """Set proof URL and mark customer confirmed."""
        return await self.update_status(
            attempt_id,
            PaymentAttemptStatus.AWAITING_BUSINESS,
            proofUrl=proof_url,
            customerConfirmedAt=datetime.utcnow(),
        )

    async def confirm_business_received(
        self, attempt_id: str
    ) -> Optional[PaymentAttempt]:
        """Mark that business confirmed payment received."""
        return await self.update_status(
            attempt_id,
            PaymentAttemptStatus.COMPLETED,
            businessConfirmedAt=datetime.utcnow(),
        )

    async def confirm_delivery_cash(
        self, attempt_id: str, delivery_person_id: str
    ) -> Optional[PaymentAttempt]:
        """Mark that delivery person confirmed cash received."""
        return await self.update_status(
            attempt_id,
            PaymentAttemptStatus.COMPLETED,
            deliveryPersonConfirmedAt=datetime.utcnow(),
            deliveryPersonId=delivery_person_id,
        )

    async def dispute(self, attempt_id: str, reason: str) -> Optional[PaymentAttempt]:
        """Mark payment as disputed."""
        return await self.update_status(
            attempt_id,
            PaymentAttemptStatus.DISPUTED,
            disputeReason=reason,
        )

    async def request_refund(
        self, attempt_id: str, reason: str
    ) -> Optional[PaymentAttempt]:
        """Mark payment as refund requested."""
        return await self.update_status(
            attempt_id,
            PaymentAttemptStatus.REFUND_REQUESTED,
            refundRequestedAt=datetime.utcnow(),
            refundReason=reason,
        )

    async def complete_refund(
        self, attempt_id: str, refund_amount: float, transaction_id: str
    ) -> Optional[PaymentAttempt]:
        """Mark refund as completed."""
        return await self.update_status(
            attempt_id,
            PaymentAttemptStatus.REFUNDED,
            refundedAt=datetime.utcnow(),
            refundAmount=refund_amount,
            refundTransactionId=transaction_id,
        )

    async def set_wallet_transaction(
        self,
        attempt_id: str,
        wallet_transaction_id: str,
        business_wallet_transaction_id: str,
        commission_transaction_id: str,
    ) -> Optional[PaymentAttempt]:
        """Set wallet transaction IDs after successful wallet payment."""
        collection = self._get_collection()
        try:
            result = await collection.find_one_and_update(
                {"_id": ObjectId(attempt_id)},
                {
                    "$set": {
                        "walletTransactionId": wallet_transaction_id,
                        "businessWalletTransactionId": business_wallet_transaction_id,
                        "commissionTransactionId": commission_transaction_id,
                        "updatedAt": datetime.utcnow(),
                    }
                },
                return_document=True,
            )
        except Exception:
            result = await collection.find_one_and_update(
                {"_id": attempt_id},
                {
                    "$set": {
                        "walletTransactionId": wallet_transaction_id,
                        "businessWalletTransactionId": business_wallet_transaction_id,
                        "commissionTransactionId": commission_transaction_id,
                        "updatedAt": datetime.utcnow(),
                    }
                },
                return_document=True,
            )

        return self._doc_to_payment_attempt(result) if result else None

    async def update_kyc_state(
        self,
        attempt_id: str,
        *,
        kyc_required: bool,
        kyc_eval_status: str,
        cash_coverage_status: str,
        latest_kyc_verification_id: Optional[str] = None,
        kyc_failure_code: Optional[str] = None,
    ) -> Optional[PaymentAttempt]:
        """Update KYC and coverage fields for a payment attempt."""
        update_data = {
            "kycRequired": kyc_required,
            "kycEvalStatus": kyc_eval_status,
            "cashCoverageStatus": cash_coverage_status,
            "kycDecisionAt": datetime.utcnow(),
            "kycFailureCode": kyc_failure_code,
            "updatedAt": datetime.utcnow(),
        }
        if latest_kyc_verification_id is not None:
            update_data["latestKycVerificationId"] = self._to_object_id(
                latest_kyc_verification_id
            )

        collection = self._get_collection()
        try:
            result = await collection.find_one_and_update(
                {"_id": ObjectId(attempt_id)},
                {"$set": update_data},
                return_document=True,
            )
        except Exception:
            result = await collection.find_one_and_update(
                {"_id": attempt_id},
                {"$set": update_data},
                return_document=True,
            )
        return self._doc_to_payment_attempt(result) if result else None

    async def get_expired(self) -> List[PaymentAttempt]:
        """Get all expired payment attempts that need to be marked as expired."""
        collection = self._get_collection()
        now = datetime.utcnow()
        cursor = collection.find(
            {
                "status": {
                    "$in": [
                        PaymentAttemptStatus.PENDING.value,
                        PaymentAttemptStatus.AWAITING_PROOF.value,
                        PaymentAttemptStatus.AWAITING_BUSINESS.value,
                        PaymentAttemptStatus.AWAITING_KYC.value,
                    ]
                },
                "expiresAt": {"$lte": now, "$ne": None},
            }
        )
        return [self._doc_to_payment_attempt(doc) async for doc in cursor]

    async def get_by_customer(
        self, customer_id: str, limit: int = 20, offset: int = 0
    ) -> List[PaymentAttempt]:
        """Get payment attempts for a customer (via orders)."""
        # This requires a join with orders collection
        # For now, we'll implement a simpler version
        db = get_database()
        orders_collection = db["orders"]

        # Get customer's order IDs
        order_ids = await orders_collection.distinct(
            "_id", {"customerId": self._to_object_id(customer_id)}
        )
        collection = self._get_collection()
        cursor = (
            collection.find({"orderId": {"$in": order_ids}})
            .sort("createdAt", -1)
            .skip(offset)
            .limit(limit)
        )

        return [self._doc_to_payment_attempt(doc) async for doc in cursor]

    async def list_filtered(
        self,
        *,
        order_ids: Optional[List[Any]] = None,
        payment_method_id: Optional[str] = None,
        status_in: Optional[List[str]] = None,
        from_date: Optional[datetime] = None,
        to_date: Optional[datetime] = None,
        limit: int = 50,
        offset: int = 0,
    ) -> Tuple[List[PaymentAttempt], int]:
        """
        List payment attempts with optional filters and pagination.

        Notes:
        - order_ids should be raw Mongo IDs (ObjectId or str), not coerced here.
        - status_in should contain string enum values (e.g. "pending", "completed").
        """
        collection = self._get_collection()
        query: Dict[str, Any] = {}

        if order_ids is not None:
            # If caller supplies an empty list, return empty fast.
            if not order_ids:
                return [], 0
            query["orderId"] = {"$in": order_ids}

        if payment_method_id:
            query["paymentMethodId"] = self._to_object_id(payment_method_id)

        if status_in:
            query["status"] = {"$in": status_in}

        if from_date or to_date:
            query.setdefault("createdAt", {})
            if from_date:
                query["createdAt"]["$gte"] = from_date
            if to_date:
                query["createdAt"]["$lte"] = to_date

        total = await collection.count_documents(query)
        cursor = (
            collection.find(query).sort("createdAt", -1).skip(offset).limit(limit)
        )
        attempts = [self._doc_to_payment_attempt(doc) async for doc in cursor]
        return attempts, total


async def create_payment_indexes():
    """Create MongoDB indexes for payment attempts collection."""
    db = get_database()
    collection = db["payment_attempts"]

    await collection.create_index("orderId")
    # Un solo intento activo por pedido. partialFilterExpression con $in exige
    # MongoDB 6+ (misma regla que en clients/mongodb_client.py).
    await collection.create_index(
        "orderId",
        unique=True,
        name=ACTIVE_ATTEMPT_UNIQUE_INDEX,
        partialFilterExpression={
            "status": {"$in": sorted(ACTIVE_ATTEMPT_STATUSES)}
        },
        background=True,
    )
    await collection.create_index("stripePaymentIntentId", sparse=True)
    await collection.create_index([("status", 1), ("expiresAt", 1)])
    await collection.create_index("createdAt")
    await collection.create_index([("kycEvalStatus", 1), ("createdAt", -1)])
    await collection.create_index("latestKycVerificationId", sparse=True)

    print("✓ Payment attempt indexes created")


# Repository instance
payment_attempts_repo = PaymentAttemptRepository()
