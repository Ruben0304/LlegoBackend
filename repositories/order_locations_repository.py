"""Repositorio OrderLocationRepository."""

from typing import List, Optional
from bson import ObjectId
from clients.mongodb_client import get_database
from domain.orders import (
    OrderLocationUpdate,
)


class OrderLocationRepository:
    """Repository for order location updates (tracking)."""

    collection_name = "order_location_updates"

    def _get_collection(self):
        return get_database()[self.collection_name]

    @staticmethod
    def _to_object_id(value: str):
        try:
            return ObjectId(value)
        except Exception:
            return value

    @staticmethod
    def _doc_to_location_update(doc: dict) -> OrderLocationUpdate:
        """Convert MongoDB document to OrderLocationUpdate model."""
        doc["_id"] = str(doc["_id"])
        return OrderLocationUpdate(**doc)

    async def create(self, location_update: OrderLocationUpdate) -> OrderLocationUpdate:
        """Create a new location update."""
        collection = self._get_collection()
        doc = location_update.model_dump(by_alias=True)
        doc["_id"] = self._to_object_id(doc["_id"])
        doc["orderId"] = self._to_object_id(doc["orderId"])
        doc["deliveryPersonId"] = self._to_object_id(doc["deliveryPersonId"])
        await collection.insert_one(doc)
        return location_update

    async def get_latest_by_order(self, order_id: str) -> Optional[OrderLocationUpdate]:
        """Get the latest location update for an order."""
        collection = self._get_collection()
        doc = await collection.find_one(
            {"orderId": self._to_object_id(order_id)},
            sort=[("timestamp", -1)],
        )
        return self._doc_to_location_update(doc) if doc else None

    async def get_by_order(
        self, order_id: str, limit: int = 100
    ) -> List[OrderLocationUpdate]:
        """Get location updates for an order."""
        collection = self._get_collection()
        cursor = (
            collection.find({"orderId": self._to_object_id(order_id)})
            .sort("timestamp", -1)
            .limit(limit)
        )
        return [self._doc_to_location_update(doc) async for doc in cursor]
