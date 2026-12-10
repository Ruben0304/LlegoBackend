"""Payment service for handling payment processing logic."""

import asyncio
import logging
import mimetypes
from datetime import datetime, timedelta
from decimal import Decimal
from typing import Any, Dict, Optional, Tuple

import stripe
from bson import ObjectId

from clients.mongodb_client import get_database
from clients.s3_client import get_s3_client
from core.config import settings
from domain.payments import PaymentAttempt, PaymentAttemptStatus
from repositories import (
    branches_repo,
    businesses_repo,
    users_repo,
)
from repositories.payments_attempt_repository import PaymentAttemptRepository
from services.access_checker import access_checker
from services.payments import support as payments_support
from services.payments.enabled_methods import ENABLED_PAYMENT_METHOD_TYPES
from utils.dinero import porcentaje, redondear, sumar, total_pedido
from utils.s3 import clave_en_carpeta
from services.payments.providers.registry import (
    ALL_DIGITAL_PROVIDERS,
    DIGITAL_PAYMENT_PROVIDERS,
)
from services.shortcut_transfer_service import (
    shortcut_transfer_service,
    transfers_covering_amount,
    transfers_for_payment_method,
)
from utils.currency import branch_accepts_currency, normalize_currency

logger = logging.getLogger(__name__)

# Initialize Stripe
stripe.api_key = settings.stripe_secret_key


class PaymentService:
    """Service for payment processing business logic."""

    def __init__(self):
        self.payment_attempts_repo = PaymentAttemptRepository()

    @staticmethod
    def _get_kyc_dependencies():
        """Lazy-load KYC modules to avoid hard startup dependency."""
        from repositories.kyc_audit_event_repository import kyc_audit_events_repo
        from repositories.kyc_verification_repository import kyc_verifications_repo
        from services.kyc.kyc_decision_service import kyc_decision_service
        from services.kyc.kyc_notification_service import kyc_notification_service

        return (
            kyc_decision_service,
            kyc_verifications_repo,
            kyc_audit_events_repo,
            kyc_notification_service,
        )

    @staticmethod
    def _to_object_id(value: Optional[str]):
        return payments_support.to_object_id(value)

    @staticmethod
    def _map_provider_error_code(provider_error: Optional[str]) -> Optional[str]:
        if not provider_error:
            return None
        normalized = provider_error.lower()
        # Los códigos GEMINI_* se conservan: las apps y el panel ya los interpretan.
        if (
            "high demand" in normalized
            or "experiencing high demand" in normalized
            or "overloaded" in normalized
            or "error 503" in normalized
            or "error 507" in normalized  # oMLX: sin memoria para cargar el modelo
        ):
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

    async def _resolve_cash_kyc_policy_context(
        self,
        *,
        merchant_id: str,
        branch_id: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Resolve branch-scoped cash KYC policy for a merchant."""
        branch_doc = None
        if branch_id:
            branch_doc = await self._get_branch(branch_id)
            if not branch_doc:
                raise ValueError("Sucursal no encontrada")
            if str(branch_doc.get("businessId")) != merchant_id:
                raise ValueError("Sucursal no pertenece al merchant indicado")
        else:
            branches = await branches_repo.get_by_business(merchant_id)
            if branches:
                # Keep deterministic behavior for profile flow when branch is omitted.
                branch_doc = branches[0].model_dump()

        branch_doc = branch_doc or {}
        required = bool(
            settings.cash_kyc_feature_enabled
            and branch_doc.get("cashKycEnabled", False)
        )
        return {
            "merchantId": merchant_id,
            "branchId": str(branch_doc.get("_id") or branch_doc.get("id"))
            if branch_doc
            else None,
            "required": required,
            "policyVersion": branch_doc.get("cashKycPolicyVersion", "cash-kyc-v1"),
            "minConfidence": float(
                branch_doc.get(
                    "cashKycMinConfidence", settings.cash_kyc_default_min_confidence
                )
            ),
            "ttlDays": int(
                branch_doc.get("cashKycTtlDays", settings.cash_kyc_default_ttl_days)
            ),
            "branchDoc": branch_doc,
        }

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
        existing = await self.payment_attempts_repo.get_active_by_order_id(order_id)
        if existing:
            reusable_statuses = {
                PaymentAttemptStatus.PENDING,
                PaymentAttemptStatus.AWAITING_PROOF,
                PaymentAttemptStatus.AWAITING_KYC,
            }
            if existing.status not in reusable_statuses:
                raise ValueError(
                    "Ya enviaste el pago de este pedido. "
                    "El negocio lo esta verificando."
                )
            if str(existing.paymentMethodId) == str(payment_method_id):
                await self._update_order_payment_attempt(order_id, str(existing.id))
                return existing
            # Cambio de metodo antes de declarar el pago: se descarta el anterior.
            await self.payment_attempts_repo.update_status(
                str(existing.id),
                PaymentAttemptStatus.CANCELLED,
                failedReason="Reemplazado por otro metodo de pago",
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
            payment_attempt = await DIGITAL_PAYMENT_PROVIDERS[method_type].initiate(
                payment_attempt, order, payment_method, user_id
            )

        elif method_type == "wallet":
            # Process wallet payment immediately
            payment_attempt = await self._process_wallet_payment(
                payment_attempt, order, payment_method, user_id
            )

        elif method_type == "transfer":
            # Manual transfer - wait for proof
            payment_attempt.status = PaymentAttemptStatus.AWAITING_PROOF

        elif method_type == "cash":
            payment_attempt = await self._apply_cash_kyc_policy(
                payment_attempt=payment_attempt,
                order=order,
                user_id=user_id,
            )

        else:
            raise ValueError(f"Método de pago no soportado: {method_type}")

        # Save payment attempt
        await self.payment_attempts_repo.create(payment_attempt)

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
            from services.orders_service import order_service

            await order_service.extend_payment_deadline(order_id)

        return payment_attempt

    async def _apply_cash_kyc_policy(
        self,
        *,
        payment_attempt: PaymentAttempt,
        order: dict,
        user_id: str,
    ) -> PaymentAttempt:
        """Apply cash KYC policy with safe defaults and backward compatibility."""
        kyc_decision_service, _, _, _ = self._get_kyc_dependencies()
        branch = await self._get_branch(order.get("branchId"))
        if not settings.cash_kyc_feature_enabled:
            payment_attempt.status = PaymentAttemptStatus.AWAITING_DELIVERY
            payment_attempt.kycRequired = False
            payment_attempt.kycEvalStatus = "not_required"
            payment_attempt.cashCoverageStatus = "eligible_uncovered"
            return payment_attempt

        cash_kyc_enabled = bool((branch or {}).get("cashKycEnabled", False))
        policy_version = (branch or {}).get("cashKycPolicyVersion", "cash-kyc-v1")

        if not cash_kyc_enabled:
            payment_attempt.status = PaymentAttemptStatus.AWAITING_DELIVERY
            payment_attempt.kycRequired = False
            payment_attempt.kycEvalStatus = "not_required"
            payment_attempt.cashCoverageStatus = "eligible_uncovered"
            return payment_attempt

        global_approved = await kyc_decision_service.get_global_approved(
            customer_id=user_id
        )
        if global_approved:
            payment_attempt.status = PaymentAttemptStatus.AWAITING_DELIVERY
            payment_attempt.kycRequired = True
            payment_attempt.kycEvalStatus = "approved"
            payment_attempt.cashCoverageStatus = "eligible_covered"
            payment_attempt.latestKycVerificationId = global_approved.id
            payment_attempt.kycDecisionAt = datetime.utcnow()
            return payment_attempt

        payment_attempt.status = PaymentAttemptStatus.AWAITING_KYC
        payment_attempt.kycRequired = True
        payment_attempt.kycEvalStatus = "pending_evidence"
        payment_attempt.cashCoverageStatus = "blocked"
        payment_attempt.kycDecisionAt = datetime.utcnow()
        return payment_attempt

    async def get_cash_kyc_policy(self, order_id: str, user_id: str) -> dict:
        """Return cash KYC policy for a given order and authenticated customer."""
        order = await self._get_order(order_id)
        if not order:
            raise ValueError("Pedido no encontrado")
        if str(order.get("customerId")) != str(user_id):
            raise ValueError("No autorizado")

        branch = await self._get_branch(order.get("branchId")) or {}
        required = bool(
            settings.cash_kyc_feature_enabled and branch.get("cashKycEnabled", False)
        )
        min_conf = float(
            branch.get("cashKycMinConfidence", settings.cash_kyc_default_min_confidence)
        )
        ttl_days = int(branch.get("cashKycTtlDays", settings.cash_kyc_default_ttl_days))
        policy_version = branch.get("cashKycPolicyVersion", "cash-kyc-v1")

        return {
            "kycRequired": required,
            "policyVersion": policy_version,
            "minConfidence": min_conf,
            "ttlDays": ttl_days,
            "allowCashNow": not required,
            "appCoversCashNow": False,
        }

    @staticmethod
    def _normalize_s3_key(ref: str) -> str:
        if ref.startswith("s3://"):
            without_scheme = ref[len("s3://") :]
            if "/" in without_scheme:
                return without_scheme.split("/", 1)[1]
            return without_scheme
        return ref.lstrip("/")

    @staticmethod
    def _guess_mime_from_ref(ref: str) -> str:
        guessed, _ = mimetypes.guess_type(ref)
        return guessed or "image/jpeg"

    @classmethod
    def _exigir_evidencia_propia(cls, ref: str, user_id: str) -> None:
        """La evidencia KYC tiene que ser una foto subida por el propio usuario.

        El backend lee la clave que manda el cliente: con la de otra persona se podía pasar
        su verificación. Vale kyc/evidence/ (/upload/kyc/evidence) y, por las apps ya
        publicadas, users/avatars/ (iOS subía la evidencia por el endpoint de avatares).
        """
        key = cls._normalize_s3_key(ref or "")
        if not (
            clave_en_carpeta(key, "kyc/evidence", str(user_id))
            or clave_en_carpeta(key, "users/avatars", str(user_id))
        ):
            raise ValueError("EVIDENCE_NOT_FOUND")

    def _load_s3_bytes_from_ref(self, ref: str) -> bytes:
        key = self._normalize_s3_key(ref)
        s3 = get_s3_client()
        obj = s3.get_object(Bucket=settings.s3_bucket_name, Key=key)
        body = obj.get("Body")
        return body.read() if body else b""

    async def get_cash_kyc_policy_by_merchant(
        self,
        *,
        merchant_id: str,
        user_id: str,
        branch_id: Optional[str] = None,
    ) -> dict:
        """Return cash KYC policy for a merchant/branch without requiring an order."""
        user = await self._get_user(user_id)
        if not user:
            raise ValueError("Usuario no encontrado")

        business = await businesses_repo.get_by_id(merchant_id)
        if not business:
            raise ValueError("Merchant no encontrado")

        ctx = await self._resolve_cash_kyc_policy_context(
            merchant_id=merchant_id, branch_id=branch_id
        )
        return {
            "kycRequired": ctx["required"],
            "policyVersion": ctx["policyVersion"],
            "minConfidence": ctx["minConfidence"],
            "ttlDays": ctx["ttlDays"],
            "allowCashNow": not ctx["required"],
            "appCoversCashNow": False,
        }

    async def get_cash_kyc_status(self, payment_attempt_id: str, user_id: str) -> dict:
        """Get KYC status and effective cash/covers flags for an attempt."""
        _, kyc_verifications_repo, _, _ = self._get_kyc_dependencies()
        attempt = await self.get_payment_attempt(payment_attempt_id, user_id)
        verification = None
        if attempt.latestKycVerificationId:
            verification = await kyc_verifications_repo.get_by_id(
                str(attempt.latestKycVerificationId)
            )

        allow_cash = attempt.cashCoverageStatus in {
            "eligible_covered",
            "eligible_uncovered",
        }
        app_covers = attempt.cashCoverageStatus == "eligible_covered"
        return {
            "paymentAttemptId": str(attempt.id),
            "verificationId": str(attempt.latestKycVerificationId)
            if attempt.latestKycVerificationId
            else None,
            "kycEvalStatus": attempt.kycEvalStatus,
            "cashCoverageStatus": attempt.cashCoverageStatus,
            "allowCash": allow_cash,
            "appCoversCash": app_covers,
            "reasonCodes": verification.reasonCodes if verification else [],
            "nextAction": "continue_cash_flow" if allow_cash else "start_kyc",
            "expiresAt": verification.expiresAt if verification else None,
            "providerError": verification.lastError if verification else None,
            "providerErrorCode": self._map_provider_error_code(
                verification.lastError if verification else None
            ),
        }

    async def get_cash_kyc_status_by_account(
        self,
        *,
        merchant_id: str,
        user_id: str,
        branch_id: Optional[str] = None,
        customer_id: Optional[str] = None,
    ) -> dict:
        """Get KYC status for a customer scoped by merchant, independent from checkout."""
        _, kyc_verifications_repo, _, _ = self._get_kyc_dependencies()
        target_customer_id = customer_id or user_id
        is_self_lookup = str(target_customer_id) == str(user_id)

        if not customer_id:
            has_business_access, _ = await access_checker.check_business_access(
                user_id, merchant_id
            )
            if has_business_access:
                raise ValueError(
                    "customerId es requerido para consultar KYC de un cliente desde negocio"
                )

        if not is_self_lookup:
            has_business_access, error = await access_checker.check_business_access(
                user_id, merchant_id
            )
            if not has_business_access:
                raise ValueError(error or "No autorizado para consultar KYC del cliente")

            if branch_id:
                has_branch_access, branch_error = await access_checker.check_branch_access(
                    user_id, branch_id
                )
                if not has_branch_access:
                    raise ValueError(
                        branch_error or "No autorizado para consultar KYC en esta sucursal"
                    )

            has_relationship = await self._customer_has_order_with_merchant(
                customer_id=target_customer_id,
                merchant_id=merchant_id,
                branch_id=branch_id,
            )
            if not has_relationship:
                raise ValueError("No hay relación cliente-negocio para consultar este KYC")

        global_approved = await kyc_verifications_repo.get_global_approved(
            customer_id=target_customer_id,
        )
        if global_approved:
            provider_error = getattr(global_approved, "lastError", None)
            return {
                "merchantId": merchant_id,
                "branchId": branch_id,
                "verificationId": str(global_approved.id),
                "kycEvalStatus": "approved",
                "cashCoverageStatus": "eligible_covered",
                "allowCash": True,
                "appCoversCash": True,
                "reasonCodes": global_approved.reasonCodes or [],
                "nextAction": "continue_cash_flow",
                "expiresAt": global_approved.expiresAt,
                "providerError": provider_error,
                "providerErrorCode": self._map_provider_error_code(provider_error),
            }

        latest = await kyc_verifications_repo.get_latest_global_by_customer(
            customer_id=target_customer_id,
        )
        latest_status = latest.status if latest else "pending_evidence"
        return {
            "merchantId": merchant_id,
            "branchId": branch_id,
            "verificationId": str(latest.id) if latest else None,
            "kycEvalStatus": latest_status,
            "cashCoverageStatus": "blocked",
            "allowCash": False,
            "appCoversCash": False,
            "reasonCodes": latest.reasonCodes if latest else [],
            "nextAction": "start_kyc" if not latest else "retry_or_provide_evidence",
            "expiresAt": latest.expiresAt if latest else None,
            "providerError": latest.lastError if latest else None,
            "providerErrorCode": self._map_provider_error_code(
                latest.lastError if latest else None
            ),
        }

    async def get_global_cash_kyc_status(self, *, user_id: str) -> dict:
        """Get global account KYC status (merchant-independent)."""
        _, kyc_verifications_repo, _, _ = self._get_kyc_dependencies()
        global_approved = await kyc_verifications_repo.get_global_approved(
            customer_id=user_id
        )
        if global_approved:
            provider_error = getattr(global_approved, "lastError", None)
            return {
                "verificationId": str(global_approved.id),
                "kycEvalStatus": "approved",
                "cashCoverageStatus": "eligible_covered",
                "allowCash": True,
                "appCoversCash": True,
                "reasonCodes": global_approved.reasonCodes or [],
                "nextAction": "continue_cash_flow",
                "expiresAt": global_approved.expiresAt,
                "providerError": provider_error,
                "providerErrorCode": self._map_provider_error_code(provider_error),
            }

        latest = await kyc_verifications_repo.get_latest_global_by_customer(
            customer_id=user_id
        )
        latest_status = latest.status if latest else "pending_evidence"
        return {
            "verificationId": str(latest.id) if latest else None,
            "kycEvalStatus": latest_status,
            "cashCoverageStatus": "blocked",
            "allowCash": False,
            "appCoversCash": False,
            "reasonCodes": latest.reasonCodes if latest else [],
            "nextAction": "start_kyc" if not latest else "retry_or_provide_evidence",
            "expiresAt": latest.expiresAt if latest else None,
            "providerError": latest.lastError if latest else None,
            "providerErrorCode": self._map_provider_error_code(
                latest.lastError if latest else None
            ),
        }

    async def start_cash_kyc_evaluation(
        self,
        *,
        payment_attempt_id: str,
        user_id: str,
        identity_document_front_ref: str,
        selfie_live_ref: str,
        device_context: dict,
    ) -> dict:
        """Start KYC evaluation for a cash payment attempt."""
        (
            kyc_decision_service,
            _kyc_verifications_repo,
            kyc_audit_events_repo,
            kyc_notification_service,
        ) = self._get_kyc_dependencies()
        attempt = await self.payment_attempts_repo.get_by_id(payment_attempt_id)
        if not attempt:
            raise ValueError("Intento de pago no encontrado")
        order = await self._get_order(attempt.orderId)
        if not order or str(order.get("customerId")) != str(user_id):
            raise ValueError("No autorizado")
        if attempt.status not in {
            PaymentAttemptStatus.AWAITING_KYC,
            PaymentAttemptStatus.AWAITING_DELIVERY,
        }:
            raise ValueError(f"Estado no válido para KYC: {attempt.status}")

        branch = await self._get_branch(order.get("branchId")) or {}
        if not bool(branch.get("cashKycEnabled", False)):
            return {
                "verificationId": "",
                "kycEvalStatus": "not_required",
                "cashCoverageStatus": "eligible_uncovered",
                "allowCash": True,
                "appCoversCash": False,
                "nextAction": "continue_cash_uncovered",
                "correlationId": "",
                "reasonCodes": [],
            }

        evidence_refs = [
            {"type": "identity_document_front", "ref": identity_document_front_ref},
            {"type": "selfie_live", "ref": selfie_live_ref},
        ]

        self._exigir_evidencia_propia(identity_document_front_ref, user_id)
        self._exigir_evidencia_propia(selfie_live_ref, user_id)
        identity_document_front_bytes = self._load_s3_bytes_from_ref(
            identity_document_front_ref
        )
        selfie_with_id_bytes = self._load_s3_bytes_from_ref(selfie_live_ref)
        if not identity_document_front_bytes or not selfie_with_id_bytes:
            raise ValueError("EVIDENCE_NOT_FOUND")

        result = await kyc_decision_service.evaluate_global_cash_kyc_with_images(
            customer_id=user_id,
            policy_version=settings.cash_kyc_global_policy_version,
            min_confidence=settings.cash_kyc_default_min_confidence,
            ttl_days=settings.cash_kyc_default_ttl_days,
            evidence_refs=evidence_refs,
            device_context=device_context,
            selfie_with_id_bytes=selfie_with_id_bytes,
            selfie_with_id_mime_type=self._guess_mime_from_ref(selfie_live_ref),
            identity_document_front_bytes=identity_document_front_bytes,
            identity_document_front_mime_type=self._guess_mime_from_ref(
                identity_document_front_ref
            ),
        )

        new_attempt_status = (
            PaymentAttemptStatus.AWAITING_DELIVERY
            if result["kyc_eval_status"] == "approved"
            else PaymentAttemptStatus.AWAITING_KYC
        )
        await self.payment_attempts_repo.update_status(
            payment_attempt_id,
            new_attempt_status,
        )
        await self.payment_attempts_repo.update_kyc_state(
            payment_attempt_id,
            kyc_required=True,
            kyc_eval_status=result["kyc_eval_status"],
            cash_coverage_status=result["cash_coverage_status"],
            latest_kyc_verification_id=result["verification_id"],
            kyc_failure_code=result.get("provider_error"),
        )

        await kyc_audit_events_repo.append(
            entity_type="kyc_verification",
            entity_id=result["verification_id"],
            event_type="kyc_evaluated",
            actor_type="customer",
            actor_id=user_id,
            payload={
                "kycEvalStatus": result["kyc_eval_status"],
                "cashCoverageStatus": result["cash_coverage_status"],
            },
        )

        await kyc_notification_service.notify_merchant(
            kyc_verification_id=result["verification_id"],
            branch_id=str(order.get("branchId")),
            event_type="kyc_evaluated",
            title="Actualización KYC pago en efectivo",
            body=f"Estado KYC: {result['kyc_eval_status']}",
            data={
                "type": "cash_kyc_status",
                "payment_attempt_id": str(attempt.id),
                "verification_id": result["verification_id"],
                "kyc_eval_status": result["kyc_eval_status"],
            },
        )

        return {
            "verificationId": result["verification_id"],
            "kycEvalStatus": result["kyc_eval_status"],
            "cashCoverageStatus": result["cash_coverage_status"],
            "allowCash": result["cash_coverage_status"]
            in {"eligible_covered", "eligible_uncovered"},
            "appCoversCash": result["cash_coverage_status"] == "eligible_covered",
            "nextAction": result["next_action"],
            "correlationId": result["correlation_id"],
            "reasonCodes": result.get("reason_codes", []),
            "providerError": result.get("provider_error"),
            "providerErrorCode": result.get("error_code"),
        }

    async def start_cash_kyc_evaluation_by_account(
        self,
        *,
        merchant_id: str,
        user_id: str,
        branch_id: Optional[str],
        identity_document_front_ref: str,
        selfie_live_ref: str,
        device_context: dict,
    ) -> dict:
        """Start KYC evaluation from account/profile flow without payment attempt."""
        (
            kyc_decision_service,
            _kyc_verifications_repo,
            kyc_audit_events_repo,
            _kyc_notification_service,
        ) = self._get_kyc_dependencies()

        evidence_refs = [
            {"type": "identity_document_front", "ref": identity_document_front_ref},
            {"type": "selfie_live", "ref": selfie_live_ref},
        ]

        self._exigir_evidencia_propia(identity_document_front_ref, user_id)
        self._exigir_evidencia_propia(selfie_live_ref, user_id)
        identity_document_front_bytes = self._load_s3_bytes_from_ref(
            identity_document_front_ref
        )
        selfie_with_id_bytes = self._load_s3_bytes_from_ref(selfie_live_ref)
        if not identity_document_front_bytes or not selfie_with_id_bytes:
            raise ValueError("EVIDENCE_NOT_FOUND")

        result = await kyc_decision_service.evaluate_global_cash_kyc_with_images(
            customer_id=user_id,
            policy_version=settings.cash_kyc_global_policy_version,
            min_confidence=settings.cash_kyc_default_min_confidence,
            ttl_days=settings.cash_kyc_default_ttl_days,
            evidence_refs=evidence_refs,
            device_context=device_context,
            selfie_with_id_bytes=selfie_with_id_bytes,
            selfie_with_id_mime_type=self._guess_mime_from_ref(selfie_live_ref),
            identity_document_front_bytes=identity_document_front_bytes,
            identity_document_front_mime_type=self._guess_mime_from_ref(
                identity_document_front_ref
            ),
        )

        await kyc_audit_events_repo.append(
            entity_type="kyc_verification",
            entity_id=result["verification_id"],
            event_type="kyc_evaluated",
            actor_type="customer",
            actor_id=user_id,
            payload={
                "source": "global_account",
                "merchantId": merchant_id,
                "branchId": branch_id,
                "kycEvalStatus": result["kyc_eval_status"],
                "cashCoverageStatus": result["cash_coverage_status"],
            },
        )

        return {
            "verificationId": result["verification_id"],
            "kycEvalStatus": result["kyc_eval_status"],
            "cashCoverageStatus": result["cash_coverage_status"],
            "allowCash": result["cash_coverage_status"]
            in {"eligible_covered", "eligible_uncovered"},
            "appCoversCash": result["cash_coverage_status"] == "eligible_covered",
            "nextAction": result["next_action"],
            "correlationId": result["correlation_id"],
            "reasonCodes": result.get("reason_codes", []),
            "providerError": result.get("provider_error"),
            "providerErrorCode": result.get("error_code"),
        }

    async def start_global_cash_kyc_evaluation(
        self,
        *,
        user_id: str,
        identity_document_front_ref: str,
        selfie_with_id_ref: str,
        device_context: dict,
    ) -> dict:
        """Merchant-independent global account KYC evaluation."""
        return await self.start_cash_kyc_evaluation_by_account(
            merchant_id="global",
            user_id=user_id,
            branch_id=None,
            identity_document_front_ref=identity_document_front_ref,
            selfie_live_ref=selfie_with_id_ref,
            device_context=device_context,
        )

    async def retry_cash_kyc_evaluation(
        self, verification_id: str, user_id: str
    ) -> dict:
        _, kyc_verifications_repo, _, _ = self._get_kyc_dependencies()
        verification = await kyc_verifications_repo.get_by_id(verification_id)
        if not verification:
            raise ValueError("Verificación KYC no encontrada")
        if not verification.paymentAttemptId:
            raise ValueError("RETRY_NOT_SUPPORTED_FOR_ACCOUNT_VERIFICATION")
        attempt = await self.payment_attempts_repo.get_by_id(
            str(verification.paymentAttemptId)
        )
        if not attempt:
            raise ValueError("Intento de pago no encontrado")
        order = await self._get_order(attempt.orderId)
        if not order or str(order.get("customerId")) != str(user_id):
            raise ValueError("No autorizado")

        if verification.retryCount >= settings.cash_kyc_max_auto_retries:
            raise ValueError("MAX_RETRIES_REACHED")

        await kyc_verifications_repo.increment_retry(verification_id, "MANUAL_RETRY")
        if not verification.evidenceRefs or len(verification.evidenceRefs) < 2:
            raise ValueError("EVIDENCE_MISSING")
        identity_ref = None
        selfie_ref = None
        for item in verification.evidenceRefs:
            if item.get("type") == "identity_document_front":
                identity_ref = item.get("ref")
            elif item.get("type") == "selfie_live":
                selfie_ref = item.get("ref")
        if not identity_ref or not selfie_ref:
            raise ValueError("EVIDENCE_MISSING")

        return await self.start_cash_kyc_evaluation(
            payment_attempt_id=str(attempt.id),
            user_id=user_id,
            identity_document_front_ref=identity_ref,
            selfie_live_ref=selfie_ref,
            device_context={},
        )

    async def override_cash_kyc_decision(
        self,
        *,
        verification_id: str,
        actor_id: str,
        actor_role: str,
        decision: str,
        reason: str,
    ) -> dict:
        _, kyc_verifications_repo, kyc_audit_events_repo, _ = (
            self._get_kyc_dependencies()
        )
        if actor_role not in {"admin", "risk_admin"}:
            raise ValueError("No autorizado para override KYC")

        verification = await kyc_verifications_repo.get_by_id(verification_id)
        if not verification:
            raise ValueError("Verificación KYC no encontrada")

        if decision == "force_reevaluation":
            await kyc_verifications_repo.increment_retry(
                verification_id, "FORCE_REEVALUATION"
            )
            return {
                "verificationId": verification_id,
                "kycEvalStatus": "submitted",
                "cashCoverageStatus": "blocked",
                "allowCash": False,
                "appCoversCash": False,
                "reason": reason,
            }

        status_map = {
            "approve": ("approved", "eligible_covered"),
            "reject": ("rejected", "blocked"),
        }
        if decision not in status_map:
            raise ValueError("Decisión inválida")

        kyc_status, coverage_status = status_map[decision]
        expires_at = (
            datetime.utcnow() + timedelta(days=settings.cash_kyc_default_ttl_days)
            if decision == "approve"
            else None
        )
        await kyc_verifications_repo.update_result(
            verification_id=verification_id,
            status=kyc_status,
            verdict="valid" if decision == "approve" else "invalid",
            confidence_score=1.0 if decision == "approve" else 0.0,
            reason_codes=["MANUAL_OVERRIDE"],
            extracted_signals={"reason": reason},
            model_version="manual_override",
            evaluated_at=datetime.utcnow(),
            expires_at=expires_at,
        )
        if verification.paymentAttemptId:
            await self.payment_attempts_repo.update_kyc_state(
                str(verification.paymentAttemptId),
                kyc_required=True,
                kyc_eval_status=kyc_status,
                cash_coverage_status=coverage_status,
                latest_kyc_verification_id=verification_id,
            )
            await self.payment_attempts_repo.update_status(
                str(verification.paymentAttemptId),
                PaymentAttemptStatus.AWAITING_DELIVERY
                if decision == "approve"
                else PaymentAttemptStatus.AWAITING_KYC,
            )
        await kyc_audit_events_repo.append(
            entity_type="kyc_verification",
            entity_id=verification_id,
            event_type="kyc_override",
            actor_type=actor_role,
            actor_id=actor_id,
            payload={"decision": decision, "reason": reason},
        )
        return {
            "verificationId": verification_id,
            "kycEvalStatus": kyc_status,
            "cashCoverageStatus": coverage_status,
            "allowCash": coverage_status in {"eligible_covered", "eligible_uncovered"},
            "appCoversCash": coverage_status == "eligible_covered",
            "reason": reason,
        }

    async def _process_wallet_payment(
        self,
        payment_attempt: PaymentAttempt,
        order: dict,
        payment_method: dict,
        user_id: str,
    ) -> PaymentAttempt:
        """Process an immediate wallet payment."""
        db = get_database()

        # Get user and verify balance
        user = await self._get_user(user_id)
        if not user:
            raise ValueError("Usuario no encontrado")

        user_wallet = user.get("wallet", {"local": 0, "usd": 0})
        currency = payment_attempt.currency
        user_balance = float(user_wallet.get(currency, 0))

        if user_balance < payment_attempt.totalAmount:
            payment_attempt.status = PaymentAttemptStatus.FAILED
            payment_attempt.failedReason = "Saldo insuficiente"
            return payment_attempt

        # Get branch
        branch = await self._get_branch(order.get("branchId"))
        if not branch:
            raise ValueError("Sucursal no encontrada")

        # Get platform
        platform = await self._get_platform()

        # Calculate amounts
        amount_to_business = payment_attempt.subtotal + payment_attempt.deliveryFee
        commission = payment_attempt.commissionAmount

        # Atomic debit from user wallet
        try:
            user_id_obj = ObjectId(user_id)
        except Exception:
            user_id_obj = user_id

        result = await db.users.update_one(
            {
                "_id": user_id_obj,
                f"wallet.{currency}": {"$gte": payment_attempt.totalAmount},
            },
            {"$inc": {f"wallet.{currency}": -payment_attempt.totalAmount}},
        )

        if result.modified_count == 0:
            payment_attempt.status = PaymentAttemptStatus.FAILED
            payment_attempt.failedReason = (
                "Saldo insuficiente o modificación concurrente"
            )
            return payment_attempt

        # Credit branch wallet
        branch_id = order.get("branchId")
        await db.branches.update_one(
            {"_id": self._to_object_id(branch_id)},
            {"$inc": {f"wallet.{currency}": amount_to_business}},
        )

        # Credit platform wallet (commission)
        if commission > 0:
            await db.platform.update_one(
                {"_id": "platform"},
                {
                    "$inc": {
                        f"wallet.{currency}": commission,
                        "totalCommissionsCollected": commission
                        if currency == "usd"
                        else 0,
                    }
                },
            )

        # Create transaction records
        now = datetime.utcnow()

        # User debit transaction
        user_tx_id = ObjectId()
        user_tx = {
            "_id": user_tx_id,
            "fromOwnerId": self._to_object_id(user_id),
            "fromOwnerType": "user",
            "toOwnerId": self._to_object_id(order.get("branchId")),
            "toOwnerType": "branch",
            "amount": amount_to_business,
            "currency": currency,
            "type": "order_payment",
            "status": "completed",
            "description": f"Pago pedido #{order.get('orderNumber', '')}",
            "metadata": {
                "orderId": str(order.get("_id")),
                "paymentAttemptId": payment_attempt.id,
            },
            "createdAt": now,
            "completedAt": now,
        }
        await db.wallet_transactions.insert_one(user_tx)

        # Business credit transaction
        business_tx_id = ObjectId()
        business_tx = {
            "_id": business_tx_id,
            "fromOwnerId": self._to_object_id(user_id),
            "fromOwnerType": "user",
            "toOwnerId": self._to_object_id(order.get("branchId")),
            "toOwnerType": "branch",
            "amount": amount_to_business,
            "currency": currency,
            "type": "order_received",
            "status": "completed",
            "description": f"Recibido pedido #{order.get('orderNumber', '')}",
            "metadata": {
                "orderId": str(order.get("_id")),
                "paymentAttemptId": payment_attempt.id,
            },
            "createdAt": now,
            "completedAt": now,
        }
        await db.wallet_transactions.insert_one(business_tx)

        # Commission transaction
        commission_tx_id = ObjectId()
        if commission > 0:
            commission_tx = {
                "_id": commission_tx_id,
                "fromOwnerId": self._to_object_id(user_id),
                "fromOwnerType": "user",
                "toOwnerId": "platform",
                "toOwnerType": "platform",
                "amount": commission,
                "currency": currency,
                "type": "commission",
                "status": "completed",
                "description": f"Comisión pedido #{order.get('orderNumber', '')}",
                "metadata": {
                    "orderId": str(order.get("_id")),
                    "paymentAttemptId": payment_attempt.id,
                },
                "createdAt": now,
                "completedAt": now,
            }
            await db.wallet_transactions.insert_one(commission_tx)

        # Update platform stats
        await db.platform.update_one(
            {"_id": "platform"}, {"$inc": {"totalOrdersProcessed": 1}}
        )

        # Update payment attempt
        payment_attempt.status = PaymentAttemptStatus.COMPLETED
        payment_attempt.completedAt = now
        payment_attempt.walletTransactionId = str(user_tx_id)
        payment_attempt.businessWalletTransactionId = str(business_tx_id)
        payment_attempt.commissionTransactionId = (
            str(commission_tx_id) if commission > 0 else None
        )

        # Update order payment status
        await self._complete_order_payment(str(order.get("_id")), payment_attempt.id)

        return payment_attempt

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
        from services.orders_service import order_service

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
                AUDIENCE_CUSTOMER,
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
                AUDIENCE_BUSINESS,
                AUDIENCE_CUSTOMER,
                BUSINESS_IOS_BUNDLE_ID,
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

        # For cash payments, we need to credit the business wallet
        # The cash is physically with the delivery person, but we record it
        await self._process_cash_payment_completion(attempt, order)

        # Complete order payment
        await self._complete_order_payment(attempt.orderId, payment_attempt_id)

        return updated

    async def _process_cash_payment_completion(
        self, attempt: PaymentAttempt, order: dict
    ):
        """Process the wallet transactions for a completed cash payment."""
        db = get_database()
        now = datetime.utcnow()

        # For cash payments, we record the transaction but money flows physically
        # Create transaction records for tracking

        amount_to_business = attempt.subtotal + attempt.deliveryFee
        commission = attempt.commissionAmount
        currency = attempt.currency

        # Record business received (they'll get cash from delivery person)
        business_tx = {
            "_id": ObjectId(),
            "fromOwnerId": self._to_object_id(order.get("customerId")),
            "fromOwnerType": "user",
            "toOwnerId": self._to_object_id(order.get("branchId")),
            "toOwnerType": "branch",
            "amount": amount_to_business,
            "currency": currency,
            "type": "cash_payment",
            "status": "completed",
            "description": f"Pago efectivo pedido #{order.get('orderNumber', '')}",
            "metadata": {
                "orderId": str(order.get("_id")),
                "paymentAttemptId": attempt.id,
                "paymentMethod": "cash",
            },
            "createdAt": now,
            "completedAt": now,
        }
        await db.wallet_transactions.insert_one(business_tx)

        # Commission is owed to platform (to be settled later)
        if commission > 0:
            commission_tx = {
                "_id": ObjectId(),
                "fromOwnerId": self._to_object_id(order.get("branchId")),
                "fromOwnerType": "branch",
                "toOwnerId": "platform",
                "toOwnerType": "platform",
                "amount": commission,
                "currency": currency,
                "type": "commission_owed",
                "status": "pending",  # Will be settled when business pays platform
                "description": f"Comisión pendiente pedido #{order.get('orderNumber', '')}",
                "metadata": {
                    "orderId": str(order.get("_id")),
                    "paymentAttemptId": attempt.id,
                },
                "createdAt": now,
                "completedAt": None,
            }
            await db.wallet_transactions.insert_one(commission_tx)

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

        if method_type == "wallet":
            return await self._process_wallet_refund(attempt)
        elif method_type in ALL_DIGITAL_PROVIDERS:
            # Usa el mapa SIN gatear: un pago viejo de un proveedor hoy dormido
            # debe poder seguir reembolsándose.
            return await ALL_DIGITAL_PROVIDERS[method_type].refund(attempt)
        else:
            # Manual refunds for other methods
            return await self.payment_attempts_repo.update_status(
                payment_attempt_id,
                PaymentAttemptStatus.REFUND_PROCESSING,
            )

    async def _process_wallet_refund(self, attempt: PaymentAttempt) -> PaymentAttempt:
        """Process a wallet refund."""
        db = get_database()
        order = await self._get_order(attempt.orderId)
        now = datetime.utcnow()

        currency = attempt.currency
        refund_amount = (
            attempt.subtotal + attempt.deliveryFee
        )  # Refund without commission

        # Debit from business wallet
        try:
            branch_id = ObjectId(order.get("branchId"))
        except Exception:
            branch_id = order.get("branchId")

        result = await db.branches.update_one(
            {"_id": branch_id, f"wallet.{currency}": {"$gte": refund_amount}},
            {"$inc": {f"wallet.{currency}": -refund_amount}},
        )

        if result.modified_count == 0:
            raise ValueError("El negocio no tiene saldo suficiente para el reembolso")

        # Credit user wallet
        try:
            user_id = ObjectId(order.get("customerId"))
        except Exception:
            user_id = order.get("customerId")

        await db.users.update_one(
            {"_id": user_id}, {"$inc": {f"wallet.{currency}": refund_amount}}
        )

        # Create refund transaction
        refund_tx_id = ObjectId()
        refund_tx = {
            "_id": refund_tx_id,
            "fromOwnerId": self._to_object_id(order.get("branchId")),
            "fromOwnerType": "branch",
            "toOwnerId": self._to_object_id(order.get("customerId")),
            "toOwnerType": "user",
            "amount": refund_amount,
            "currency": currency,
            "type": "refund",
            "status": "completed",
            "description": f"Reembolso pedido #{order.get('orderNumber', '')}",
            "metadata": {
                "orderId": str(order.get("_id")),
                "paymentAttemptId": attempt.id,
                "originalAmount": attempt.totalAmount,
            },
            "createdAt": now,
            "completedAt": now,
        }
        await db.wallet_transactions.insert_one(refund_tx)

        # Update payment attempt
        return await self.payment_attempts_repo.complete_refund(
            attempt.id, refund_amount, str(refund_tx_id)
        )

    async def handle_stripe_webhook(
        self, payment_intent_id: str, event_type: str
    ) -> Optional[PaymentAttempt]:
        """
        Handle Stripe webhook for order payments.

        Delgado a StripeProvider.handle_confirmed_event — la lógica vive ahí
        (services/payments/providers/stripe_provider.py). Este método se
        mantiene con la misma firma para no tocar api/endpoints/stripe_payments.py.

        Args:
            payment_intent_id: Stripe Payment Intent ID
            event_type: Stripe event type
        """
        return await ALL_DIGITAL_PROVIDERS["stripe"].handle_confirmed_event(
            {"payment_intent_id": payment_intent_id, "event_type": event_type}
        )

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

        # If Stripe, cancel the Payment Intent
        if attempt.stripePaymentIntentId:
            try:
                await asyncio.to_thread(
                    stripe.PaymentIntent.cancel, attempt.stripePaymentIntentId
                )
            except stripe.error.StripeError as e:
                logger.warning(f"Could not cancel Stripe PI: {e}")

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
        from services.orders_service import order_service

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
