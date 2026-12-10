"""Acceso y seguimiento del pedido."""

import logging
from typing import Optional
from domain.orders import (
    Order,
)
from repositories import (
    branches_repo,
    businesses_repo,
)
from services.access.access_checker import access_checker
from services.orders.utils import (
    haversine_distance,
)
from services.orders.common import (  # noqa: F401  (se reexportan)
    MAX_DELIVERY_CODE_ATTEMPTS,
    MAX_ITEM_QUANTITY,
    MAX_ORDER_COMMENT_CHARS,
    MAX_ORDER_QUANTITY,
    VEHICLE_REQUIRED_MESSAGE,
    OrderValidationError,
)

from services.orders.common import *  # noqa: F401,F403

logger = logging.getLogger(__name__)


class OrderTrackingMixin:
    """Acceso y seguimiento del pedido."""

    async def user_can_access_order(
        self, order: Order, user_id: Optional[str], user_role: Optional[str] = None
    ) -> bool:
        """Cliente dueno, staff de plataforma (admin/manager, igual que el panel
        admin), staff con acceso a la sucursal o mensajero asignado."""
        if not user_id:
            return False
        if self._ids_equal(order.customerId, user_id) or user_role in ("admin", "manager"):
            return True
        has_access, _ = await access_checker.check_branch_access(
            user_id, str(order.branchId)
        )
        if has_access:
            return True
        if order.deliveryPersonId:
            delivery_person = await self.delivery_repo.get_by_user_id(user_id)
            if delivery_person and self._ids_equal(
                delivery_person.id, order.deliveryPersonId
            ):
                return True
        return False

    async def get_order_tracking(
        self, order_id: str, user_id: str, bypass_authorization: bool = False
    ) -> dict:
        """Get order tracking information.

        bypass_authorization is only for the platform-admin resolver
        (admin_order_tracking, gated by require_role(["admin","manager"]) at
        the GraphQL layer) — it lets an admin view tracking for any order
        regardless of the customer/business/delivery-person ownership check
        below. Never set it from a resolver that hasn't already verified the
        caller's role.
        """
        order = await self.orders_repo.get_by_id(order_id)
        if not order:
            raise ValueError("Pedido no encontrado")

        # Verify access
        if not bypass_authorization and not self._ids_equal(order.customerId, user_id):
            branch = await branches_repo.get_by_id(order.branchId)
            business = await businesses_repo.get_by_id(order.businessId)
            delivery_person = None
            if order.deliveryPersonId:
                delivery_person = await self.delivery_repo.get_by_id(
                    order.deliveryPersonId
                )

            manager_ids = {str(mid) for mid in branch.managerIds}
            is_authorized = (
                self._ids_equal(business.ownerId, user_id)
                or str(user_id) in manager_ids
                or (
                    delivery_person and self._ids_equal(delivery_person.userId, user_id)
                )
            )
            if not is_authorized:
                raise ValueError("No autorizado")

        # Get branch location
        branch = await branches_repo.get_by_id(order.branchId)
        store_location = {
            "longitude": branch.coordinates.coordinates[0],
            "latitude": branch.coordinates.coordinates[1],
        }

        # Get delivery location
        delivery_coords = self._resolve_order_destination_coords(
            order, branch_coords=branch.coordinates.coordinates
        )
        delivery_location = {
            "longitude": delivery_coords[0],
            "latitude": delivery_coords[1],
        }

        # Get delivery person location if assigned
        delivery_person_location = None
        if order.deliveryPersonId:
            delivery_person = await self.delivery_repo.get_by_id(order.deliveryPersonId)
            if delivery_person and delivery_person.currentLocation:
                delivery_person_location = {
                    "longitude": delivery_person.currentLocation.coordinates[0],
                    "latitude": delivery_person.currentLocation.coordinates[1],
                }

        # Calculate distance and ETA
        distance_km = None
        estimated_minutes = None
        if delivery_person_location:
            distance_km = haversine_distance(
                (
                    delivery_person_location["longitude"],
                    delivery_person_location["latitude"],
                ),
                (delivery_location["longitude"], delivery_location["latitude"]),
            )
            # Estimate 25 km/h average speed
            estimated_minutes = int((distance_km / 25) * 60)

        return {
            "order": order,
            "storeLocation": store_location,
            "deliveryLocation": delivery_location,
            "deliveryPersonLocation": delivery_person_location,
            "distanceKm": round(distance_km, 2) if distance_km else None,
            "estimatedMinutes": estimated_minutes,
        }
