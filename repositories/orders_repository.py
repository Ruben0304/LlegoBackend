"""Repository classes for Orders, Delivery Persons, and Location Updates."""

from datetime import datetime, timedelta
from typing import Any, Dict, List, Optional, Set, Tuple

from bson import ObjectId

from clients.mongodb_client import get_database
from domain.orders import (
    Order,
    OrderComment,
    OrderItem,
    OrderStatus,
    OrderTimeline,
    PaymentStatus,
)

# Estados en los que un pedido con chofer cuenta como "su entrega en curso"
# (myCurrentDelivery). Lo comparten get_current_delivery y la push de "nuevo
# pedido disponible", que no se manda a quien ya está con una entrega.from repositories.delivery_persons_repository import DeliveryPersonRepository
from repositories.order_locations_repository import OrderLocationRepository
from repositories.branch_delivery_requests_repository import BranchDeliveryRequestRepository
from repositories.branch_delivery_requests_repository import BranchDeliveryRequestRepository
from repositories.delivery_persons_repository import DeliveryPersonRepository
from repositories.order_locations_repository import OrderLocationRepository

COURIER_ACTIVE_ORDER_STATUSES = [
    OrderStatus.AWAITING_DELIVERY_ACCEPTANCE.value,
    OrderStatus.PENDING_PAYMENT.value,
    OrderStatus.PAYMENT_IN_PROGRESS.value,
    OrderStatus.ACCEPTED.value,
    OrderStatus.PREPARING.value,
    OrderStatus.READY_FOR_PICKUP.value,
    OrderStatus.ON_THE_WAY.value,
]

# Estados finales: cualquier otro estado es un pedido "en curso".
FINAL_ORDER_STATUSES = [
    OrderStatus.DELIVERED.value,
    OrderStatus.CANCELLED.value,
    OrderStatus.REJECTED_BY_STORE.value,
]


class OrderRepository:
    """Repository for order operations."""

    collection_name = "orders"

    def _get_collection(self):
        return get_database()[self.collection_name]

    @staticmethod
    def _to_object_id(value: str):
        try:
            return ObjectId(value)
        except Exception:
            return value

    @staticmethod
    def _doc_to_order(doc: dict) -> Order:
        """Convert MongoDB document to Order model."""
        doc["_id"] = str(doc["_id"])
        return Order(**doc)

    async def create(self, order: Order) -> Order:
        """Create a new order."""
        collection = self._get_collection()
        doc = order.model_dump(by_alias=True)
        doc["_id"] = self._to_object_id(doc["_id"])
        doc["customerId"] = self._to_object_id(doc["customerId"])
        doc["branchId"] = self._to_object_id(doc["branchId"])
        doc["businessId"] = self._to_object_id(doc["businessId"])
        if doc.get("deliveryPersonId") is not None:
            doc["deliveryPersonId"] = self._to_object_id(doc["deliveryPersonId"])
        if doc.get("currentPaymentAttemptId") is not None:
            doc["currentPaymentAttemptId"] = self._to_object_id(
                doc["currentPaymentAttemptId"]
            )
        await collection.insert_one(doc)
        return order

    async def get_by_id(self, order_id: str, *, session=None) -> Optional[Order]:
        """Get order by ID."""
        collection = self._get_collection()
        options = {"session": session} if session is not None else {}
        doc = await collection.find_one({"_id": self._to_object_id(order_id)}, **options)
        return self._doc_to_order(doc) if doc else None

    async def get_by_order_number(self, order_number: str) -> Optional[Order]:
        """Get order by order number."""
        collection = self._get_collection()
        doc = await collection.find_one({"orderNumber": order_number})
        return self._doc_to_order(doc) if doc else None

    async def get_by_customer(
        self,
        customer_id: str,
        status: Optional[OrderStatus] = None,
        limit: int = 20,
        offset: int = 0,
    ) -> tuple[List[Order], int]:
        """Get orders by customer with pagination."""
        collection = self._get_collection()
        query: Dict[str, Any] = {"customerId": self._to_object_id(customer_id)}
        if status:
            query["status"] = status.value

        total = await collection.count_documents(query)
        cursor = collection.find(query).sort("createdAt", -1).skip(offset).limit(limit)
        orders = [self._doc_to_order(doc) async for doc in cursor]
        return orders, total

    async def get_by_branch(
        self,
        branch_id: str,
        status: Optional[OrderStatus] = None,
        from_date: Optional[datetime] = None,
        to_date: Optional[datetime] = None,
        limit: int = 50,
        offset: int = 0,
    ) -> tuple[List[Order], int]:
        """Get orders by branch with filters and pagination."""
        collection = self._get_collection()
        query: Dict[str, Any] = {"branchId": self._to_object_id(branch_id)}

        if status:
            query["status"] = status.value
        if from_date:
            query.setdefault("createdAt", {})["$gte"] = from_date
        if to_date:
            query.setdefault("createdAt", {})["$lte"] = to_date

        total = await collection.count_documents(query)
        cursor = collection.find(query).sort("createdAt", -1).skip(offset).limit(limit)
        orders = [self._doc_to_order(doc) async for doc in cursor]
        return orders, total

    async def get_active(
        self,
        branch_id: Optional[str] = None,
        limit: int = 50,
        offset: int = 0,
    ) -> tuple[List[Order], int]:
        """
        Get active orders (not cancelled and not delivered).

        If branch_id is provided, filters by a single branch; otherwise returns
        active orders across all branches.
        """
        collection = self._get_collection()
        query: Dict[str, Any] = {
            "status": {
                "$nin": [
                    OrderStatus.CANCELLED.value,
                    OrderStatus.DELIVERED.value,
                ]
            }
        }
        if branch_id:
            query["branchId"] = self._to_object_id(branch_id)

        total = await collection.count_documents(query)
        cursor = collection.find(query).sort("createdAt", -1).skip(offset).limit(limit)
        orders = [self._doc_to_order(doc) async for doc in cursor]
        return orders, total

    async def list_filtered(
        self,
        *,
        status_in: Optional[List[str]] = None,
        business_id: Optional[str] = None,
        branch_id: Optional[str] = None,
        from_date: Optional[datetime] = None,
        to_date: Optional[datetime] = None,
        limit: int = 50,
        offset: int = 0,
    ) -> Tuple[List[Order], int]:
        """
        Global admin listing: any combination of status/business/branch/date
        range, no field required. Backs both the "live" queue (statusIn = active
        statuses, no date range) and "history" (date range, any status) views —
        see admin_orders in schema/orders/queries.py.
        """
        collection = self._get_collection()
        query: Dict[str, Any] = {}

        if status_in:
            query["status"] = {"$in": status_in}
        if business_id:
            query["businessId"] = self._to_object_id(business_id)
        if branch_id:
            query["branchId"] = self._to_object_id(branch_id)
        if from_date or to_date:
            query.setdefault("createdAt", {})
            if from_date:
                query["createdAt"]["$gte"] = from_date
            if to_date:
                query["createdAt"]["$lte"] = to_date

        total = await collection.count_documents(query)
        cursor = collection.find(query).sort("createdAt", -1).skip(offset).limit(limit)
        orders = [self._doc_to_order(doc) async for doc in cursor]
        return orders, total

    async def get_pending_by_branch(self, branch_id: str) -> List[Order]:
        """Get pending orders for a branch."""
        collection = self._get_collection()
        query = {
            "branchId": self._to_object_id(branch_id),
            "status": {
                "$in": [
                    OrderStatus.PENDING_ACCEPTANCE.value,
                    OrderStatus.AWAITING_DELIVERY_ACCEPTANCE.value,
                    OrderStatus.PENDING_PAYMENT.value,
                    OrderStatus.MODIFIED_BY_STORE.value,
                    OrderStatus.REJECTED_BY_STORE.value,
                ]
            },
        }
        cursor = collection.find(query).sort("createdAt", 1)
        return [self._doc_to_order(doc) async for doc in cursor]

    async def get_ready_for_pickup_nearby(
        self, longitude: float, latitude: float, radius_km: float = 5.0
    ) -> List[Order]:
        """Get orders ready for pickup near a location using H3 index."""
        import h3

        from services.orders.utils import H3_RESOLUTION, coords_to_h3

        center_h3 = coords_to_h3(latitude, longitude, H3_RESOLUTION)
        # Cap radius to prevent excessive H3 cell generation
        capped_radius = min(radius_km, 100.0)
        # H3 resolution 7: average hex edge length ~1.22 km
        import math

        k = max(1, math.ceil(capped_radius / 1.22))
        nearby_cells = list(h3.grid_disk(center_h3, k))

        collection = self._get_collection()
        query = {
            "status": OrderStatus.READY_FOR_PICKUP.value,
            "deliveryPersonId": None,
            "branchH3": {"$in": nearby_cells},
        }
        cursor = collection.find(query).limit(50)
        return [self._doc_to_order(doc) async for doc in cursor]

    async def get_ready_for_pickup_by_branches(
        self, branch_ids: List[str]
    ) -> List[Order]:
        """Get orders ready for pickup for specific linked branches."""
        collection = self._get_collection()
        query = {
            "status": OrderStatus.READY_FOR_PICKUP.value,
            "deliveryPersonId": None,
            "branchId": {"$in": [self._to_object_id(bid) for bid in branch_ids]},
        }
        cursor = collection.find(query).sort("createdAt", 1).limit(50)
        return [self._doc_to_order(doc) async for doc in cursor]

    async def get_awaiting_delivery_acceptance_nearby(
        self, longitude: float, latitude: float, radius_km: float = 5.0
    ) -> List[Order]:
        """Get orders awaiting courier acceptance near a location using H3 index."""
        import h3

        from services.orders.utils import H3_RESOLUTION, coords_to_h3

        center_h3 = coords_to_h3(latitude, longitude, H3_RESOLUTION)
        capped_radius = min(radius_km, 100.0)
        import math

        k = max(1, math.ceil(capped_radius / 1.22))
        nearby_cells = list(h3.grid_disk(center_h3, k))

        collection = self._get_collection()
        query = {
            "status": OrderStatus.AWAITING_DELIVERY_ACCEPTANCE.value,
            "deliveryPersonId": None,
            "branchH3": {"$in": nearby_cells},
        }
        cursor = collection.find(query).sort("createdAt", 1).limit(50)
        return [self._doc_to_order(doc) async for doc in cursor]

    async def get_awaiting_delivery_acceptance_by_branches(
        self, branch_ids: List[str]
    ) -> List[Order]:
        """Get orders awaiting courier acceptance for specific linked branches."""
        collection = self._get_collection()
        query = {
            "status": OrderStatus.AWAITING_DELIVERY_ACCEPTANCE.value,
            "deliveryPersonId": None,
            "branchId": {"$in": [self._to_object_id(bid) for bid in branch_ids]},
        }
        cursor = collection.find(query).sort("createdAt", 1).limit(50)
        return [self._doc_to_order(doc) async for doc in cursor]

    async def get_current_delivery(self, delivery_person_id: str) -> Optional[Order]:
        """Get current order being delivered by a delivery person."""
        collection = self._get_collection()
        doc = await collection.find_one(
            {
                "deliveryPersonId": self._to_object_id(delivery_person_id),
                "status": {"$in": COURIER_ACTIVE_ORDER_STATUSES},
            }
        )
        return self._doc_to_order(doc) if doc else None

    async def _count_active(self, field: str, ids: List[str]) -> int:
        if not ids:
            return 0
        return await self._get_collection().count_documents(
            {
                field: {"$in": [self._to_object_id(i) for i in ids]},
                "status": {"$nin": FINAL_ORDER_STATUSES},
            }
        )

    async def count_active_for_branch(self, branch_id: str) -> int:
        """Pedidos en curso (no finales) de una sucursal."""
        return await self._count_active("branchId", [branch_id])

    async def count_active_for_branches(self, branch_ids: List[str]) -> int:
        return await self._count_active("branchId", branch_ids)

    async def count_active_for_customer(self, user_id: str) -> int:
        return await self._count_active("customerId", [user_id])

    async def count_active_for_delivery_person(self, delivery_person_id: str) -> int:
        return await self._count_active("deliveryPersonId", [delivery_person_id])

    async def get_delivery_person_ids_with_active_order(
        self, delivery_person_ids: List[str]
    ) -> Set[str]:
        """De esos mensajeros, los que tienen una entrega en curso (lo que
        devolvería get_current_delivery), en una sola consulta."""
        if not delivery_person_ids:
            return set()
        collection = self._get_collection()
        busy = await collection.distinct(
            "deliveryPersonId",
            {
                "deliveryPersonId": {
                    "$in": [self._to_object_id(dp_id) for dp_id in delivery_person_ids]
                },
                "status": {"$in": COURIER_ACTIVE_ORDER_STATUSES},
            },
        )
        return {str(dp_id) for dp_id in busy if dp_id is not None}

    async def update_status(
        self,
        order_id: str,
        status: OrderStatus,
        timeline_entry: OrderTimeline,
        extra_set_fields: Optional[Dict[str, Any]] = None,
        expected_status: Optional[OrderStatus] = None,
        require_expired_deadline: bool = False,
        expected_delivery_person_id: Optional[str] = None,
    ) -> Optional[Order]:
        """Update order status and add timeline entry.

        Si se pasa `expected_status`, la escritura solo ocurre si el pedido sigue
        en ese estado (compare-and-set). Evita que, por ejemplo, el worker de
        timeouts cancele un pedido que acaba de pagarse en paralelo. Con
        `require_expired_deadline` ademas exige que el deadline siga vencido (un
        plazo recien extendido, p. ej. al iniciar el pago, invalida la escritura).
        Con `expected_delivery_person_id` solo escribe si ese mensajero sigue
        asignado (una accion de mensajero no pasa si lo desasignaron o reasignaron
        entre la lectura y la escritura).
        Devuelve None si la condicion ya no se cumple.
        """
        collection = self._get_collection()
        now = datetime.utcnow()
        set_fields: Dict[str, Any] = {
            "status": status.value,
            "updatedAt": now,
            "lastStatusAt": now,
        }

        # Set delivery tracking timestamps based on status
        if status == OrderStatus.ON_THE_WAY:
            set_fields["pickedUpAt"] = now
        elif status == OrderStatus.DELIVERED:
            set_fields["completedAt"] = now
            # Calculate duration from assignment
            order = await self.get_by_id(order_id)
            if order and order.assignedAt:
                delta = now - order.assignedAt
                set_fields["deliveryDurationMin"] = int(delta.total_seconds() / 60)
        if extra_set_fields:
            set_fields.update(extra_set_fields)

        query: Dict[str, Any] = {"_id": self._to_object_id(order_id)}
        if expected_status is not None:
            query["status"] = expected_status.value
        if expected_delivery_person_id is not None:
            query["deliveryPersonId"] = self._to_object_id(expected_delivery_person_id)
        if require_expired_deadline:
            query["deadlineAt"] = {"$lte": now}

        result = await collection.find_one_and_update(
            query,
            {
                "$set": set_fields,
                "$push": {"timeline": timeline_entry.model_dump()},
            },
            return_document=True,
        )
        return self._doc_to_order(result) if result else None

    async def mark_paid(
        self,
        order_id: str,
        attempt_id: str,
        from_statuses: List[OrderStatus],
        new_status: OrderStatus,
        timeline_entry: OrderTimeline,
        deadline_at: Optional[datetime],
        session=None,
    ) -> Optional[Order]:
        """Registra el pago y avanza el estado solo si el pedido sigue en uno de
        `from_statuses` (compare-and-set). None si ya no estaba ahi."""
        collection = self._get_collection()
        now = datetime.utcnow()
        result = await collection.find_one_and_update(
            {
                "_id": self._to_object_id(order_id),
                "status": {"$in": [s.value for s in from_statuses]},
            },
            {
                "$set": {
                    "status": new_status.value,
                    "paymentStatus": PaymentStatus.COMPLETED.value,
                    "paymentId": attempt_id,
                    "paidAt": now,
                    "deadlineAt": deadline_at,
                    "updatedAt": now,
                    "lastStatusAt": now,
                },
                "$push": {"timeline": timeline_entry.model_dump()},
            },
            return_document=True,
            **({"session": session} if session is not None else {}),
        )
        return self._doc_to_order(result) if result else None

    async def record_payment(
        self,
        order_id: str,
        attempt_id: str,
        attention_reason: Optional[str] = None,
        timeline_entry: Optional[OrderTimeline] = None,
        session=None,
    ) -> Optional[Order]:
        """Registra que el pedido esta pagado sin tocar su estado. Si se pasa
        `attention_reason`, ademas marca el pedido para revision de un admin."""
        collection = self._get_collection()
        now = datetime.utcnow()
        set_fields: Dict[str, Any] = {
            "paymentStatus": PaymentStatus.COMPLETED.value,
            "paymentId": attempt_id,
            "paidAt": now,
            "updatedAt": now,
        }
        if attention_reason:
            set_fields.update(
                {
                    "requiresAttention": True,
                    "attentionReason": attention_reason,
                    "attentionAt": now,
                }
            )
        update: Dict[str, Any] = {"$set": set_fields}
        if timeline_entry is not None:
            update["$push"] = {"timeline": timeline_entry.model_dump()}
        result = await collection.find_one_and_update(
            {"_id": self._to_object_id(order_id)},
            update,
            return_document=True,
            **({"session": session} if session is not None else {}),
        )
        return self._doc_to_order(result) if result else None

    async def mark_requires_attention(
        self,
        order_id: str,
        reason: str,
        timeline_entry: Optional[OrderTimeline] = None,
        expected_status: Optional[OrderStatus] = None,
        clear_deadline: bool = False,
    ) -> Optional[Order]:
        """Marca un pedido para seguimiento manual (dinero en riesgo)."""
        collection = self._get_collection()
        now = datetime.utcnow()
        set_fields: Dict[str, Any] = {
            "requiresAttention": True,
            "attentionReason": reason,
            "attentionAt": now,
            "updatedAt": now,
        }
        if clear_deadline:
            set_fields["deadlineAt"] = None
        query: Dict[str, Any] = {"_id": self._to_object_id(order_id)}
        if expected_status is not None:
            query["status"] = expected_status.value
        update: Dict[str, Any] = {"$set": set_fields}
        if timeline_entry is not None:
            update["$push"] = {"timeline": timeline_entry.model_dump()}
        result = await collection.find_one_and_update(
            query, update, return_document=True
        )
        return self._doc_to_order(result) if result else None

    async def extend_deadline(
        self, order_id: str, deadline_at: datetime, expected_status: OrderStatus
    ) -> Optional[Order]:
        """Mueve el deadline hacia adelante (nunca lo acorta) si el pedido sigue
        en `expected_status`."""
        collection = self._get_collection()
        result = await collection.find_one_and_update(
            {
                "_id": self._to_object_id(order_id),
                "status": expected_status.value,
            },
            {
                "$max": {"deadlineAt": deadline_at},
                "$set": {"updatedAt": datetime.utcnow()},
            },
            return_document=True,
        )
        return self._doc_to_order(result) if result else None

    async def get_requiring_attention(
        self, limit: int = 50, offset: int = 0
    ) -> Tuple[List[Order], int]:
        """Pedidos marcados para seguimiento manual, mas recientes primero."""
        collection = self._get_collection()
        query = {"requiresAttention": True}
        total = await collection.count_documents(query)
        cursor = (
            collection.find(query).sort("attentionAt", -1).skip(offset).limit(limit)
        )
        return [self._doc_to_order(doc) async for doc in cursor], total

    async def mark_delivered_counted_for_customer(self, order_id: str) -> Optional[str]:
        """
        Mark an order as already counted for customer's deliveredOrdersCount.

        Returns customerId only on first successful mark. Subsequent calls return None.
        """
        collection = self._get_collection()
        result = await collection.find_one_and_update(
            {
                "_id": self._to_object_id(order_id),
                "status": OrderStatus.DELIVERED.value,
                "deliveryCountedForCustomer": {"$ne": True},
            },
            {
                "$set": {
                    "deliveryCountedForCustomer": True,
                    "updatedAt": datetime.utcnow(),
                }
            },
            return_document=True,
        )
        if not result:
            return None
        customer_id = result.get("customerId")
        return str(customer_id) if customer_id is not None else None

    async def update_items(
        self,
        order_id: str,
        items: List[OrderItem],
        subtotal: float,
        service_charge: float,
        total: float,
        timeline_entry: OrderTimeline,
    ) -> Optional[Order]:
        """Update order items (for store modifications)."""
        collection = self._get_collection()
        now = datetime.utcnow()
        result = await collection.find_one_and_update(
            {"_id": self._to_object_id(order_id)},
            {
                "$set": {
                    "items": [item.model_dump() for item in items],
                    "subtotal": subtotal,
                    "serviceCharge": service_charge,
                    "total": total,
                    "status": OrderStatus.MODIFIED_BY_STORE.value,
                    "deliveryPersonId": None,
                    "currentPaymentAttemptId": None,
                    "deadlineAt": now + timedelta(minutes=15),
                    "updatedAt": now,
                    "lastStatusAt": now,
                },
                "$push": {"timeline": timeline_entry.model_dump()},
            },
            return_document=True,
        )
        return self._doc_to_order(result) if result else None

    async def resubmit_order(
        self,
        order_id: str,
        timeline_entry: OrderTimeline,
        items: Optional[List[OrderItem]] = None,
        subtotal: Optional[float] = None,
        service_charge: Optional[float] = None,
        total: Optional[float] = None,
    ) -> Optional[Order]:
        """Resubmit an order back to pending acceptance from pre-preparation states."""
        collection = self._get_collection()
        now = datetime.utcnow()
        set_fields: Dict[str, Any] = {
            "status": OrderStatus.PENDING_ACCEPTANCE.value,
            "deadlineAt": now + timedelta(minutes=15),
            "deliveryPersonId": None,
            "currentPaymentAttemptId": None,
            "paymentStatus": PaymentStatus.PENDING.value,
            "paymentId": None,
            "paidAt": None,
            "updatedAt": now,
            "lastStatusAt": now,
        }
        if items is not None:
            set_fields["items"] = [item.model_dump() for item in items]
        if subtotal is not None:
            set_fields["subtotal"] = subtotal
        if service_charge is not None:
            set_fields["serviceCharge"] = service_charge
        if total is not None:
            set_fields["total"] = total

        result = await collection.find_one_and_update(
            {"_id": self._to_object_id(order_id)},
            {
                "$set": set_fields,
                "$inc": {"resubmissionCount": 1},
                "$push": {"timeline": timeline_entry.model_dump()},
            },
            return_document=True,
        )
        return self._doc_to_order(result) if result else None

    async def get_expired_preparation_candidates(
        self,
        statuses: List[OrderStatus],
        now: Optional[datetime] = None,
        limit: int = 100,
    ) -> List[Order]:
        """Get orders with elapsed deadlines before preparation."""
        collection = self._get_collection()
        current_time = now or datetime.utcnow()
        query = {
            "status": {"$in": [status.value for status in statuses]},
            "deadlineAt": {"$lte": current_time},
        }
        cursor = collection.find(query).sort("deadlineAt", 1).limit(limit)
        return [self._doc_to_order(doc) async for doc in cursor]

    async def assign_delivery_person(
        self,
        order_id: str,
        delivery_person_id: str,
        estimated_delivery_time: datetime,
        only_unassigned_in_statuses: Optional[List[OrderStatus]] = None,
    ) -> Optional[Order]:
        """Assign a delivery person to an order.

        Con `only_unassigned_in_statuses` la asignación es condicional: solo si el pedido
        sigue en uno de esos estados y sin mensajero (devuelve None si otro se adelantó)."""
        collection = self._get_collection()
        now = datetime.utcnow()
        query: Dict[str, Any] = {"_id": self._to_object_id(order_id)}
        if only_unassigned_in_statuses is not None:
            query["status"] = {"$in": [st.value for st in only_unassigned_in_statuses]}
            query["deliveryPersonId"] = None
        result = await collection.find_one_and_update(
            query,
            {
                "$set": {
                    "deliveryPersonId": self._to_object_id(delivery_person_id),
                    "estimatedDeliveryTime": estimated_delivery_time,
                    "assignedAt": now,
                    "updatedAt": now,
                }
            },
            return_document=True,
        )
        return self._doc_to_order(result) if result else None

    async def set_delivery_person(
        self, order_id: str, delivery_person_id: str
    ) -> Optional[Order]:
        """Set reserved delivery person without delivery assignment timestamps."""
        collection = self._get_collection()
        result = await collection.find_one_and_update(
            {
                "_id": self._to_object_id(order_id),
                "status": OrderStatus.AWAITING_DELIVERY_ACCEPTANCE.value,
                "deliveryPersonId": None,
            },
            {
                "$set": {
                    "deliveryPersonId": self._to_object_id(delivery_person_id),
                    "updatedAt": datetime.utcnow(),
                }
            },
            return_document=True,
        )
        return self._doc_to_order(result) if result else None

    async def clear_delivery_person(
        self, order_id: str, expected_delivery_person_id: Optional[str] = None
    ) -> Optional[Order]:
        """Remove reserved delivery person from order.

        Con `expected_delivery_person_id` solo lo quita si sigue siendo ese mensajero
        (si no, devuelve None: otro ya lo reasigno o lo solto)."""
        collection = self._get_collection()
        query: Dict[str, Any] = {"_id": self._to_object_id(order_id)}
        if expected_delivery_person_id is not None:
            query["deliveryPersonId"] = self._to_object_id(expected_delivery_person_id)
        result = await collection.find_one_and_update(
            query,
            {
                "$set": {
                    "deliveryPersonId": None,
                    "updatedAt": datetime.utcnow(),
                }
            },
            return_document=True,
        )
        return self._doc_to_order(result) if result else None

    async def courier_holds_order(self, order_id: str, delivery_person_id: str) -> bool:
        """True si ese mensajero sigue asignado al pedido y este sigue activo.

        Un solo update condicional (el filtro lleva mensajero y estado): `$set` del
        mismo `deliveryPersonId` no cambia nada, solo sirve para que Mongo evalue la
        condicion de forma atomica con otras escrituras del pedido.
        """
        dp_id = self._to_object_id(delivery_person_id)
        result = await self._get_collection().update_one(
            {
                "_id": self._to_object_id(order_id),
                "deliveryPersonId": dp_id,
                "status": {"$in": COURIER_ACTIVE_ORDER_STATUSES},
            },
            {"$set": {"deliveryPersonId": dp_id}},
        )
        return result.matched_count == 1

    async def add_comment(
        self, order_id: str, comment: OrderComment
    ) -> Optional[Order]:
        """Add a comment to an order."""
        collection = self._get_collection()
        result = await collection.find_one_and_update(
            {"_id": self._to_object_id(order_id)},
            {
                "$push": {"comments": comment.model_dump()},
                "$set": {"updatedAt": datetime.utcnow()},
            },
            return_document=True,
        )
        return self._doc_to_order(result) if result else None

    async def add_rating(
        self, order_id: str, rating: int, comment: Optional[str] = None
    ) -> Optional[Order]:
        """Add rating to a delivered order."""
        collection = self._get_collection()
        update = {"$set": {"rating": rating, "updatedAt": datetime.utcnow()}}
        if comment:
            update["$set"]["ratingComment"] = comment

        result = await collection.find_one_and_update(
            {"_id": self._to_object_id(order_id)}, update, return_document=True
        )
        return self._doc_to_order(result) if result else None

    async def update_delivery_fee(
        self,
        order_id: str,
        delivery_fee: float,
        total: float,
        delivery_mode: str = "branch",
    ) -> Optional[Order]:
        """Update delivery fee and total (for branch manual override)."""
        collection = self._get_collection()
        now = datetime.utcnow()
        result = await collection.find_one_and_update(
            {"_id": self._to_object_id(order_id)},
            {
                "$set": {
                    "deliveryFee": delivery_fee,
                    "deliveryMode": delivery_mode,
                    "total": total,
                    "updatedAt": now,
                }
            },
            return_document=True,
        )
        return self._doc_to_order(result) if result else None

    async def update_payment_status(
        self,
        order_id: str,
        payment_status: PaymentStatus,
        payment_id: Optional[str] = None,
    ) -> Optional[Order]:
        """Update payment status."""
        collection = self._get_collection()
        update: Dict[str, Any] = {
            "paymentStatus": payment_status.value,
            "updatedAt": datetime.utcnow(),
        }
        if payment_id:
            update["paymentId"] = payment_id

        result = await collection.find_one_and_update(
            {"_id": self._to_object_id(order_id)},
            {"$set": update},
            return_document=True,
        )
        return self._doc_to_order(result) if result else None

    async def _revenue_by_currency(self, match_stage: Dict[str, Any], field: str) -> List[Dict[str, Any]]:
        """Ingresos de pedidos entregados separados por moneda: sumar CUP y USD juntos
        daba una cifra sin sentido (y las apps la mostraban con «$»)."""
        pipeline = [
            {"$match": {**match_stage, "status": "delivered"}},
            {"$group": {"_id": {"$ifNull": ["$currency", "USD"]}, "amount": {"$sum": f"${field}"}, "orders": {"$sum": 1}}},
            {"$sort": {"_id": 1}},
        ]
        rows = await self._get_collection().aggregate(pipeline).to_list(None)
        return [
            {"currency": row["_id"], "amount": round(float(row["amount"] or 0), 2), "orders": row["orders"]}
            for row in rows
        ]

    async def get_stats(
        self, branch_id: Optional[str], from_date: datetime, to_date: datetime
    ) -> Dict[str, Any]:
        """Get order statistics."""
        collection = self._get_collection()
        match_stage: Dict[str, Any] = {
            "createdAt": {"$gte": from_date, "$lte": to_date}
        }
        if branch_id:
            match_stage["branchId"] = self._to_object_id(branch_id)

        pipeline = [
            {"$match": match_stage},
            {
                "$group": {
                    "_id": None,
                    "totalOrders": {"$sum": 1},
                    "completedOrders": {
                        "$sum": {"$cond": [{"$eq": ["$status", "delivered"]}, 1, 0]}
                    },
                    "cancelledOrders": {
                        "$sum": {"$cond": [{"$eq": ["$status", "cancelled"]}, 1, 0]}
                    },
                    "totalRevenue": {
                        "$sum": {
                            "$cond": [{"$eq": ["$status", "delivered"]}, "$total", 0]
                        }
                    },
                }
            },
        ]

        result = await collection.aggregate(pipeline).to_list(1)
        if result:
            stats = result[0]
            stats.pop("_id", None)
            if stats["completedOrders"] > 0:
                stats["averageOrderValue"] = round(
                    stats["totalRevenue"] / stats["completedOrders"], 2
                )
            else:
                stats["averageOrderValue"] = 0
            stats["averageDeliveryTime"] = 30  # TODO: Calculate from timeline
            stats["revenueByCurrency"] = await self._revenue_by_currency(match_stage, "total")
            return stats

        return {
            "totalOrders": 0,
            "completedOrders": 0,
            "cancelledOrders": 0,
            "totalRevenue": 0,
            "averageOrderValue": 0,
            "averageDeliveryTime": 0,
            "revenueByCurrency": [],
        }

    async def get_dashboard_stats(
        self,
        business_id: str,
        from_date: datetime,
        to_date: datetime,
        branch_id: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Get dashboard statistics: revenue, completed, cancelled, top products."""
        collection = self._get_collection()
        match_stage: Dict[str, Any] = {
            "businessId": self._to_object_id(business_id),
            "createdAt": {"$gte": from_date, "$lte": to_date},
        }
        if branch_id:
            match_stage["branchId"] = self._to_object_id(branch_id)

        # Stats aggregation
        stats_pipeline = [
            {"$match": match_stage},
            {
                "$group": {
                    "_id": None,
                    "totalRevenue": {
                        "$sum": {
                            "$cond": [{"$eq": ["$status", "delivered"]}, "$subtotal", 0]
                        }
                    },
                    "completedOrders": {
                        "$sum": {"$cond": [{"$eq": ["$status", "delivered"]}, 1, 0]}
                    },
                    "cancelledOrders": {
                        "$sum": {"$cond": [{"$eq": ["$status", "cancelled"]}, 1, 0]}
                    },
                }
            },
        ]

        # Top products aggregation
        top_products_pipeline = [
            {"$match": {**match_stage, "status": "delivered"}},
            {"$unwind": "$items"},
            {
                "$match": {
                    "$or": [
                        {"items.itemType": "product"},
                        {"items.itemType": {"$exists": False}},  # Legacy orders
                    ]
                }
            },
            {
                "$group": {
                    "_id": {"$ifNull": ["$items.itemId", "$items.productId"]},
                    "name": {"$first": "$items.name"},
                    "imageUrl": {"$first": "$items.imageUrl"},
                    "currencies": {"$addToSet": {"$ifNull": ["$currency", "USD"]}},
                    "totalQuantity": {"$sum": "$items.quantity"},
                    "totalRevenue": {
                        "$sum": {
                            "$multiply": [
                                {"$ifNull": ["$items.finalPrice", "$items.price"]},
                                "$items.quantity",
                            ]
                        }
                    },
                }
            },
            {"$sort": {"totalQuantity": -1}},
            {"$limit": 10},
        ]

        stats_result = await collection.aggregate(stats_pipeline).to_list(1)
        top_products = await collection.aggregate(top_products_pipeline).to_list(10)

        stats = stats_result[0] if stats_result else {}
        stats.pop("_id", None)

        return {
            "totalRevenue": round(stats.get("totalRevenue", 0), 2),
            "revenueByCurrency": await self._revenue_by_currency(match_stage, "subtotal"),
            "completedOrders": stats.get("completedOrders", 0),
            "cancelledOrders": stats.get("cancelledOrders", 0),
            "topProducts": [
                {
                    "productId": p["_id"],
                    "name": p["name"],
                    "imageUrl": p["imageUrl"],
                    "totalQuantity": p["totalQuantity"],
                    "totalRevenue": round(p["totalRevenue"], 2),
                    # Moneda de todas sus ventas; None si se vendió en varias (el total
                    # mezcla CUP y USD y no tiene sentido mostrarlo como importe)
                    "currency": p["currencies"][0] if len(p.get("currencies") or []) == 1 else None,
                }
                for p in top_products
            ],
        }

    async def get_by_delivery_person(
        self,
        delivery_person_id: str,
        page: int = 1,
        page_size: int = 20,
        status: Optional[str] = None,
    ) -> List[Order]:
        """Get orders assigned to a delivery person, sorted by most recent."""
        collection = self._get_collection()
        query: Dict[str, Any] = {
            "deliveryPersonId": self._to_object_id(delivery_person_id)
        }
        if status:
            query["status"] = status
        skip = (page - 1) * page_size
        cursor = (
            collection.find(query).sort("completedAt", -1).skip(skip).limit(page_size)
        )
        return [self._doc_to_order(doc) async for doc in cursor]

    async def find_delivered_orders_for_delivery_person(
        self,
        delivery_person_id: str,
        query_filters: Optional[Dict[str, Any]] = None,
        limit: int = 20,
        sort: Optional[List[Tuple[str, int]]] = None,
        projection: Optional[Dict[str, int]] = None,
    ) -> List[Dict[str, Any]]:
        """
        Query delivered orders for a delivery person using projection and stable sorting.

        This is intended for read-optimized courier history endpoints.
        """
        collection = self._get_collection()
        query: Dict[str, Any] = {
            "deliveryPersonId": self._to_object_id(delivery_person_id),
            "status": OrderStatus.DELIVERED.value,
            "completedAt": {"$ne": None},
        }
        if query_filters:
            query.update(query_filters)

        query_sort = sort or [("completedAt", -1), ("_id", -1)]
        cursor = (
            collection.find(query, projection=projection).sort(query_sort).limit(limit)
        )
        return [doc async for doc in cursor]

    async def count_delivered_orders_for_delivery_person(
        self,
        delivery_person_id: str,
        query_filters: Optional[Dict[str, Any]] = None,
    ) -> int:
        """Count delivered orders for a delivery person with optional extra filters."""
        collection = self._get_collection()
        query: Dict[str, Any] = {
            "deliveryPersonId": self._to_object_id(delivery_person_id),
            "status": OrderStatus.DELIVERED.value,
            "completedAt": {"$ne": None},
        }
        if query_filters:
            query.update(query_filters)
        return await collection.count_documents(query)

    async def get_delivery_person_stats(
        self, delivery_person_id: str
    ) -> Dict[str, Any]:
        """Get aggregated delivery stats for a delivery person."""
        collection = self._get_collection()
        pipeline = [
            {
                "$match": {
                    "deliveryPersonId": self._to_object_id(delivery_person_id),
                    "status": "delivered",
                }
            },
            {
                "$group": {
                    "_id": None,
                    "totalDeliveries": {"$sum": 1},
                    "totalEarnings": {"$sum": {"$ifNull": ["$deliveryEarnings", 0]}},
                    "totalDistanceKm": {
                        "$sum": {"$ifNull": ["$deliveryDistanceKm", 0]}
                    },
                    "avgDurationMin": {
                        "$avg": {"$ifNull": ["$deliveryDurationMin", 0]}
                    },
                    "avgRating": {"$avg": "$rating"},
                }
            },
        ]
        result = await collection.aggregate(pipeline).to_list(1)
        if result:
            stats = result[0]
            stats.pop("_id", None)
            stats["avgDurationMin"] = round(stats.get("avgDurationMin") or 0, 1)
            stats["avgRating"] = round(stats.get("avgRating") or 0, 2)
            stats["totalEarnings"] = round(stats.get("totalEarnings") or 0, 2)
            stats["totalDistanceKm"] = round(stats.get("totalDistanceKm") or 0, 2)
            return stats

        return {
            "totalDeliveries": 0,
            "totalEarnings": 0.0,
            "totalDistanceKm": 0.0,
            "avgDurationMin": 0,
            "avgRating": 0,
        }

    async def get_recent_delivery_fees(
        self, business_id: str, recency_limit: int = 30
    ) -> Dict[str, Any]:
        """Recent real delivery fees for a business, for the fee recommendation.

        Single aggregation call — never loads full order history into memory,
        just the last `recency_limit` delivered orders' fees. The actual
        statistics (median, confidence) are computed by
        services.orders.utils.compute_fee_recommendation from the returned
        "fees" list — this method only filters, sorts by recency, and limits.
        """
        collection = self._get_collection()
        pipeline = [
            {
                "$match": {
                    "businessId": self._to_object_id(business_id),
                    "status": OrderStatus.DELIVERED.value,
                    "deliveryFee": {"$gt": 0},
                }
            },
            {"$sort": {"completedAt": -1}},
            {"$limit": recency_limit},
            {
                "$group": {
                    "_id": None,
                    "fees": {"$push": "$deliveryFee"},
                    "oldestUsed": {"$min": "$completedAt"},
                    "newestUsed": {"$max": "$completedAt"},
                }
            },
        ]
        result = await collection.aggregate(pipeline).to_list(1)
        if not result:
            return {"fees": [], "oldestUsed": None, "newestUsed": None}
        doc = result[0]
        return {
            "fees": doc.get("fees", []),
            "oldestUsed": doc.get("oldestUsed"),
            "newestUsed": doc.get("newestUsed"),
        }








async def create_order_indexes():
    """Create MongoDB indexes for orders collections."""
    db = get_database()

    # Orders indexes
    orders = db.orders
    await orders.create_index([("customerId", 1), ("createdAt", -1)])
    await orders.create_index([("branchId", 1), ("status", 1), ("createdAt", -1)])
    await orders.create_index("orderNumber", unique=True)
    await orders.create_index("status")
    await orders.create_index([("paymentStatus", 1), ("status", 1)])
    await orders.create_index([("status", 1), ("deadlineAt", 1)])
    # Compound index for delivery person pickup queries (H3-based geo)
    await orders.create_index([("status", 1), ("deliveryPersonId", 1), ("branchH3", 1)])
    await orders.create_index([("deliveryPersonId", 1), ("completedAt", -1)])
    await orders.create_index(
        [("deliveryPersonId", 1), ("completedAt", -1), ("_id", -1)],
        name="idx_delivery_person_completed_at_id",
    )
    await orders.create_index(
        [("deliveryPersonId", 1), ("completedAt", -1), ("_id", -1)],
        name="idx_delivery_person_completed_at_id_delivered_partial",
        partialFilterExpression={"status": OrderStatus.DELIVERED.value},
    )

    # Delivery persons indexes
    delivery_persons = db.delivery_persons
    await delivery_persons.create_index([("currentLocation", "2dsphere")])
    await delivery_persons.create_index([("isActive", 1), ("isOnline", 1)])
    await delivery_persons.create_index("userId", unique=True)

    # Order location updates indexes (with TTL)
    order_locations = db.order_location_updates
    await order_locations.create_index("orderId")
    await order_locations.create_index("timestamp", expireAfterSeconds=86400)

    print("✓ Order indexes created")


# Repository instances
orders_repo = OrderRepository()
delivery_persons_repo = DeliveryPersonRepository()
order_locations_repo = OrderLocationRepository()
branch_delivery_requests_repo = BranchDeliveryRequestRepository()
