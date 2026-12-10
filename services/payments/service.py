"""Payment service for handling payment processing logic."""

# DESACTIVADO-STRIPE: import asyncio (solo lo usaba la cancelación del PaymentIntent)
import logging
from datetime import datetime, timedelta
from typing import Any, Dict, Optional, Tuple

# DESACTIVADO-STRIPE: import stripe
from bson import ObjectId

from clients.mongodb_client import get_database
from domain.payments import PaymentAttempt, PaymentAttemptStatus
from repositories import (
    businesses_repo,
    users_repo,
)
from repositories.payments_attempt_repository import (
    REUSABLE_ATTEMPT_STATUSES as _REUSABLE_ATTEMPT_STATUSES,
    PaymentAttemptRepository,
)
from services.access.access_checker import access_checker
from services.payments import support as payments_support
from services.payments.enabled_methods import ENABLED_PAYMENT_METHOD_TYPES
from utils.dinero import porcentaje, redondear, sumar, total_pedido
from utils.s3 import clave_en_carpeta
from services.payments.providers.registry import (
    ALL_DIGITAL_PROVIDERS,
    DIGITAL_PAYMENT_PROVIDERS,
)
from services.payments.shortcut_transfer_service import (
    shortcut_transfer_service,
    transfers_covering_amount,
    transfers_for_payment_method,
)
from utils.currency import branch_accepts_currency, normalize_currency

from services.payments.cash_kyc import CashKycMixin

logger = logging.getLogger(__name__)

# DESACTIVADO-STRIPE: stripe.api_key = settings.stripe_secret_key


class PaymentService(CashKycMixin):
    """Service for payment processing business logic."""

    def __init__(self):
        self.payment_attempts_repo = PaymentAttemptRepository()


    @staticmethod
    def _to_object_id(value: Optional[str]):
        return payments_support.to_object_id(value)

    @staticmethod
    def _existing_attempt_status(attempt: PaymentAttempt) -> str:
        # El repo devuelve el status ya como string (use_enum_values); los repos
        # falsos de los tests devuelven el enum.
        return getattr(attempt.status, "value", attempt.status)

    @staticmethod
    def _map_provider_error_code(provider_error: Optional[str]) -> Optional[str]:
        if not provider_error:
            return None
        normalized = provider_error.lower()
        if "high demand" in normalized or "experiencing high demand" in normalized:
            return "GEMINI_MODEL_OVERLOADED"
        if "timed out" in normalized or "timeout" in normalized:
            return "GEMINI_TIMEOUT"
        if "api key not configured" in normalized or "api key not valid" in normalized:
            return "GEMINI_AUTH_ERROR"
        if "validation failed" in normalized:
            return "GEMINI_RESPONSE_VALIDATION_ERROR"
        return "GEMINI_PROVIDER_ERROR"

    async def _get_order(self, order_id: str):
        """Get order by ID."""
        return await payments_support.get_order(order_id)

    async def _get_payment_method(self, payment_method_id: str):
        """Get payment method by ID."""
        return await payments_support.get_payment_method(payment_method_id)

    async def _get_branch(self, branch_id: str):
        """Get branch by ID using the branch repository."""
        return await payments_support.get_branch(branch_id)


    async def _get_user(self, user_id: str):
        """Get user by ID using the user repository."""
        user = await users_repo.get_by_id(user_id)
        return user.model_dump() if user else None

    async def _customer_has_order_with_merchant(
        self,
        *,
        customer_id: str,
        merchant_id: str,
        branch_id: Optional[str] = None,
    ) -> bool:
        """Ensure customer has at least one order with the merchant/branch."""
        db = get_database()
        query: Dict[str, Any] = {
            "customerId": self._to_object_id(customer_id),
            "businessId": self._to_object_id(merchant_id),
        }
        if branch_id:
            query["branchId"] = self._to_object_id(branch_id)
        doc = await db.orders.find_one(query, {"_id": 1})
        return bool(doc)

    async def _get_platform(self):
        """Get or create platform document."""
        db = get_database()
        doc = await db.platform.find_one({"_id": "platform"})
        if not doc:
            doc = {
                "_id": "platform",
                "name": "Llego",
                "wallet": {"local": 0.0, "usd": 0.0},
                "walletStatus": "active",
                "totalCommissionsCollected": 0.0,
                "totalOrdersProcessed": 0,
                "createdAt": datetime.utcnow(),
                "updatedAt": datetime.utcnow(),
            }
            await db.platform.insert_one(doc)
        return doc

    def _calculate_amounts(
        self, order: dict, payment_method: dict, include_delivery: bool = True
    ) -> Tuple[float, float, float, float, str]:
        """
        Calculate payment amounts.

        Returns:
            Tuple of (subtotal, delivery_fee, commission, total, currency)
        """
        subtotal = float(order.get("subtotal", 0))
        delivery_fee = float(order.get("deliveryFee", 0)) if include_delivery else 0.0

        # Determine currency based on payment method
        pm_currency = payment_method.get("currency", "USD").upper()
        currency = "usd" if pm_currency == "USD" else "local"

        # Calculate commission
        commission_percent = float(payment_method.get("commissionPercent", 0))

        # For cash payments with delivery, add delivery fee percentage
        if payment_method.get("method") == "cash" and include_delivery:
            delivery_fee_percent = payment_method.get("deliveryFeePercent", 0) or 0
            delivery_fee = redondear(delivery_fee + porcentaje(delivery_fee, delivery_fee_percent))

        # El cargo de servicio y los descuentos del pedido también se cobran: antes el pago
        # salía sin el 10 % de servicio (101 149 cobrado frente a 101 264 del pedido).
        # Misma fórmula que el total del pedido (utils/dinero.total_pedido).
        service_charge = order.get("serviceCharge", 0) or 0
        discounts = sumar((d or {}).get("amount", 0) or 0 for d in (order.get("discounts") or []))
        base_amount = total_pedido(subtotal, delivery_fee, service_charge, discounts)
        commission = porcentaje(base_amount, commission_percent)

        total = sumar([base_amount, commission])

        return subtotal, delivery_fee, commission, total, currency

    async def initiate_payment(
        self,
        order_id: str,
        payment_method_id: str,
        user_id: str,
        include_delivery_fee: bool = True,
        sends_sms_notification: bool = False,
    ) -> PaymentAttempt:
        """
        Initiate a payment for an order.

        This creates a PaymentAttempt and handles the initial processing
        based on the payment method type.

        Args:
            order_id: The order to pay for
            payment_method_id: The payment method to use
            user_id: The user initiating the payment
            include_delivery_fee: Whether to include delivery in this payment

        Returns:
            PaymentAttempt with appropriate status and fields
        """
        # Get order
        order = await self._get_order(order_id)
        if not order:
            raise ValueError("Pedido no encontrado")

        # Verify user owns the order
        if str(order.get("customerId")) != str(user_id):
            raise ValueError("No autorizado para pagar este pedido")

        # Check order status - must be in a payable state
        # Solo permitir pago después de que negocio acepte
        payable_statuses = ["pending_payment"]
        if order.get("status") == "payment_in_progress":
            # Versiones viejas de la app siguen mostrando "Pagar" en este estado.
            raise ValueError(
                "Ya enviaste el pago de este pedido. El negocio lo esta verificando."
            )
        if order.get("status") not in payable_statuses:
            raise ValueError(
                f"El pedido no está en un estado que permita pago: {order.get('status')}"
            )

        # Si ya hay un intento activo (el cliente cerro la pantalla, se le cayo la
        # conexion o reabrio la app), se reutiliza en vez de fallar: antes el
        # cliente quedaba sin poder volver a la pantalla de transferencia y el
        # pedido se cancelaba con el dinero posiblemente ya enviado.
        # La garantia real es el indice unico parcial de payment_attempts: aqui
        # solo se camina el caso comun sin carrera.
        existing = await self.payment_attempts_repo.get_active_by_order_id(order_id)
        if existing:
            if self._existing_attempt_status(existing) not in _REUSABLE_ATTEMPT_STATUSES:
                raise ValueError(
                    "Ya enviaste el pago de este pedido. "
                    "El negocio lo esta verificando."
                )
            if str(existing.paymentMethodId) == str(payment_method_id):
                await self._update_order_payment_attempt(order_id, str(existing.id))
                return existing
            # Cambio de metodo antes de declarar el pago: CAS, se cancela solo si
            # sigue reutilizable (otra peticion pudo declararlo entre medias).
            if not await self.payment_attempts_repo.cancel_if_reusable(
                str(existing.id), "Reemplazado por otro metodo de pago"
            ):
                raise ValueError(
                    "Ya enviaste el pago de este pedido. "
                    "El negocio lo esta verificando."
                )

        # Get payment method
        payment_method = await self._get_payment_method(payment_method_id)
        if not payment_method:
            raise ValueError("Método de pago no encontrado")

        if not payment_method.get("isActive", True):
            raise ValueError("Método de pago no disponible")

        # Validate the payment method's currency against the order's frozen
        # currency and the branch's own currency configuration. Every branch
        # decides independently which currencies it accepts (CUP-only,
        # USD-only, or both with its own manual exchange rate), so this must
        # be re-checked here rather than trusting the client's selection.
        branch = await self._get_branch(order.get("branchId"))
        if not branch:
            raise ValueError("Sucursal no encontrada")

        order_currency = normalize_currency(order.get("currency"))
        pm_currency = normalize_currency(payment_method.get("currency"))
        if pm_currency != order_currency:
            raise ValueError(
                f"Este método de pago es en {pm_currency} pero el pedido es en "
                f"{order_currency}"
            )

        if not branch_accepts_currency(branch.get("acceptedCurrency"), pm_currency):
            raise ValueError(f"La sucursal no acepta pagos en {pm_currency}")

        configured_method_ids = {
            str(pm_id) for pm_id in (branch.get("paymentMethodIds") or [])
        }
        if configured_method_ids and str(payment_method.get("_id")) not in configured_method_ids:
            raise ValueError("La sucursal no tiene habilitado este método de pago")

        # Calculate amounts
        subtotal, delivery_fee, commission, total, currency = self._calculate_amounts(
            order, payment_method, include_delivery_fee
        )

        # Create payment attempt
        attempt_id = str(ObjectId())
        expires_at = None
        if payment_method.get("expirationMinutes"):
            expires_at = datetime.utcnow() + timedelta(
                minutes=payment_method["expirationMinutes"]
            )

        payment_attempt = PaymentAttempt(
            _id=attempt_id,
            orderId=order_id,
            paymentMethodId=payment_method_id,
            subtotal=subtotal,
            deliveryFee=delivery_fee,
            includesDeliveryFee=include_delivery_fee,
            taxAmount=0.0,  # Future
            discountAmount=0.0,  # Future
            commissionAmount=commission,
            totalAmount=total,
            currency=currency,
            status=PaymentAttemptStatus.PENDING,
            expiresAt=expires_at,
            sendsSmsNotification=sends_sms_notification,
        )

        # --- Demo store: skip real payment processing, auto-complete ---
        if branch.get("isDemoStore", False):
            payment_attempt.status = PaymentAttemptStatus.COMPLETED
            await self.payment_attempts_repo.create(payment_attempt)
            await self._update_order_payment_attempt(order_id, attempt_id)
            await self._complete_order_payment(order_id, attempt_id)
            return payment_attempt

        # Handle based on payment method type
        method_type = payment_method.get("method", "").lower()

        if method_type not in ENABLED_PAYMENT_METHOD_TYPES:
            raise ValueError(f"Método de pago no disponible temporalmente: {method_type}")

        if method_type in DIGITAL_PAYMENT_PROVIDERS:
            # Grupo A: proveedores de pago digital externos (stripe, qvapay,
            # trondealer, futuro tropipay). Agregar uno nuevo no toca esta rama.
            # Se persiste PENDING ANTES de hablar con el proveedor: si el
            # proceso muere a mitad, el intento queda reservado y un reintento
            # del mismo id no crea un segundo cobro (Stripe va con idempotency_key).
            reserved = await self._reserve_attempt(payment_attempt)
            if reserved is not payment_attempt:
                # Carrera perdida: se devuelve el intento ganador sin llamar al proveedor.
                await self._update_order_payment_attempt(order_id, str(reserved.id))
                return reserved
            try:
                payment_attempt = await DIGITAL_PAYMENT_PROVIDERS[method_type].initiate(
                    payment_attempt, order, payment_method, user_id
                )
            except Exception:
                payment_attempt.status = PaymentAttemptStatus.FAILED
                payment_attempt.failedReason = "Error al iniciar el pago con el proveedor"
                await self.payment_attempts_repo.save_provider_result(payment_attempt)
                raise
            # El resultado del proveedor se actualiza sobre el mismo documento,
            # nunca se inserta un segundo intento.
            await self.payment_attempts_repo.save_provider_result(payment_attempt)

        elif method_type == "transfer":
            # Manual transfer - wait for proof
            payment_attempt.status = PaymentAttemptStatus.AWAITING_PROOF
            reserved = await self._reserve_attempt(payment_attempt)
            if reserved is not payment_attempt:
                await self._update_order_payment_attempt(order_id, str(reserved.id))
                return reserved

        elif method_type == "cash":
            payment_attempt = await self._apply_cash_kyc_policy(
                payment_attempt=payment_attempt,
                order=order,
                user_id=user_id,
            )
            reserved = await self._reserve_attempt(payment_attempt)
            if reserved is not payment_attempt:
                await self._update_order_payment_attempt(order_id, str(reserved.id))
                return reserved

        else:
            raise ValueError(f"Método de pago no soportado: {method_type}")

        # Update order with current payment attempt
        await self._update_order_payment_attempt(order_id, attempt_id)

        # Plazo fresco para completar la transferencia desde que pulsa "Pagar"
        # (el de PENDING_PAYMENT empezo a correr cuando acepto el mensajero).
        if payment_attempt.status in {
            PaymentAttemptStatus.PENDING,
            PaymentAttemptStatus.AWAITING_PROOF,
            PaymentAttemptStatus.AWAITING_KYC,
            PaymentAttemptStatus.PROCESSING,
        }:
            from services.orders.service import order_service

            await order_service.extend_payment_deadline(order_id)

        return payment_attempt

    async def _reserve_attempt(self, attempt: PaymentAttempt) -> PaymentAttempt:
        """Reserva el pedido para `attempt` (indice unico parcial). Devuelve el mismo
        objeto si ganó; si otra peticion ya ocupaba el pedido, devuelve el intento
        existente cuando es el mismo metodo y sigue reutilizable. Nunca DuplicateKeyError."""
        reserved = await self.payment_attempts_repo.reserve(attempt)
        if str(reserved.id) == str(attempt.id):
            return attempt
        if (
            str(reserved.paymentMethodId) != str(attempt.paymentMethodId)
            or self._existing_attempt_status(reserved) not in _REUSABLE_ATTEMPT_STATUSES
        ):
            raise ValueError(
                "Ya enviaste el pago de este pedido. El negocio lo esta verificando."
            )
        return reserved
















    async def confirm_payment_sent(
        self, payment_attempt_id: str, user_id: str, proof_url: Optional[str] = None
    ) -> PaymentAttempt:
        """
        Customer confirms they sent the payment (for manual methods).

        Args:
            payment_attempt_id: The payment attempt ID
            user_id: The user confirming
            proof_url: Optional URL to proof/receipt image
        """
        attempt = await self.payment_attempts_repo.get_by_id(payment_attempt_id)
        if not attempt:
            raise ValueError("Intento de pago no encontrado")

        # Verify ownership
        order = await self._get_order(attempt.orderId)
        if not order or str(order.get("customerId")) != str(user_id):
            raise ValueError("No autorizado")

        if attempt.status == PaymentAttemptStatus.AWAITING_BUSINESS:
            # Reintento tras perder la respuesta: ya quedo registrado.
            return attempt
        if attempt.status != PaymentAttemptStatus.AWAITING_PROOF:
            raise ValueError(f"Estado no válido para confirmar: {attempt.status}")

        # Antes se aceptaba aunque el pedido ya estuviera cancelado y la app
        # mostraba "¡Listo!" al cliente.
        if order.get("status") != "pending_payment":
            raise ValueError(
                "Este pedido ya no está esperando el pago "
                f"(estado: {order.get('status')}). Si ya transferiste, escribe al "
                "negocio por el chat del pedido."
            )

        # Update attempt
        normalized_proof = (proof_url or "").strip() or None
        # Una ruta tiene que ser de un comprobante subido por /upload/payment/proof: si no,
        # se podía apuntar a cualquier archivo del bucket y verlo firmado desde el pedido
        # (iOS manda la foto en línea como data:image/...; también vale)
        if (
            normalized_proof
            and not normalized_proof.startswith(("http", "data:image/"))
            and not clave_en_carpeta(normalized_proof, "payments/proofs")
        ):
            raise ValueError("El comprobante no es válido: súbelo de nuevo")
        updated = await self.payment_attempts_repo.set_proof(
            payment_attempt_id, normalized_proof
        )

        # El pedido pasa a PAYMENT_IN_PROGRESS: deja de mostrarse "Pagar", el
        # negocio ve el cambio en vivo y el pedido ya no se cancela solo.
        from services.orders.service import order_service

        try:
            await order_service.mark_payment_sent(str(attempt.orderId))
        except ValueError as e:
            # El intento ya quedo en AWAITING_BUSINESS: el worker de timeouts lo
            # escala en vez de cancelar, asi que el dinero no se pierde de vista.
            logger.warning(
                f"No se pudo pasar el pedido {attempt.orderId} a payment_in_progress: {e}"
            )

        # Notify business that customer submitted payment proof
        try:
            from repositories.device_token_repository import (
                AUDIENCE_BUSINESS,
                BUSINESS_IOS_BUNDLE_ID,
                device_token_repo,
            )
            from services.push_notification_service import push_service

            order_num = str(order.get("orderNumber", ""))
            branch_obj = await self._get_branch(str(order.get("branchId", "")))
            biz = None
            if branch_obj:
                biz = await businesses_repo.get_by_id(branch_obj.get("businessId"))

            user_ids: list[str] = []
            if biz:
                user_ids.append(str(biz.ownerId))
            if branch_obj:
                user_ids.extend([str(m) for m in branch_obj.get("managerIds", [])])
            user_ids = list(set(user_ids))

            all_tokens = []
            for uid in user_ids:
                all_tokens.extend(
                    await device_token_repo.get_by_user_id(uid, audience=AUDIENCE_BUSINESS)
                )

            if all_tokens:
                title = "Comprobante de pago recibido"
                body = f"El cliente envió su pago para el pedido #{order_num}. Revisa y confirma."
                data = {
                    "orderId": str(attempt.orderId),
                    "orderNumber": order_num,
                    "type": "payment_proof_submitted",
                }
                ios_tokens = [t.token for t in all_tokens if t.platform == "IOS"]
                android_tokens = [t.token for t in all_tokens if t.platform == "ANDROID"]
                if ios_tokens:
                    await push_service.send_to_all(
                        tokens=ios_tokens,
                        title=title,
                        body=body,
                        data=data,
                        platform="IOS",
                        bundle_id=BUSINESS_IOS_BUNDLE_ID,
                    )
                if android_tokens:
                    await push_service.send_to_all(
                        tokens=android_tokens, title=title, body=body, data=data, platform="ANDROID"
                    )
        except Exception as e:
            print(f"[PUSH] Failed to notify business about payment proof: {e}")

        return updated

    async def confirm_payment_received(
        self, payment_attempt_id: str, user_id: str
    ) -> PaymentAttempt:
        """
        Business confirms they received the payment.

        Args:
            payment_attempt_id: The payment attempt ID
            user_id: The business user confirming
        """
        attempt = await self.payment_attempts_repo.get_by_id(payment_attempt_id)
        if not attempt:
            raise ValueError("Intento de pago no encontrado")

        order = await self._get_order(attempt.orderId)
        if not order:
            raise ValueError("Pedido no encontrado")

        # Mismo criterio que aceptar/rechazar pedidos (owner, managers y staff
        # invitado con acceso vigente). Antes se comparaba ObjectId con str y el
        # staff invitado recibia "No autorizado".
        has_access, error = await access_checker.check_branch_access(
            user_id, str(order.get("branchId"))
        )
        if not has_access:
            raise ValueError(error or "No autorizado para confirmar este pago")

        if attempt.status == PaymentAttemptStatus.COMPLETED:
            # Doble toque / reintento: ya estaba confirmado.
            return attempt
        if attempt.status not in {
            PaymentAttemptStatus.AWAITING_BUSINESS,
            PaymentAttemptStatus.DISPUTED,
        }:
            raise ValueError(f"Estado no válido para confirmar: {attempt.status}")

        # Confirm payment
        updated = await self.payment_attempts_repo.confirm_business_received(
            payment_attempt_id
        )

        # Complete order payment
        await self._complete_order_payment(attempt.orderId, payment_attempt_id)

        # Notify customer that business confirmed their payment
        try:
            from repositories.device_token_repository import (
                AUDIENCE_CUSTOMER,
                device_token_repo,
            )
            from services.push_notification_service import push_service

            customer_id = str(order.get("customerId", ""))
            order_num = str(order.get("orderNumber", ""))

            device_tokens = await device_token_repo.get_by_user_id(
                customer_id, audience=AUDIENCE_CUSTOMER
            )
            if device_tokens:
                title = "Pago confirmado"
                body = f"El negocio confirmó tu pago del pedido #{order_num}. ¡Todo listo!"
                data = {
                    "orderId": str(attempt.orderId),
                    "orderNumber": order_num,
                    "type": "payment_confirmed_by_business",
                }
                ios_tokens = [t.token for t in device_tokens if t.platform == "IOS"]
                android_tokens = [t.token for t in device_tokens if t.platform == "ANDROID"]
                if ios_tokens:
                    await push_service.send_to_all(
                        tokens=ios_tokens, title=title, body=body, data=data, platform="IOS"
                    )
                if android_tokens:
                    await push_service.send_to_all(
                        tokens=android_tokens, title=title, body=body, data=data, platform="ANDROID"
                    )
        except Exception as e:
            print(f"[PUSH] Failed to notify customer about payment confirmation: {e}")

        return updated

    async def confirm_cash_received(
        self, payment_attempt_id: str, delivery_person_id: str
    ) -> PaymentAttempt:
        """
        Delivery person confirms they received cash payment.

        Args:
            payment_attempt_id: The payment attempt ID
            delivery_person_id: The delivery person confirming
        """
        attempt = await self.payment_attempts_repo.get_by_id(payment_attempt_id)
        if not attempt:
            raise ValueError("Intento de pago no encontrado")

        if attempt.status != PaymentAttemptStatus.AWAITING_DELIVERY:
            raise ValueError(
                f"Estado no válido para confirmar efectivo: {attempt.status}"
            )

        order = await self._get_order(attempt.orderId)
        if not order:
            raise ValueError("Pedido no encontrado")

        # Verify delivery person is assigned to this order. Llega el id del usuario del
        # chofer o el del documento delivery_persons: se aceptan los dos (antes se comparaba
        # el del pedido con el del usuario y nunca coincidía).
        assigned = str(order.get("deliveryPersonId") or "")
        if assigned != str(delivery_person_id):
            from repositories import delivery_persons_repo

            courier = await delivery_persons_repo.get_by_user_id(str(delivery_person_id))
            if not courier or str(courier.id) != assigned:
                raise ValueError("No autorizado para confirmar este pago")
        if not assigned:
            raise ValueError("No autorizado para confirmar este pago")

        # Confirm cash received
        updated = await self.payment_attempts_repo.confirm_delivery_cash(
            payment_attempt_id, delivery_person_id
        )

        # Complete order payment
        await self._complete_order_payment(attempt.orderId, payment_attempt_id)

        return updated

    async def dispute_payment(
        self, payment_attempt_id: str, user_id: str, reason: str
    ) -> PaymentAttempt:
        """
        Business disputes that they didn't receive the payment.
        """
        attempt = await self.payment_attempts_repo.get_by_id(payment_attempt_id)
        if not attempt:
            raise ValueError("Intento de pago no encontrado")

        order = await self._get_order(attempt.orderId)
        if not order:
            raise ValueError("Pedido no encontrado")

        has_access, error = await access_checker.check_branch_access(
            user_id, str(order.get("branchId"))
        )
        if not has_access:
            raise ValueError(error or "No autorizado")

        if attempt.status != PaymentAttemptStatus.AWAITING_BUSINESS:
            raise ValueError(f"Estado no válido para disputar: {attempt.status}")

        disputed = await self.payment_attempts_repo.dispute(payment_attempt_id, reason)

        # Una disputa es dinero en discusion entre cliente y negocio: el pedido no
        # se cancela solo y queda a la vista de soporte.
        from repositories import orders_repo

        await orders_repo.mark_requires_attention(
            str(attempt.orderId),
            f"El negocio disputa el pago del cliente: {reason}",
        )
        return disputed

    async def request_refund(
        self, payment_attempt_id: str, user_id: str, reason: str
    ) -> PaymentAttempt:
        """
        Customer requests a refund.
        """
        attempt = await self.payment_attempts_repo.get_by_id(payment_attempt_id)
        if not attempt:
            raise ValueError("Intento de pago no encontrado")

        order = await self._get_order(attempt.orderId)
        if not order or str(order.get("customerId")) != str(user_id):
            raise ValueError("No autorizado")

        if attempt.status != PaymentAttemptStatus.COMPLETED:
            raise ValueError("Solo se pueden reembolsar pagos completados")

        # Check if payment method is refundable
        payment_method = await self._get_payment_method(attempt.paymentMethodId)
        if not payment_method or not payment_method.get("isRefundable", True):
            raise ValueError("Este método de pago no permite reembolsos")

        # Check order status - can't refund if already delivered
        non_refundable_statuses = ["delivered", "on_the_way"]
        if order.get("status") in non_refundable_statuses:
            raise ValueError(
                "No se puede reembolsar un pedido ya entregado o en camino"
            )

        return await self.payment_attempts_repo.request_refund(
            payment_attempt_id, reason
        )

    async def process_refund(
        self, payment_attempt_id: str, admin_user_id: str
    ) -> PaymentAttempt:
        """
        Process an approved refund (admin action).
        """
        attempt = await self.payment_attempts_repo.get_by_id(payment_attempt_id)
        if not attempt:
            raise ValueError("Intento de pago no encontrado")

        if attempt.status != PaymentAttemptStatus.REFUND_REQUESTED:
            raise ValueError("El pago no tiene solicitud de reembolso pendiente")

        # Get payment method to determine refund process
        payment_method = await self._get_payment_method(attempt.paymentMethodId)
        method_type = payment_method.get("method", "").lower() if payment_method else ""

        if method_type in ALL_DIGITAL_PROVIDERS:
            # Usa el mapa SIN gatear: un pago viejo de un proveedor hoy dormido
            # debe poder seguir reembolsándose.
            return await ALL_DIGITAL_PROVIDERS[method_type].refund(attempt)
        else:
            # Manual refunds for other methods
            return await self.payment_attempts_repo.update_status(
                payment_attempt_id,
                PaymentAttemptStatus.REFUND_PROCESSING,
            )

    # DESACTIVADO-STRIPE: handle_stripe_webhook comentado a propósito.
    # async def handle_stripe_webhook(
    #     self, payment_intent_id: str, event_type: str, event_id: str
    # ) -> Optional[PaymentAttempt]:
    #     """
    #     Handle Stripe webhook for order payments.

    #     Delgado a StripeProvider.handle_confirmed_event — la lógica vive ahí
    #     (services/payments/providers/stripe_provider.py). Este método se
    #     mantiene con la misma firma para no tocar api/endpoints/stripe_payments.py.

    #     Args:
    #         payment_intent_id: Stripe Payment Intent ID
    #         event_type: Stripe event type
    #     """
    #     return await ALL_DIGITAL_PROVIDERS["stripe"].handle_confirmed_event(
    #         {"payment_intent_id": payment_intent_id, "event_type": event_type, "event_id": event_id}
    #     )

    async def _update_order_payment_attempt(self, order_id: str, attempt_id: str):
        """Update order with current payment attempt ID."""
        await payments_support.update_order_payment_attempt(order_id, attempt_id)

    async def _complete_order_payment(self, order_id: str, attempt_id: str):
        """Mark order payment as completed."""
        await payments_support.complete_order_payment(order_id, attempt_id)

    async def confirm_transfer_by_shortcut(
        self,
        payment_attempt_id: str,
        user_id: str,
        transfer_id: Optional[str] = None,
    ) -> PaymentAttempt:
        """
        Auto-confirm a transfer payment using a registered Shortcut Transfer.

        Flow:
          1. If transfer_id is None → look up by the user's profile phone number.
          2. If transfer_id is provided → look up by that transfer_id.
          3. If a matching pending shortcut transfer is found → activate it and
             complete the payment immediately (no manual business confirmation needed).

        Safeguards (the profile phone is free text and never verified):
          - Only CUP attempts: the SMS amount carries no currency, so a CUP transfer
            must never confirm a USD order.
          - The transfer must cover the attempt total and be registered after the
            order was created.
          - Phone matching ignores format ("+53 5XXX XXXX" == "5XXXXXXX") and is
            refused when another account has the same phone.
          - Activation is compare-and-set, so one transfer can't pay two orders.

        Args:
            payment_attempt_id: The payment attempt to confirm.
            user_id: The authenticated customer's ID.
            transfer_id: Optional bank transfer reference ID entered by the user.
                         If omitted the user's profile phone is used to match.
        """
        attempt = await self.payment_attempts_repo.get_by_id(payment_attempt_id)
        if not attempt:
            raise ValueError("Intento de pago no encontrado")

        order = await self._get_order(attempt.orderId)
        if not order or str(order.get("customerId")) != str(user_id):
            raise ValueError("No autorizado")

        if attempt.status != PaymentAttemptStatus.AWAITING_PROOF:
            raise ValueError(
                f"El pago no está en espera de comprobante: {attempt.status}"
            )

        # Only allowed for transfer payments where the user indicated SMS will be sent
        if not attempt.sendsSmsNotification:
            raise ValueError("Este pago no fue marcado como transferencia con SMS")

        if str(attempt.currency or "").strip().lower() not in {"local", "cup"}:
            raise ValueError(
                "La confirmación automática por SMS solo está disponible para pagos en CUP"
            )

        order_created_at = order.get("createdAt")
        created_after = order_created_at if isinstance(order_created_at, datetime) else None

        user_phone = None
        if transfer_id:
            transfers = await shortcut_transfer_service.find_pending_transfer(
                transfer_id=transfer_id.strip(), created_after=created_after
            )
        else:
            user = await self._get_user(user_id)
            if not user or not user.get("phone"):
                raise ValueError("El usuario no tiene número de teléfono en su perfil")
            user_phone = user["phone"]
            transfers = await shortcut_transfer_service.find_pending_transfer(
                phone=user_phone, created_after=created_after
            )

        transfers = transfers_for_payment_method(transfers, attempt.paymentMethodId)
        if not transfers:
            if transfer_id:
                raise ValueError(
                    "No se encontró una transferencia pendiente con ese ID"
                )
            raise ValueError("phone_not_found")

        candidates = transfers_covering_amount(transfers, attempt.totalAmount)
        if not candidates:
            raise ValueError(
                "La transferencia encontrada es por un monto menor al total del pedido"
            )

        # Un teléfono compartido con otra cuenta no identifica a quién pagó (o alguien
        # puso en su perfil el número de otro): exigir el ID de la transferencia.
        if user_phone and await users_repo.phone_used_by_other_user(
            user_phone, exclude_user_id=user_id
        ):
            raise ValueError(
                "Tu teléfono está registrado en otra cuenta. "
                "Confirma el pago con el ID de la transferencia."
            )

        matched = None
        for candidate in candidates:
            if await shortcut_transfer_service.activate_transfer(candidate.id):
                matched = candidate
                break
        if not matched:
            raise ValueError("La transferencia ya fue usada para confirmar otro pago")

        updated = await self.payment_attempts_repo.update_status(
            payment_attempt_id,
            PaymentAttemptStatus.COMPLETED,
            businessConfirmedAt=datetime.utcnow(),
            shortcutTransferId=matched.id,
        )

        await self._complete_order_payment(attempt.orderId, payment_attempt_id)

        return updated

    async def cancel_payment(
        self, payment_attempt_id: str, user_id: str
    ) -> PaymentAttempt:
        """Cancel a pending payment attempt."""
        attempt = await self.payment_attempts_repo.get_by_id(payment_attempt_id)
        if not attempt:
            raise ValueError("Intento de pago no encontrado")

        order = await self._get_order(attempt.orderId)
        if not order or str(order.get("customerId")) != str(user_id):
            raise ValueError("No autorizado")

        # Can only cancel pending/awaiting payments
        cancellable_statuses = [
            PaymentAttemptStatus.PENDING,
            PaymentAttemptStatus.AWAITING_PROOF,
            PaymentAttemptStatus.PROCESSING,
            PaymentAttemptStatus.AWAITING_KYC,
        ]
        if attempt.status not in cancellable_statuses:
            raise ValueError(
                f"No se puede cancelar un pago en estado: {attempt.status}"
            )

        # DESACTIVADO-STRIPE: cancelar el PaymentIntent de Stripe al cancelar el intento.
        # if attempt.stripePaymentIntentId:
        #     try:
        #         await asyncio.to_thread(
        #             stripe.PaymentIntent.cancel, attempt.stripePaymentIntentId
        #         )
        #     except stripe.error.StripeError as e:
        #         logger.warning(f"Could not cancel Stripe PI: {e}")

        return await self.payment_attempts_repo.update_status(
            payment_attempt_id,
            PaymentAttemptStatus.CANCELLED,
        )

    async def get_payment_attempt(
        self, payment_attempt_id: str, user_id: str
    ) -> PaymentAttempt:
        """Get a payment attempt with authorization check."""
        attempt = await self.payment_attempts_repo.get_by_id(payment_attempt_id)
        if not attempt:
            raise ValueError("Intento de pago no encontrado")

        await self.assert_can_view_order_payments(str(attempt.orderId), user_id)
        return attempt

    async def assert_can_view_order_payments(
        self, order_id: str, user_id: str, user_role: Optional[str] = None
    ) -> None:
        """Cliente dueno, admin, staff de la sucursal o mensajero asignado."""
        from repositories import orders_repo
        from services.orders.service import order_service

        order = await orders_repo.get_by_id(order_id)
        if not order:
            raise ValueError("Pedido no encontrado")
        if not await order_service.user_can_access_order(order, user_id, user_role):
            raise ValueError("No autorizado")

    async def expire_payments(self) -> int:
        """
        Expire all payment attempts that have passed their expiration time.
        This should be called by a background job.

        Returns:
            Number of expired payments
        """
        expired = await self.payment_attempts_repo.get_expired()
        count = 0

        for attempt in expired:
            await self.payment_attempts_repo.update_status(
                attempt.id,
                PaymentAttemptStatus.EXPIRED,
            )
            count += 1

            # Optionally notify user
            logger.info(f"Expired payment attempt: {attempt.id}")

        return count


payment_service = PaymentService()
