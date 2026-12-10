"""Repositorio BranchDeliveryRequestRepository."""

from datetime import datetime
from typing import Any, Dict, List, Optional
from bson import ObjectId
from clients.mongodb_client import get_database
from domain.orders import (
    BranchDeliveryRequest,
    DeliveryRequestStatus,
)


class BranchDeliveryRequestRepository:
    """Repository for branch delivery request operations."""

    collection_name = "branch_delivery_requests"

    def _get_collection(self):
        return get_database()[self.collection_name]

    @staticmethod
    def _to_object_id(value: str):
        try:
            return ObjectId(value)
        except Exception:
            return value

    @staticmethod
    def _doc_to_request(doc: dict) -> BranchDeliveryRequest:
        doc["_id"] = str(doc["_id"])
        return BranchDeliveryRequest(**doc)

    async def create(self, request: BranchDeliveryRequest) -> BranchDeliveryRequest:
        collection = self._get_collection()
        doc = request.model_dump(by_alias=True)
        doc["_id"] = self._to_object_id(doc["_id"])
        doc["deliveryPersonId"] = self._to_object_id(doc["deliveryPersonId"])
        doc["branchId"] = self._to_object_id(doc["branchId"])
        if doc.get("respondedBy") is not None:
            doc["respondedBy"] = self._to_object_id(doc["respondedBy"])
        await collection.insert_one(doc)
        return request

    async def get_by_id(self, request_id: str) -> Optional[BranchDeliveryRequest]:
        collection = self._get_collection()
        doc = await collection.find_one({"_id": self._to_object_id(request_id)})
        return self._doc_to_request(doc) if doc else None

    async def get_by_delivery_person(
        self,
        delivery_person_id: str,
        status: Optional[DeliveryRequestStatus] = None,
    ) -> List[BranchDeliveryRequest]:
        collection = self._get_collection()
        query: Dict[str, Any] = {
            "deliveryPersonId": self._to_object_id(delivery_person_id)
        }
        if status:
            query["status"] = status.value
        cursor = collection.find(query).sort("createdAt", -1)
        return [self._doc_to_request(doc) async for doc in cursor]

    async def get_by_branch(
        self,
        branch_id: str,
        status: Optional[DeliveryRequestStatus] = None,
    ) -> List[BranchDeliveryRequest]:
        collection = self._get_collection()
        query: Dict[str, Any] = {"branchId": self._to_object_id(branch_id)}
        if status:
            query["status"] = status.value
        cursor = collection.find(query).sort("createdAt", -1)
        return [self._doc_to_request(doc) async for doc in cursor]

    async def get_existing(
        self, delivery_person_id: str, branch_id: str
    ) -> Optional[BranchDeliveryRequest]:
        collection = self._get_collection()
        doc = await collection.find_one(
            {
                "deliveryPersonId": self._to_object_id(delivery_person_id),
                "branchId": self._to_object_id(branch_id),
            }
        )
        return self._doc_to_request(doc) if doc else None

    async def update_status(
        self,
        request_id: str,
        status: DeliveryRequestStatus,
        responded_by: str,
    ) -> Optional[BranchDeliveryRequest]:
        """Atomic compare-and-swap: only applies when the document is still
        "pending". Two concurrent responses to the same request (e.g. an
        accept and a reject race) can no longer both succeed — the loser's
        filter matches nothing and this returns None, which callers must
        treat as "someone else already responded", not as success."""
        collection = self._get_collection()
        now = datetime.utcnow()
        result = await collection.find_one_and_update(
            {
                "_id": self._to_object_id(request_id),
                "status": DeliveryRequestStatus.PENDING.value,
            },
            {
                "$set": {
                    "status": status.value,
                    "respondedBy": self._to_object_id(responded_by),
                    "respondedAt": now,
                    "updatedAt": now,
                }
            },
            return_document=True,
        )
        return self._doc_to_request(result) if result else None
