"""Comisión pendiente de liquidar por pedidos cobrados en efectivo (un documento por pedido)."""

from datetime import datetime
from typing import Optional

from bson import ObjectId

from clients.mongodb_client import get_database

PENDING = "pending"


class CashSettlementRepository:
    collection_name = "cash_settlements"

    def _get_collection(self):
        return get_database()[self.collection_name]

    async def create_for_order(self, order, delivery_person_id: Optional[str] = None) -> bool:
        """Registra la liquidación del pedido una sola vez. Devuelve True si la creó.

        Upsert con $setOnInsert sobre orderId (más el índice único): un reintento no duplica.
        """
        doc = {
            "orderId": ObjectId(str(order.id)),
            "orderNumber": order.orderNumber,
            "branchId": ObjectId(str(order.branchId)),
            "businessId": ObjectId(str(order.businessId)),
            "customerId": ObjectId(str(order.customerId)),
            "deliveryPersonId": ObjectId(str(delivery_person_id)) if delivery_person_id else None,
            "currency": order.currency,
            "amountCollected": order.total,
            "deliveryFee": order.deliveryFee,
            "platformCommission": order.serviceCharge,
            "status": PENDING,
            "createdAt": datetime.utcnow(),
        }
        result = await self._get_collection().update_one(
            {"orderId": doc["orderId"]}, {"$setOnInsert": doc}, upsert=True
        )
        return result.upserted_id is not None


cash_settlements_repo = CashSettlementRepository()
