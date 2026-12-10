"""Order service with business logic."""

import asyncio
import logging
import uuid
from datetime import datetime, timedelta
from typing import Any, Dict, List, Optional
from zoneinfo import ZoneInfo

from bson import ObjectId

from core.config import settings
from domain.orders import (
    ALLOWED_TRANSITIONS,
    AddressType,
    DeliveryAddress,
    GeoPoint,
    Order,
    OrderActor,
    OrderComment,
    OrderDiscount,
    OrderItem,
    OrderStatus,
    OrderTimeline,
    PaymentStatus,
    PickupAddress,
)
from repositories import (
    branches_repo,
    businesses_repo,
    users_repo,
)
from repositories.orders_repository import (
    DeliveryPersonRepository,
    OrderLocationRepository,
    OrderRepository,
)
from services.access.access_checker import access_checker
from services.orders.utils import (
    calculate_delivery_fee_h3,
    coords_to_h3,
    generate_order_number,
)
from utils.currency import branch_accepts_currency
from utils.dinero import cargo_de_servicio, redondear, sumar, total_pedido


from services.orders.payments import OrderPaymentsMixin
from services.orders.expiry import OrderExpiryMixin
from services.orders.delivery import OrderDeliveryMixin
from services.orders.tracking import OrderTrackingMixin
from services.orders.modifications import OrderModificationsMixin
from repositories.cash_settlement_repository import cash_settlements_repo  # noqa: F401  (los tests parchean sus atributos aquí)
from repositories.payments_attempt_repository import payment_attempts_repo  # noqa: F401
from services.orders.schedule import OrderScheduleMixin
from services.orders.currency import OrderCurrencyMixin
from services.orders.snapshots import OrderSnapshotMixin
from services.orders.notifications import OrderNotificationsMixin
from services.orders.common import (  # noqa: F401  (se reexportan)
    MAX_DELIVERY_CODE_ATTEMPTS,
    MAX_ITEM_QUANTITY,
    MAX_ORDER_COMMENT_CHARS,
    MAX_ORDER_QUANTITY,
    VEHICLE_REQUIRED_MESSAGE,
    OrderValidationError,
)

logger = logging.getLogger(__name__)





class OrderService(
    OrderScheduleMixin,
    OrderCurrencyMixin,
    OrderSnapshotMixin,
    OrderNotificationsMixin,
    OrderPaymentsMixin,
    OrderExpiryMixin,
    OrderDeliveryMixin,
    OrderTrackingMixin,
    OrderModificationsMixin,
):
    """Service for order business logic."""

    STATUS_TIMEOUT_MINUTES: Dict[OrderStatus, int] = {
        OrderStatus.PENDING_ACCEPTANCE: 15,
        OrderStatus.MODIFIED_BY_STORE: 15,
        OrderStatus.REJECTED_BY_STORE: 15,
        OrderStatus.AWAITING_DELIVERY_ACCEPTANCE: 15,
        OrderStatus.PENDING_PAYMENT: 15,
        # Cliente ya dijo que pago: el negocio tiene este plazo para confirmarlo.
        # Al vencer NO se cancela (hay dinero de por medio), se escala a un admin.
        OrderStatus.PAYMENT_IN_PROGRESS: 30,
        OrderStatus.ACCEPTED: 20,
        # Pedidos programados: los plazos de ACCEPTED y PAYMENT_IN_PROGRESS
        # nunca vencen antes de scheduledFor - SCHEDULED_PREPARATION_LEAD_MINUTES
        # (services/orders/utils.py). El resto se cuenta igual que en uno inmediato.
    }
    PRE_PREPARATION_TIMEOUT_STATUSES = set(STATUS_TIMEOUT_MINUTES.keys())
    # Tiempo que se le da al cliente para completar la transferencia desde que
    # pulsa "Pagar" (se suma al plazo de PENDING_PAYMENT, nunca lo acorta).
    PAYMENT_START_GRACE_MINUTES = 15
    # Intentos en los que el cliente ya declaro haber pagado (o el dinero esta
    # en manos del proveedor): nunca se cancelan solos.
    MONEY_CLAIMED_ATTEMPT_STATUSES = {
        "awaiting_business",
        "processing",
        "disputed",
        "completed",
        "refund_requested",
        "refund_processing",
    }
    CASH_PAYMENT_METHODS = {"cash", "efectivo", "cashondelivery", "contrareembolso"}
    NON_CASH_PAYMENT_METHODS = {
        "transfer",
        "transferencia",
        "transfermovil",
        "banktransfer",
        "wallet",
        "stripe",
        "card",
        "tarjeta",
        "gateway",
        "pasarela",
        "qvapay",
        "trondealer",
        "zelle",
        "crypto",
        "deposit",
    }

    def __init__(self):
        self.orders_repo = OrderRepository()
        self.delivery_repo = DeliveryPersonRepository()
        self.locations_repo = OrderLocationRepository()
        self._payment_cash_cache: Dict[str, bool] = {}


    @staticmethod
    def _ids_equal(a, b) -> bool:
        return str(a) == str(b)






















    def _assert_pickup_item_eligible(self, entity: Any, label: str) -> None:
        direct_flags = [
            getattr(entity, "pickupEligible", None),
            getattr(entity, "isPickupEligible", None),
            getattr(entity, "pickupEnabled", None),
            getattr(entity, "isPickupEnabled", None),
            getattr(entity, "pickupAvailable", None),
            getattr(entity, "isPickupAvailable", None),
            getattr(entity, "availableForPickup", None),
        ]
        for flag in direct_flags:
            coerced = self._coerce_bool(flag)
            if coerced is False:
                raise OrderValidationError(
                    f"{label} no es elegible para recogida en tienda",
                    code="ITEM_NOT_PICKUP_ELIGIBLE",
                )

        negative_flags = [
            getattr(entity, "deliveryOnly", None),
            getattr(entity, "requiresDelivery", None),
        ]
        for flag in negative_flags:
            coerced = self._coerce_bool(flag)
            if coerced is True:
                raise OrderValidationError(
                    f"{label} no es elegible para recogida en tienda",
                    code="ITEM_NOT_PICKUP_ELIGIBLE",
                )

    @staticmethod
    def _resolve_order_destination_coords(
        order: Any, branch_coords: Optional[List[float]] = None
    ) -> List[float]:
        if getattr(order, "deliveryMode", None) == "pickup":
            if (
                getattr(order, "pickupAddress", None)
                and order.pickupAddress.coordinates
            ):
                return list(order.pickupAddress.coordinates.coordinates)
            if branch_coords:
                return list(branch_coords)

        if (
            getattr(order, "deliveryAddress", None)
            and order.deliveryAddress.coordinates
        ):
            return list(order.deliveryAddress.coordinates.coordinates)

        if branch_coords:
            return list(branch_coords)

        return [0.0, 0.0]











    async def create_order(
        self,
        customer_id: str,
        branch_id: str,
        items: List[dict],
        delivery_address: Optional[dict],
        payment_method: str,
        payment_intent_id: Optional[str] = None,
        promo_code: Optional[str] = None,
        initial_comment: Optional[str] = None,
        fulfillment_type: Optional[str] = None,
        pickup_branch_id: Optional[str] = None,
        pickup_window_id: Optional[str] = None,
        scheduled_for: Optional[datetime] = None,
    ) -> Order:
        """Create a new order with all validations."""
        if initial_comment and len(initial_comment) > MAX_ORDER_COMMENT_CHARS:
            raise ValueError(f"El comentario no puede pasar de {MAX_ORDER_COMMENT_CHARS} caracteres")
        requested_fulfillment = (fulfillment_type or "DELIVERY").strip().upper()
        if requested_fulfillment not in {"DELIVERY", "PICKUP"}:
            raise OrderValidationError(
                "Tipo de fulfillment inválido",
                code="INVALID_FULFILLMENT_INPUT",
            )
        is_pickup = requested_fulfillment == "PICKUP"

        if promo_code and promo_code.strip():
            # No existe sistema de códigos promocionales: ninguno puede aplicarse, y
            # ignorarlo en silencio haría creer al cliente que tiene descuento.
            raise OrderValidationError(
                "El código promocional no existe o no se puede aplicar",
                code="PROMO_CODE_INVALID",
            )

        if is_pickup:
            if delivery_address is not None:
                raise OrderValidationError(
                    "deliveryAddress debe ser null para pickup",
                    code="INVALID_FULFILLMENT_INPUT",
                )
            if not pickup_branch_id:
                raise OrderValidationError(
                    "pickupBranchId es requerido para pickup",
                    code="INVALID_FULFILLMENT_INPUT",
                )
            if str(pickup_branch_id) != str(branch_id):
                raise OrderValidationError(
                    "pickupBranchId debe ser igual a branchId en esta fase",
                    code="INVALID_FULFILLMENT_INPUT",
                )
        else:
            if not delivery_address:
                raise OrderValidationError(
                    "deliveryAddress es requerido para delivery",
                    code="INVALID_FULFILLMENT_INPUT",
                )

        # 1. Validate branch exists and is active
        branch = await branches_repo.get_by_id(branch_id)
        if not branch:
            raise ValueError("Sucursal no encontrada")
        if not branch.isActive:
            raise ValueError("La sucursal no está activa")
        if branch.catalogOnly:
            raise ValueError("Esta sucursal solo muestra su catálogo y no acepta pedidos")
        if is_pickup and not getattr(branch, "pickupEnabled", False):
            raise OrderValidationError(
                "Esta tienda no tiene recogida en tienda",
                code="PICKUP_NOT_ENABLED",
            )
        if getattr(branch, "acceptingOrders", True) is False:
            raise OrderValidationError(
                "La sucursal pausó temporalmente la recepción de pedidos. Inténtalo más tarde.",
                code="BRANCH_NOT_ACCEPTING_ORDERS",
            )

        # Validate business is approved
        from repositories import businesses_repo
        business = await businesses_repo.get_by_id(str(branch.businessId))
        if not business or business.approvalStatus != "approved":
            raise OrderValidationError(
                "Este negocio no está disponible para recibir pedidos",
                code="BUSINESS_NOT_APPROVED",
            )
        if not items:
            raise ValueError("El pedido debe incluir al menos un ítem")

        day_names = ["lunes", "martes", "miercoles", "jueves", "viernes", "sabado", "domingo"]

        if scheduled_for is not None:
            # Validate scheduled time
            branch_now = self._get_branch_local_now()
            try:
                scheduled_local = scheduled_for.astimezone(ZoneInfo("America/Havana"))
            except Exception:
                scheduled_local = scheduled_for

            if scheduled_local <= branch_now:
                raise OrderValidationError(
                    "La hora programada debe ser en el futuro",
                    code="INVALID_SCHEDULED_TIME",
                )

            today_date = branch_now.date()
            tomorrow_date = today_date + timedelta(days=1)
            scheduled_date = scheduled_local.date()
            if scheduled_date not in {today_date, tomorrow_date}:
                raise OrderValidationError(
                    "Solo se pueden programar pedidos para hoy o mañana",
                    code="INVALID_SCHEDULED_TIME",
                )

            if not self._is_branch_open_at(branch.schedule, scheduled_local):
                target_schedule = self._format_schedule_for_day(
                    branch.schedule,
                    scheduled_local.weekday(),
                    local_date=scheduled_local.date(),
                    include_undated=False,
                )
                raise OrderValidationError(
                    f"La sucursal no está abierta a las {scheduled_local.strftime('%H:%M')} "
                    f"({day_names[scheduled_local.weekday()]}). "
                    f"Horario: {target_schedule}",
                    code="BRANCH_CLOSED_AT_SCHEDULED_TIME",
                )
        else:
            if not is_pickup:
                branch_now = self._get_branch_local_now()
                if not self._is_branch_open_now(branch.schedule, branch_now):
                    day_index = branch_now.weekday()
                    today_schedule = self._format_schedule_for_day(
                        branch.schedule, day_index, local_date=branch_now.date()
                    )
                    raise ValueError(
                        "La sucursal esta cerrada en este momento "
                        f"({day_names[day_index]} {branch_now.strftime('%H:%M')}). "
                        f"Horario de hoy: {today_schedule}"
                    )

        # 2. Get business
        business = await businesses_repo.get_by_id(branch.businessId)
        if not business:
            raise ValueError("Negocio no encontrado")

        if is_pickup and scheduled_for is None:
            if not self._is_branch_open_for_pickup(getattr(branch, "schedule", None)):
                raise OrderValidationError(
                    "La sucursal está cerrada para pickup",
                    code="BRANCH_CLOSED_FOR_PICKUP",
                )

        # 2.5. Resolve payment method and monetary context
        (
            payment_method_code,
            payment_method_currency,
            payment_method_doc,
        ) = await self._resolve_payment_method(payment_method)

        # Every branch decides independently which currencies it accepts
        # (CUP-only, USD-only, or both with its own manual exchange rate) and
        # which catalog payment methods it actually offers, so a method that
        # is valid globally can still be invalid for this specific branch.
        if payment_method_doc:
            if not branch_accepts_currency(
                getattr(branch, "acceptedCurrency", None), payment_method_doc.currency
            ):
                raise OrderValidationError(
                    f"La sucursal no acepta pagos en {payment_method_doc.currency}",
                    code="PAYMENT_METHOD_CURRENCY_NOT_ACCEPTED",
                )

            configured_method_ids = {
                str(pm_id) for pm_id in (getattr(branch, "paymentMethodIds", None) or [])
            }
            if (
                configured_method_ids
                and str(payment_method_doc.id) not in configured_method_ids
            ):
                raise OrderValidationError(
                    "La sucursal no tiene habilitado este método de pago",
                    code="PAYMENT_METHOD_NOT_AVAILABLE",
                )

        # Un método "dormido" (wallet, stripe, qvapay...) no se puede cobrar: se rechaza aquí
        # y no tras crear el pedido en pending_payment. Las tiendas demo siguen su camino.
        if not getattr(branch, "isDemoStore", False) and not self._payment_method_enabled(
            payment_method_code, payment_method_doc
        ):
            raise OrderValidationError(
                "Este método de pago no está disponible por ahora",
                code="PAYMENT_METHOD_NOT_AVAILABLE",
            )

        order_currency = self._resolve_order_currency(branch, payment_method_currency)
        exchange_rate = self._resolve_exchange_rate(branch)

        if is_pickup and payment_method_doc:
            payment_pickup_enabled = self._coerce_bool(
                getattr(payment_method_doc, "pickupEnabled", None)
            )
            payment_delivery_only = self._coerce_bool(
                getattr(payment_method_doc, "deliveryOnly", None)
            )
            if payment_pickup_enabled is False or payment_delivery_only is True:
                raise OrderValidationError(
                    "Método de pago no permitido para pickup",
                    code="FULFILLMENT_PAYMENT_METHOD_NOT_ALLOWED",
                )

        # 3. Validate and snapshot items in order currency
        self._assert_order_quantity_limit(items)
        order_items: List[OrderItem] = []
        line_subtotals: List[float] = []

        for item in items:
            try:
                order_item, line_subtotal = await self._build_order_item_snapshot(
                    item=item,
                    branch_id=branch_id,
                    order_currency=order_currency,
                    exchange_rate=exchange_rate,
                    fulfillment_type=requested_fulfillment,
                )
            except OrderValidationError:
                raise
            except ValueError as e:
                if is_pickup:
                    message = str(e)
                    message_lc = message.lower()
                    code = "ITEM_NOT_PICKUP_ELIGIBLE"
                    if "no disponible" in message_lc:
                        code = "PICKUP_STOCK_UNAVAILABLE"
                    raise OrderValidationError(message, code=code)
                raise
            order_items.append(order_item)
            line_subtotals.append(line_subtotal)

        subtotal = sumar(line_subtotals)

        # 4. Calculate delivery fee using H3 zones (zone config in CUP)
        branch_coords = (
            branch.coordinates.coordinates[0],
            branch.coordinates.coordinates[1],
        )
        if is_pickup:
            delivery_fee = 0.0
            delivery_zone_id = None
            delivery_mode = "pickup"
        else:
            delivery_coords = (
                delivery_address["longitude"],
                delivery_address["latitude"],
            )

            subtotal_for_zone = subtotal
            if order_currency != "CUP":
                subtotal_for_zone = self._convert_amount(
                    amount=subtotal,
                    from_currency=order_currency,
                    to_currency="CUP",
                    exchange_rate=exchange_rate,
                )

            delivery_fee_cup, delivery_zone_id = await calculate_delivery_fee_h3(
                branch_coords,
                delivery_coords,
                subtotal_for_zone,
            )

            if order_currency == "CUP":
                delivery_fee = delivery_fee_cup
            else:
                delivery_fee = self._convert_amount(
                    amount=delivery_fee_cup,
                    from_currency="CUP",
                    to_currency=order_currency,
                    exchange_rate=exchange_rate,
                )

            delivery_fee = redondear(delivery_fee)
            delivery_mode = "app"

        # H3 index of branch for efficient geo queries by delivery persons
        branch_h3 = coords_to_h3(branch_coords[1], branch_coords[0])

        # 5. Apply discounts
        discounts: List[OrderDiscount] = []

        # Premium discount (example - 10% off)
        # TODO: Check if user has premium subscription

        total_discounts = sumar(d.amount for d in discounts)
        service_charge = cargo_de_servicio(subtotal, settings.service_fee_rate)
        total = total_pedido(subtotal, delivery_fee, service_charge, total_discounts)

        # 6. Payment status starts as PENDING for all methods.
        # For stripe, the PaymentIntent is created later via initiatePayment()
        # once the order reaches PENDING_PAYMENT status (after business + delivery accept).
        payment_status = PaymentStatus.PENDING

        # 7. Create order
        now = datetime.utcnow()
        order_id = str(ObjectId())
        order_number = await generate_order_number(
            branch_code=branch.code or "suc",
            branch_id=str(branch.id),
        )

        if is_pickup:
            # Legacy fallback: keep deliveryAddress non-null for old tracking clients.
            delivery_addr = DeliveryAddress(
                street=branch.address or "Recogida en tienda",
                city=None,
                reference="pickup",
                coordinates=GeoPoint(
                    type="Point",
                    coordinates=list(branch.coordinates.coordinates),
                ),
                addressType=AddressType.OTHER,
                buildingName=None,
                floor=None,
                apartment=None,
                deliveryInstructions=None,
            )
        else:
            delivery_addr = DeliveryAddress(
                street=delivery_address["street"],
                city=delivery_address.get("city"),
                reference=delivery_address.get("reference"),
                coordinates=GeoPoint(
                    type="Point",
                    coordinates=[
                        delivery_address["longitude"],
                        delivery_address["latitude"],
                    ],
                ),
                # Delivery instruction fields (Uber Eats / Glovo style)
                addressType=AddressType(delivery_address.get("addressType", "house")),
                buildingName=delivery_address.get("buildingName"),
                floor=delivery_address.get("floor"),
                apartment=delivery_address.get("apartment"),
                deliveryInstructions=delivery_address.get("deliveryInstructions"),
            )

        pickup_addr = PickupAddress(
            street=branch.address,
            coordinates=GeoPoint(
                type="Point",
                coordinates=list(branch.coordinates.coordinates),
            ),
        )

        timeline = [
            OrderTimeline(
                status=OrderStatus.PENDING_ACCEPTANCE,
                timestamp=now,
                message="Pedido creado, esperando confirmación de la tienda",
                actor=OrderActor.SYSTEM,
            )
        ]

        comments = []
        if initial_comment:
            comments.append(
                OrderComment(
                    id=str(uuid.uuid4()),
                    author=OrderActor.CUSTOMER,
                    message=initial_comment,
                    timestamp=now,
                )
            )

        order = Order(
            _id=order_id,
            orderNumber=order_number,
            customerId=customer_id,
            branchId=branch_id,
            businessId=business.id,
            items=order_items,
            subtotal=subtotal,
            deliveryFee=delivery_fee,
            serviceCharge=service_charge,
            deliveryMode=delivery_mode,
            deliveryZoneId=delivery_zone_id,
            branchH3=branch_h3,
            discounts=discounts,
            total=total,
            currency=order_currency,
            exchangeRate=exchange_rate,
            status=OrderStatus.PENDING_ACCEPTANCE,
            deliveryAddress=delivery_addr,
            pickupAddress=pickup_addr,
            timeline=timeline,
            comments=comments,
            paymentMethod=payment_method_code,
            paymentStatus=payment_status,
            paymentId=payment_intent_id,
            deadlineAt=self._next_deadline_for_status(
                OrderStatus.PENDING_ACCEPTANCE, now
            ),
            scheduledFor=scheduled_for,
            resubmissionCount=0,
            createdAt=now,
            updatedAt=now,
            lastStatusAt=now,
        )

        created_order = await self.orders_repo.create(order)

        # 7.5. Tiempo real para la app de negocios (newBranchOrder)
        await self._publish_branch_order_event(created_order, is_new=True)

        # 8. Send push notification to branch managers/owner
        await self._send_new_order_notification_to_business(
            created_order, branch, business
        )

        # 9. Demo mode: auto-progress order if placed at the demo store
        if getattr(branch, "isDemoStore", False):
            order_id_str = str(created_order.id)
            asyncio.create_task(
                self._demo_auto_progress(
                    order_id=order_id_str,
                    payment_method_code=payment_method_code,
                    is_pickup=is_pickup,
                )
            )

        return created_order

    # ------------------------------------------------------------------
    # DEMO MODE  (App Store review account)
    # ------------------------------------------------------------------

    async def _demo_auto_progress(
        self, order_id: str, payment_method_code: str, is_pickup: bool
    ) -> None:
        """Auto-progress a demo-store order through all statuses so Apple's
        reviewer can experience the full flow without any manual store action.

        Timeline (approximate):
          +4 s  → store accepts (PENDING_ACCEPTANCE → next)
          +4 s  → delivery person assigned if delivery mode
          +6 s  → ACCEPTED (payment auto-completed for Stripe)
          +6 s  → PREPARING
          +8 s  → READY_FOR_PICKUP  (pickup) / ON_THE_WAY (delivery)
        """
        try:
            # --- Step 1: store auto-accepts after a realistic pause ---
            await asyncio.sleep(4)

            order = await self.orders_repo.get_by_id(order_id)
            if not order or order.status != OrderStatus.PENDING_ACCEPTANCE:
                return

            is_cash = payment_method_code.lower() in self.CASH_PAYMENT_METHODS

            if is_pickup:
                # pickup + cash → ACCEPTED directly (standard iOS flow)
                # pickup + stripe → PENDING_PAYMENT (iOS will call initiatePayment)
                next_status = (
                    OrderStatus.ACCEPTED if is_cash else OrderStatus.PENDING_PAYMENT
                )
            else:
                # delivery → always AWAITING_DELIVERY_ACCEPTANCE first
                next_status = OrderStatus.AWAITING_DELIVERY_ACCEPTANCE

            await self.update_status(
                order_id,
                next_status,
                OrderActor.SYSTEM,
                "[Demo] Pedido aceptado automáticamente por la tienda",
                extra_fields={"estimatedMinutes": 10},
            )

            # --- Step 2: for delivery, auto-assign a courier ---
            if not is_pickup:
                await asyncio.sleep(4)
                order = await self.orders_repo.get_by_id(order_id)
                if not order or order.status != OrderStatus.AWAITING_DELIVERY_ACCEPTANCE:
                    return

                # cash delivery → ACCEPTED; stripe delivery → PENDING_PAYMENT
                courier_next = (
                    OrderStatus.ACCEPTED if is_cash else OrderStatus.PENDING_PAYMENT
                )
                await self.update_status(
                    order_id,
                    courier_next,
                    OrderActor.SYSTEM,
                    "[Demo] Mensajero asignado automáticamente",
                )

            # --- Step 3: for Stripe, auto-complete payment so no card entry needed ---
            if not is_cash:
                await asyncio.sleep(3)
                order = await self.orders_repo.get_by_id(order_id)
                if not order or order.status != OrderStatus.PENDING_PAYMENT:
                    return

                from clients.mongodb_client import get_database
                db = get_database()
                try:
                    oid = ObjectId(order_id)
                except Exception:
                    oid = order_id

                await db.orders.update_one(
                    {"_id": oid, "status": "pending_payment"},
                    {
                        "$set": {
                            "paymentStatus": "completed",
                            "paidAt": datetime.utcnow(),
                            "status": "accepted",
                            "updatedAt": datetime.utcnow(),
                        }
                    },
                )
                # Refresh local var so the rest of the flow continues correctly
                order = await self.orders_repo.get_by_id(order_id)
                if not order or order.status != OrderStatus.ACCEPTED:
                    return

            # --- Step 4: move through PREPARING ---
            await asyncio.sleep(6)
            order = await self.orders_repo.get_by_id(order_id)
            if not order or order.status != OrderStatus.ACCEPTED:
                return

            await self.update_status(
                order_id,
                OrderStatus.PREPARING,
                OrderActor.SYSTEM,
                "[Demo] Preparando tu pedido",
                force=True,  # bypass payment check since we already completed it
            )

            # --- Step 5: final status (READY_FOR_PICKUP or ON_THE_WAY) ---
            await asyncio.sleep(8)
            order = await self.orders_repo.get_by_id(order_id)
            if not order or order.status != OrderStatus.PREPARING:
                return

            final_status = (
                OrderStatus.READY_FOR_PICKUP if is_pickup else OrderStatus.ON_THE_WAY
            )
            await self.update_status(
                order_id,
                final_status,
                OrderActor.SYSTEM,
                "[Demo] Pedido listo" if is_pickup else "[Demo] Pedido en camino",
            )

        except Exception as exc:  # noqa: BLE001
            # Never let background task crash silently
            import logging
            logging.getLogger(__name__).warning(
                "[Demo] Auto-progress failed for order %s: %s", order_id, exc
            )

    def _validate_transition(
        self, current_status: OrderStatus, new_status: OrderStatus
    ) -> bool:
        """Validate if status transition is allowed."""
        allowed = ALLOWED_TRANSITIONS.get(current_status.value, [])
        return new_status.value in allowed

    async def update_status(
        self,
        order_id: str,
        new_status: OrderStatus,
        actor: OrderActor,
        message: Optional[str] = None,
        force: bool = False,
        extra_fields: Optional[Dict[str, Any]] = None,
        expected_status: Optional[OrderStatus] = None,
        require_expired_deadline: bool = False,
        released_by_delivery_person_id: Optional[str] = None,
        expected_delivery_person_id: Optional[str] = None,
    ) -> Order:
        """Update order status with validation.

        `expected_delivery_person_id`: acciones de mensajero (recoger, entregar). La
        escritura exige en el propio update que siga siendo el asignado; si lo
        desasignaron o reasignaron tras leer el pedido, no pasa.

        `expected_status`: el llamador decidio en base a ese estado (p. ej. el
        worker de timeouts). Si el pedido ya cambio, no se escribe: antes el
        worker releia el pedido y cancelaba el estado NUEVO (un pedido recien
        aceptado, o con el pago recien enviado).

        `released_by_delivery_person_id`: el chofer que acaba de soltar el
        pedido (reject_order_for_payment). Cuando llega aqui el pedido ya no
        lo tiene asignado, asi que hay que decirlo para no ofrecerselo otra vez
        en la push de "nuevo pedido disponible".
        """
        order = await self.orders_repo.get_by_id(order_id)
        if not order:
            raise ValueError("Pedido no encontrado")
        if expected_status is not None and order.status != expected_status:
            raise ValueError(
                "El pedido cambio de estado mientras se procesaba. "
                "Actualiza e intenta de nuevo."
            )

        now = datetime.utcnow()

        if not force:
            pickup_direct_accept = (
                getattr(order, "deliveryMode", None) == "pickup"
                and order.status == OrderStatus.PENDING_ACCEPTANCE
                and new_status in {OrderStatus.PENDING_PAYMENT, OrderStatus.ACCEPTED}
            )
            if not pickup_direct_accept and not self._validate_transition(
                order.status, new_status
            ):
                raise ValueError(
                    f"Transicion de estado no permitida: {order.status.value} -> {new_status.value}"
                )

        # Payment is mandatory before PREPARING for non-cash methods.
        if (
            new_status == OrderStatus.PREPARING
            and not await self._is_cash_payment_method(order.paymentMethod)
            and order.paymentStatus != PaymentStatus.COMPLETED
        ):
            raise ValueError(
                "El pedido debe estar pagado antes de prepararse. "
                "El cliente debe completar el pago primero."
            )

        if not message:
            messages = {
                OrderStatus.AWAITING_DELIVERY_ACCEPTANCE: "Pedido aceptado por tienda, esperando mensajero",
                OrderStatus.ACCEPTED: "Pedido aceptado por la tienda",
                OrderStatus.PENDING_PAYMENT: "Mensajero confirmado. Pedido listo para pagar",
                OrderStatus.PREPARING: "Tu pedido esta siendo preparado",
                OrderStatus.READY_FOR_PICKUP: "Pedido listo para recoger",
                OrderStatus.ON_THE_WAY: "Tu pedido esta en camino",
                OrderStatus.DELIVERED: "Pedido entregado",
                OrderStatus.CANCELLED: "Pedido cancelado",
                OrderStatus.MODIFIED_BY_STORE: "La tienda ha modificado tu pedido",
                OrderStatus.REJECTED_BY_STORE: "La tienda rechazo tu pedido",
                OrderStatus.PENDING_ACCEPTANCE: "Pedido reenviado, esperando respuesta de la tienda",
            }
            message = messages.get(
                new_status, f"Estado actualizado a {new_status.value}"
            )

        extra_set_fields: Dict[str, Any] = {
            "deadlineAt": self._next_deadline_for_status(
                new_status, now, getattr(order, "scheduledFor", None)
            )
        }
        if new_status == OrderStatus.CANCELLED and order.paymentStatus not in {
            PaymentStatus.COMPLETED
        }:
            extra_set_fields["paymentStatus"] = PaymentStatus.CANCELLED.value
        if extra_fields:
            extra_set_fields.update(extra_fields)
        if new_status in {OrderStatus.ON_THE_WAY, OrderStatus.READY_FOR_PICKUP} and not order.deliveryVerificationCode:
            extra_set_fields["deliveryVerificationCode"] = (
                self._generate_delivery_verification_code()
            )
            extra_set_fields["deliveryCodeGeneratedAt"] = now
            extra_set_fields["deliveryCodeAttempts"] = 0
        if new_status == OrderStatus.DELIVERED:
            extra_set_fields["deliveryCodeVerifiedAt"] = now

        timeline_entry = OrderTimeline(
            status=new_status,
            timestamp=now,
            message=message,
            actor=actor,
        )

        updated_order = await self.orders_repo.update_status(
            order_id,
            new_status,
            timeline_entry,
            extra_set_fields=extra_set_fields,
            expected_status=order.status,
            require_expired_deadline=require_expired_deadline,
            expected_delivery_person_id=expected_delivery_person_id,
        )

        if not updated_order:
            raise ValueError(
                "El pedido cambio de estado mientras se procesaba. "
                "Actualiza e intenta de nuevo."
            )

        if new_status == OrderStatus.CANCELLED:
            updated_order = await self._settle_payments_on_cancel(updated_order)

        # Count customer delivered orders exactly once per order.
        if new_status == OrderStatus.DELIVERED:
            customer_id = await self.orders_repo.mark_delivered_counted_for_customer(
                order_id
            )
            if customer_id:
                await users_repo.increment_delivered_orders_count(customer_id)

        # When an order is cancelled or delivered, free the delivery person so
        # they can accept the next order. Covers auto-cancel by the scheduler,
        # manual cancel by customer/admin, and normal delivery completion.
        if new_status in {OrderStatus.CANCELLED, OrderStatus.DELIVERED}:
            if order.deliveryPersonId:
                await self.delivery_repo.complete_delivery(str(order.deliveryPersonId))

        # Emit tracking event for real-time subscription (y pushes a cliente y negocio)
        await self._emit_tracking_event(updated_order)
        # Y a la app de choferes: al asignado, o "nuevo pedido" a los que estén en línea.
        await self._notify_couriers(
            order,
            updated_order,
            actor,
            released_by_delivery_person_id=released_by_delivery_person_id,
        )

        return updated_order









    async def accept_order(
        self,
        order_id: str,
        estimated_minutes: int,
        user_id: str,
        delivery_fee_override: Optional[float] = None,
    ) -> Order:
        """Accept an order (business action).

        Args:
            order_id: The order ID to accept.
            estimated_minutes: Estimated delivery time in minutes.
            user_id: The user performing the action.
            delivery_fee_override: Optional delivery fee set manually by the branch.
                When provided, the order's deliveryMode is set to "branch" and
                the total is recalculated with the new fee.
        """
        order = await self.orders_repo.get_by_id(order_id)
        if not order:
            raise ValueError("Pedido no encontrado")

        # Verify user has access to the branch
        has_access, error_msg = await access_checker.check_branch_access(
            user_id, order.branchId
        )
        if not has_access:
            raise ValueError(error_msg or "No autorizado para aceptar este pedido")

        # Validar el estado ANTES de tocar montos: antes el override de envio se
        # escribia aunque la transicion fallara despues (o sobre un pedido que el
        # cliente ya estaba pagando).
        if order.status != OrderStatus.PENDING_ACCEPTANCE:
            raise ValueError(
                "El pedido ya no esta pendiente de aceptacion "
                f"(estado actual: {order.status.value})"
            )

        # If branch sets its own delivery fee, update it before accepting
        if delivery_fee_override is not None:
            if order.deliveryMode == "pickup":
                raise ValueError("Un pedido de recogida en tienda no lleva envio")
            if delivery_fee_override < 0:
                raise ValueError("El precio de envio no puede ser negativo")
            # Tope: el triple del envío calculado o el subtotal, lo que sea mayor (antes
            # el negocio podía poner 99 999 sin que el cliente lo confirmara)
            tope = max((order.deliveryFee or 0) * 3, order.subtotal or 0)
            if tope > 0 and delivery_fee_override > tope:
                raise ValueError(
                    f"El envío no puede pasar de {tope:.2f}: revísalo o habla con el cliente"
                )
            total_discounts = sumar(d.amount for d in order.discounts)
            new_total = total_pedido(
                order.subtotal, delivery_fee_override, order.serviceCharge, total_discounts
            )
            await self.orders_repo.update_delivery_fee(
                order_id, delivery_fee_override, new_total, delivery_mode="branch"
            )
            # Envío más caro que el calculado: el cliente tiene que ver y aceptar el total nuevo
            # antes de seguir (M4). El pedido queda «modificado por la tienda», el estado que
            # las apps ya muestran con aceptar (reenviar) o rechazar; al reenviarlo, la tienda
            # lo acepta de nuevo con ese envío y ya no se vuelve a pedir confirmación.
            if redondear(delivery_fee_override) > redondear(order.deliveryFee or 0):
                moneda = order.currency or ""
                return await self.update_status(
                    order_id,
                    OrderStatus.MODIFIED_BY_STORE,
                    OrderActor.BUSINESS,
                    f"La tienda cambió el envío de {redondear(order.deliveryFee or 0):.2f} a "
                    f"{redondear(delivery_fee_override):.2f} {moneda}. Nuevo total: "
                    f"{new_total:.2f} {moneda}. Acéptalo para seguir o cancela el pedido.".strip(),
                )

        if order.deliveryMode == "pickup":
            next_status = (
                OrderStatus.ACCEPTED
                if await self._is_cash_payment_method(order.paymentMethod)
                else OrderStatus.PENDING_PAYMENT
            )
            message = f"Pedido aceptado para pickup. Tiempo estimado: {estimated_minutes} minutos"
        else:
            next_status = OrderStatus.AWAITING_DELIVERY_ACCEPTANCE
            message = (
                "Pedido aceptado por tienda. Esperando mensajero. "
                f"Tiempo estimado: {estimated_minutes} minutos"
            )

        return await self.update_status(
            order_id,
            next_status,
            OrderActor.BUSINESS,
            message,
            extra_fields={"estimatedMinutes": estimated_minutes},
        )

    async def reject_order(self, order_id: str, reason: str, user_id: str) -> Order:
        """Reject an order (business action)."""
        order = await self.orders_repo.get_by_id(order_id)
        if not order:
            raise ValueError("Pedido no encontrado")

        # Verify user has access to the branch
        has_access, error_msg = await access_checker.check_branch_access(
            user_id, order.branchId
        )
        if not has_access:
            raise ValueError(error_msg or "No autorizado para rechazar este pedido")

        payment_reason = await self._payment_started_reason(order)
        if payment_reason:
            raise ValueError(
                f"No se puede rechazar: {payment_reason}. "
                "Comunicate con el cliente por el chat del pedido."
            )

        return await self.update_status(
            order_id,
            OrderStatus.REJECTED_BY_STORE,
            OrderActor.BUSINESS,
            f"Pedido rechazado: {reason}",
        )





    async def cancel_order(
        self, order_id: str, user_id: str, reason: Optional[str] = None
    ) -> Order:
        """Cancel an order (customer action)."""
        order = await self.orders_repo.get_by_id(order_id)
        if not order:
            raise ValueError("Pedido no encontrado")

        if not self._ids_equal(order.customerId, user_id):
            raise ValueError("No autorizado")

        # El cliente puede abandonar el pedido mientras no haya dinero de por
        # medio (antes solo en MODIFIED/REJECTED, aunque la app mostraba el boton
        # "Cancelar" tambien esperando a la tienda o al pago y siempre fallaba).
        cancellable_statuses = [
            OrderStatus.PENDING_ACCEPTANCE,
            OrderStatus.AWAITING_DELIVERY_ACCEPTANCE,
            OrderStatus.PENDING_PAYMENT,
            OrderStatus.MODIFIED_BY_STORE,
            OrderStatus.REJECTED_BY_STORE,
        ]
        if order.status not in cancellable_statuses:
            raise ValueError("No se puede cancelar el pedido en este estado")

        money_reason = await self._money_claimed_reason(order)
        if money_reason:
            raise ValueError(
                f"No se puede cancelar: {money_reason}. "
                "Escribe al negocio por el chat del pedido."
            )

        message = "Pedido cancelado por el cliente"
        if reason:
            message += f": {reason}"

        return await self.update_status(
            order_id, OrderStatus.CANCELLED, OrderActor.CUSTOMER, message
        )


    async def accept_order_for_payment(self, order_id: str, user_id: str) -> Order:
        """Delivery person accepts order before payment is enabled."""
        print(f"[COURIER] accept_order_for_payment order={order_id} user={user_id}")
        order = await self.orders_repo.get_by_id(order_id)
        if not order:
            raise ValueError("Pedido no encontrado")

        print(f"[COURIER] order status={order.status.value} deliveryPersonId={order.deliveryPersonId}")

        # Resolve delivery person first so we can do idempotency checks.
        delivery_person = await self._require_delivery_person(user_id)
        print(f"[COURIER] delivery_person id={delivery_person.id}")

        # Idempotency: if this courier already accepted this order (i.e. a previous
        # request succeeded on the backend but the response was lost in transit),
        # just return the current order state instead of erroring.
        already_mine = bool(order.deliveryPersonId) and self._ids_equal(
            order.deliveryPersonId, delivery_person.id
        )
        # Ya asignado a este mensajero y con la transición hecha: devolver el pedido.
        # Si sigue en AWAITING_DELIVERY_ACCEPTANCE lo asignó un admin a mano: su aceptación
        # debe completar la misma transición que una aceptación normal.
        if already_mine and order.status != OrderStatus.AWAITING_DELIVERY_ACCEPTANCE:
            print(f"[COURIER] accept_order_for_payment idempotent — already accepted, status={order.status.value}")
            return order

        if not delivery_person.vehicleType:
            raise ValueError(VEHICLE_REQUIRED_MESSAGE)

        if not already_mine:
            if order.status != OrderStatus.AWAITING_DELIVERY_ACCEPTANCE:
                raise ValueError("El pedido no está esperando confirmación del mensajero")

            if order.deliveryPersonId:
                raise ValueError("El pedido ya fue tomado por otro mensajero")

            # Una entrega a la vez: AppMensajeros trabaja con un solo pedido en curso
            # (myCurrentDelivery) y accept_delivery ya lo exigía. Se mira el estado real
            # de los pedidos, no delivery_person.currentOrderId, que puede quedarse viejo.
            current = await self.orders_repo.get_current_delivery(delivery_person.id)
            if current and not self._ids_equal(current.id, order_id):
                raise ValueError("Ya tienes un pedido en curso")

            reserved_order = await self.orders_repo.set_delivery_person(
                order_id, delivery_person.id
            )
            if not reserved_order:
                # Could be a race between two couriers. Reload and check who won.
                order_check = await self.orders_repo.get_by_id(order_id)
                if order_check and order_check.deliveryPersonId and self._ids_equal(
                    order_check.deliveryPersonId, delivery_person.id
                ):
                    print(f"[COURIER] set_delivery_person race — we won on a previous tick, continuing")
                    reserved_order = order_check
                else:
                    raise ValueError("El pedido ya fue tomado por otro mensajero")

        await self.delivery_repo.assign_order(delivery_person.id, order_id)

        is_cash = await self._is_cash_payment_method(order.paymentMethod)
        print(f"[COURIER] paymentMethod={order.paymentMethod} is_cash={is_cash}")
        if is_cash:
            next_status = OrderStatus.ACCEPTED
            next_message = "Mensajero asignado. Pago en efectivo, el negocio puede iniciar elaboracion"
        else:
            next_status = OrderStatus.PENDING_PAYMENT
            next_message = "Mensajero asignado. Esperando pago del cliente"

        print(f"[COURIER] transitioning to next_status={next_status.value}")
        try:
            result = await self.update_status(
                order_id,
                next_status,
                OrderActor.DELIVERY,
                next_message,
            )
        except ValueError:
            # Doble toque del mismo mensajero: la otra petición ya hizo la transición.
            # Se devuelve el pedido en vez de "accepted -> accepted".
            current_order = await self.orders_repo.get_by_id(order_id)
            if (
                current_order
                and current_order.status == next_status
                and self._ids_equal(current_order.deliveryPersonId, delivery_person.id)
            ):
                return current_order
            raise
        print(f"[COURIER] accept_order_for_payment done — final status={result.status.value} deliveryPersonId={result.deliveryPersonId}")
        return result

    async def reject_order_for_payment(self, order_id: str, user_id: str) -> Order:
        """Delivery person rejects/relinquishes a pre-payment accepted order."""
        order = await self.orders_repo.get_by_id(order_id)
        if not order:
            raise ValueError("Pedido no encontrado")

        if order.status != OrderStatus.PENDING_PAYMENT:
            raise ValueError("El pedido no está en estado pendiente de pago")

        delivery_person = await self.delivery_repo.get_by_user_id(user_id)
        if not delivery_person:
            raise ValueError("No eres un repartidor registrado")

        if not order.deliveryPersonId or not self._ids_equal(
            order.deliveryPersonId, delivery_person.id
        ):
            raise ValueError("No autorizado para rechazar este pedido")

        # Si el cliente ya esta pagando, soltar el pedido lo devuelve a "esperando
        # mensajero" con la transferencia en el aire: termina cancelado o
        # pidiendo un segundo pago.
        payment_reason = await self._payment_started_reason(order)
        if payment_reason:
            raise ValueError(f"No puedes soltar este pedido: {payment_reason}")

        cleared_order = await self.orders_repo.clear_delivery_person(
            order_id, expected_delivery_person_id=str(delivery_person.id)
        )
        if not cleared_order:
            raise ValueError("No se pudo liberar el pedido")
        await self._release_courier_tracking(order_id, str(delivery_person.id))

        return await self.update_status(
            order_id,
            OrderStatus.AWAITING_DELIVERY_ACCEPTANCE,
            OrderActor.DELIVERY,
            "Mensajero rechazó el pedido. Esperando otro mensajero",
            # clear_delivery_person ya lo quitó del pedido: sin esto la push de
            # "nuevo pedido disponible" le ofrecería el que acaba de soltar.
            released_by_delivery_person_id=str(delivery_person.id),
        )












    async def add_comment(self, order_id: str, user_id: str, message: str) -> Order:
        """Add a comment to an order."""
        message = (message or "").strip()
        if not message:
            raise ValueError("El comentario está vacío")
        if len(message) > MAX_ORDER_COMMENT_CHARS:
            raise ValueError(f"El comentario no puede pasar de {MAX_ORDER_COMMENT_CHARS} caracteres")
        order = await self.orders_repo.get_by_id(order_id)
        if not order:
            raise ValueError("Pedido no encontrado")

        # Determine actor
        if self._ids_equal(order.customerId, user_id):
            actor = OrderActor.CUSTOMER
        else:
            branch = await branches_repo.get_by_id(order.branchId)
            business = await businesses_repo.get_by_id(order.businessId)
            manager_ids = {str(mid) for mid in branch.managerIds}
            if (
                self._ids_equal(business.ownerId, user_id)
                or str(user_id) in manager_ids
            ):
                actor = OrderActor.BUSINESS
            else:
                raise ValueError("No autorizado para comentar en este pedido")

        comment = OrderComment(
            id=str(uuid.uuid4()),
            author=actor,
            message=message,
            timestamp=datetime.utcnow(),
        )

        updated_order = await self.orders_repo.add_comment(order_id, comment)
        if not updated_order:
            raise ValueError("Error al agregar comentario")

        return updated_order

    async def rate_order(
        self, order_id: str, user_id: str, rating: int, comment: Optional[str] = None
    ) -> Order:
        """Rate a delivered order."""
        if rating < 1 or rating > 5:
            raise ValueError("La calificacion debe ser entre 1 y 5")

        order = await self.orders_repo.get_by_id(order_id)
        if not order:
            raise ValueError("Pedido no encontrado")

        if not self._ids_equal(order.customerId, user_id):
            raise ValueError("No autorizado")

        if order.status != OrderStatus.DELIVERED:
            raise ValueError("Solo se pueden calificar pedidos entregados")

        if order.rating:
            raise ValueError("El pedido ya fue calificado")

        # Update order rating
        updated_order = await self.orders_repo.add_rating(order_id, rating, comment)

        # Update delivery person rating if applicable
        if order.deliveryPersonId:
            await self.delivery_repo.update_rating(order.deliveryPersonId, rating)

        return updated_order










order_service = OrderService()
