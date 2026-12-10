"""KYC de pagos en efectivo: política, estado, evaluación y decisión manual."""

import logging
import mimetypes
from datetime import datetime, timedelta
from typing import Any, Dict, Optional
from clients.s3_client import get_s3_client
from core.config import settings
from domain.payments import PaymentAttempt, PaymentAttemptStatus
from repositories import (
    branches_repo,
    businesses_repo,
)
from services.access.access_checker import access_checker
from utils.s3 import clave_en_carpeta

logger = logging.getLogger(__name__)


class CashKycMixin:
    """KYC de pagos en efectivo: política, estado, evaluación y decisión manual."""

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
