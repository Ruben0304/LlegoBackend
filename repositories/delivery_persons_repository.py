"""Repositorio DeliveryPersonRepository."""

from datetime import datetime
from typing import List, Optional
from bson import ObjectId
from pymongo.errors import DuplicateKeyError
from clients.mongodb_client import get_database
from domain.orders import (
    DeliveryPerson,
)


class DeliveryPersonRepository:
    """Repository for delivery person operations."""

    collection_name = "delivery_persons"

    def _get_collection(self):
        return get_database()[self.collection_name]

    @staticmethod
    def _to_object_id(value: str):
        try:
            return ObjectId(value)
        except Exception:
            return value

    @staticmethod
    def _doc_to_delivery_person(doc: dict) -> DeliveryPerson:
        """Convert MongoDB document to DeliveryPerson model."""
        doc["_id"] = str(doc["_id"])
        return DeliveryPerson(**doc)

    async def create(self, delivery_person: DeliveryPerson) -> DeliveryPerson:
        """Create a new delivery person."""
        collection = self._get_collection()
        doc = delivery_person.model_dump(by_alias=True)
        doc["_id"] = self._to_object_id(doc["_id"])
        doc["userId"] = self._to_object_id(doc["userId"])
        if doc.get("currentOrderId") is not None:
            doc["currentOrderId"] = self._to_object_id(doc["currentOrderId"])
        doc["linkedBranchIds"] = [
            self._to_object_id(bid) for bid in doc.get("linkedBranchIds", [])
        ]
        await collection.insert_one(doc)
        return delivery_person

    async def get_by_id(self, delivery_person_id: str) -> Optional[DeliveryPerson]:
        """Get delivery person by ID."""
        collection = self._get_collection()
        doc = await collection.find_one({"_id": self._to_object_id(delivery_person_id)})
        return self._doc_to_delivery_person(doc) if doc else None

    async def get_by_user_id(self, user_id: str) -> Optional[DeliveryPerson]:
        """Get delivery person by user ID."""
        collection = self._get_collection()
        doc = await collection.find_one({"userId": self._to_object_id(user_id)})
        return self._doc_to_delivery_person(doc) if doc else None

    async def approve_user(
        self, user_id: str, name: str, phone: Optional[str]
    ) -> DeliveryPerson:
        """Marca al usuario como mensajero aprobado, creando su registro si no existe.

        Upsert por userId (índice único idx_dp_user_id_unique): si ya tenía
        registro solo cambia `approved`, sin pisar nombre, teléfono ni vehículo;
        si no, nace con el nombre y el teléfono de la solicitud.
        """
        collection = self._get_collection()
        now = datetime.utcnow()
        template = DeliveryPerson(
            _id=str(ObjectId()),
            userId=user_id,
            name=name or "",
            phone=phone,
            vehicleType=None,
            approved=True,
            createdAt=now,
            updatedAt=now,
        )
        on_insert = template.model_dump(by_alias=True)
        on_insert["_id"] = self._to_object_id(on_insert["_id"])
        on_insert["userId"] = self._to_object_id(on_insert["userId"])
        for key in ("approved", "updatedAt"):
            on_insert.pop(key)

        update = {
            "$set": {"approved": True, "updatedAt": now},
            "$setOnInsert": on_insert,
        }
        try:
            doc = await collection.find_one_and_update(
                {"userId": self._to_object_id(user_id)},
                update,
                upsert=True,
                return_document=True,
            )
        except DuplicateKeyError:
            # Dos upserts a la vez: el otro insertó primero; ahora es un update.
            doc = await collection.find_one_and_update(
                {"userId": self._to_object_id(user_id)},
                {"$set": {"approved": True, "updatedAt": now}},
                return_document=True,
            )
        return self._doc_to_delivery_person(doc)

    async def revoke_user(self, user_id: str) -> Optional[DeliveryPerson]:
        """Quita el acceso de mensajero (approved=False). No crea registro."""
        collection = self._get_collection()
        doc = await collection.find_one_and_update(
            {"userId": self._to_object_id(user_id)},
            {"$set": {"approved": False, "isOnline": False, "updatedAt": datetime.utcnow()}},
            return_document=True,
        )
        return self._doc_to_delivery_person(doc) if doc else None

    async def get_by_ids(self, delivery_person_ids: List[str]) -> List[DeliveryPerson]:
        """Varios mensajeros por ID en una sola consulta (los que no existen se omiten)."""
        if not delivery_person_ids:
            return []
        collection = self._get_collection()
        cursor = collection.find(
            {"_id": {"$in": [self._to_object_id(dp_id) for dp_id in delivery_person_ids]}}
        )
        return [self._doc_to_delivery_person(doc) async for doc in cursor]

    async def get_available_nearby(
        self, longitude: float, latitude: float, radius_km: float = 5.0
    ) -> List[DeliveryPerson]:
        """Get available delivery persons near a location."""
        collection = self._get_collection()
        query = {
            "isActive": True,
            "isOnline": True,
            "currentOrderId": None,
            "currentLocation": {
                "$nearSphere": {
                    "$geometry": {
                        "type": "Point",
                        "coordinates": [longitude, latitude],
                    },
                    "$maxDistance": radius_km * 1000,
                }
            },
        }
        cursor = collection.find(query).limit(20)
        return [self._doc_to_delivery_person(doc) async for doc in cursor]

    async def update_location(
        self, delivery_person_id: str, longitude: float, latitude: float
    ) -> Optional[DeliveryPerson]:
        """Update delivery person location."""
        collection = self._get_collection()
        result = await collection.find_one_and_update(
            {"_id": self._to_object_id(delivery_person_id)},
            {
                "$set": {
                    "currentLocation": {
                        "type": "Point",
                        "coordinates": [longitude, latitude],
                    },
                    "updatedAt": datetime.utcnow(),
                }
            },
            return_document=True,
        )
        return self._doc_to_delivery_person(result) if result else None

    async def update_online_status(
        self, delivery_person_id: str, is_online: bool
    ) -> Optional[DeliveryPerson]:
        """Update delivery person online status."""
        collection = self._get_collection()
        result = await collection.find_one_and_update(
            {"_id": self._to_object_id(delivery_person_id)},
            {"$set": {"isOnline": is_online, "updatedAt": datetime.utcnow()}},
            return_document=True,
        )
        return self._doc_to_delivery_person(result) if result else None

    async def assign_order(
        self, delivery_person_id: str, order_id: str
    ) -> Optional[DeliveryPerson]:
        """Assign an order to a delivery person."""
        collection = self._get_collection()
        result = await collection.find_one_and_update(
            {"_id": self._to_object_id(delivery_person_id)},
            {
                "$set": {
                    "currentOrderId": self._to_object_id(order_id),
                    "updatedAt": datetime.utcnow(),
                }
            },
            return_document=True,
        )
        return self._doc_to_delivery_person(result) if result else None

    async def clear_current_order(self, delivery_person_id: str, order_id: str) -> bool:
        """Quita currentOrderId solo si sigue apuntando a ese pedido (sin sumar entrega)."""
        result = await self._get_collection().update_one(
            {
                "_id": self._to_object_id(delivery_person_id),
                "currentOrderId": self._to_object_id(order_id),
            },
            {"$set": {"currentOrderId": None, "updatedAt": datetime.utcnow()}},
        )
        return result.modified_count == 1

    async def complete_delivery(
        self, delivery_person_id: str
    ) -> Optional[DeliveryPerson]:
        """Mark delivery as complete and increment counter."""
        collection = self._get_collection()
        result = await collection.find_one_and_update(
            {"_id": self._to_object_id(delivery_person_id)},
            {
                "$set": {"currentOrderId": None, "updatedAt": datetime.utcnow()},
                "$inc": {"totalDeliveries": 1},
            },
            return_document=True,
        )
        return self._doc_to_delivery_person(result) if result else None

    async def add_linked_branch(
        self, delivery_person_id: str, branch_id: str
    ) -> Optional[DeliveryPerson]:
        """Add a branch to the delivery person's linked branches list."""
        collection = self._get_collection()
        result = await collection.find_one_and_update(
            {"_id": self._to_object_id(delivery_person_id)},
            {
                "$addToSet": {"linkedBranchIds": self._to_object_id(branch_id)},
                "$set": {"updatedAt": datetime.utcnow()},
            },
            return_document=True,
        )
        return self._doc_to_delivery_person(result) if result else None

    async def remove_linked_branch(
        self, delivery_person_id: str, branch_id: str
    ) -> Optional[DeliveryPerson]:
        """Remove a branch from the delivery person's linked branches list."""
        collection = self._get_collection()
        result = await collection.find_one_and_update(
            {"_id": self._to_object_id(delivery_person_id)},
            {
                "$pull": {"linkedBranchIds": self._to_object_id(branch_id)},
                "$set": {"updatedAt": datetime.utcnow()},
            },
            return_document=True,
        )
        return self._doc_to_delivery_person(result) if result else None

    async def unlink_all_from_branch(self, branch_id: str) -> int:
        """Remove a branch from all delivery persons' linkedBranchIds."""
        collection = self._get_collection()
        result = await collection.update_many(
            {"linkedBranchIds": self._to_object_id(branch_id)},
            {
                "$pull": {"linkedBranchIds": self._to_object_id(branch_id)},
                "$set": {"updatedAt": datetime.utcnow()},
            },
        )
        return result.modified_count

    async def update_rating(
        self, delivery_person_id: str, new_rating: float
    ) -> Optional[DeliveryPerson]:
        """Update delivery person rating (weighted average)."""
        collection = self._get_collection()
        dp = await self.get_by_id(delivery_person_id)
        if not dp:
            return None

        # Calculate weighted average
        total = dp.totalDeliveries
        if total == 0:
            avg_rating = new_rating
        else:
            avg_rating = ((dp.rating * total) + new_rating) / (total + 1)

        result = await collection.find_one_and_update(
            {"_id": self._to_object_id(delivery_person_id)},
            {"$set": {"rating": round(avg_rating, 2), "updatedAt": datetime.utcnow()}},
            return_document=True,
        )
        return self._doc_to_delivery_person(result) if result else None
