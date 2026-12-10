"""Service helpers for validating payment evidence via the vision model (OCR)."""
from __future__ import annotations

from datetime import datetime
from typing import Optional

from pydantic import BaseModel

from domain.models import SmsOcr
from repositories import payments_repo
from services.ia_service import IAResponseError, generate_json


class PaymentOcrResponse(BaseModel):
    """Structured response expected from the OCR model."""

    quien_envio: str
    banco: str
    fecha: datetime
    es_mensaje_banco: bool
    cantidad_transferida: float
    numero_transferencia: str
    primeros_4_tarjeta: str
    ultimos_4_tarjeta: str

    class Config:
        json_encoders = {datetime: lambda v: v.isoformat()}


class PaymentValidationResult(BaseModel):
    """Normalized result returned by the validation service."""

    matched: bool
    message: str
    detected_transfer_id: str
    extracted_data: PaymentOcrResponse
    saved_payment: Optional[SmsOcr] = None

    class Config:
        json_encoders = {datetime: lambda v: v.isoformat()}


async def _extract_payment_data(
    *, file_bytes: bytes, content_type: str, model_name: Optional[str]
) -> PaymentOcrResponse:
    """Send the image bytes to the vision model and parse the structured response."""
    prompt = """Analiza esta captura de pantalla de un SMS bancario y extrae la siguiente información en formato JSON:

- quien_envio: Remitente del SMS (nombre o número)
- banco: Nombre del banco que envió el mensaje
- fecha: Fecha de la transferencia (formato ISO 8601)
- es_mensaje_banco: true si es un mensaje auténtico de un banco, false si no lo parece
- cantidad_transferida: Monto numérico de la transferencia (solo el número, sin símbolos de moneda)
- numero_transferencia: Número de referencia o ID de la transferencia
- primeros_4_tarjeta: Primeros 4 dígitos de la tarjeta mencionada
- ultimos_4_tarjeta: Últimos 4 dígitos de la tarjeta mencionada

Si algún campo no está disponible en la imagen, usa valores por defecto razonables:
- Para strings: "N/A"
- Para números: 0.0
- Para fecha: usa la fecha actual
- Para es_mensaje_banco: false si no estás seguro
"""

    try:
        ocr_data = await generate_json(
            PaymentOcrResponse,
            [prompt, (file_bytes, content_type)],
            model=model_name,
            temperature=0.0,
        )
    except IAResponseError as exc:
        raise ValueError(f"Error al validar los datos de la IA: {exc}") from exc

    if not ocr_data.es_mensaje_banco:
        raise ValueError("La imagen no parece ser un SMS bancario válido")

    return ocr_data


async def validate_payment_image_with_transfer_id(
    *,
    file_bytes: bytes,
    content_type: str,
    transfer_id: str,
    model_name: Optional[str] = None,
) -> PaymentValidationResult:
    """
    Validate a payment evidence image and persist it only if the transfer ID matches.

    Args:
        file_bytes: Raw bytes of the uploaded image.
        content_type: Mime type of the uploaded image.
        transfer_id: Transfer ID provided by the client for comparison.
        model_name: Optional model override (defaults to settings.ia_model).

    Returns:
        PaymentValidationResult with the comparison outcome and persisted record, if any.
    """
    if not file_bytes:
        raise ValueError("El archivo recibido está vacío")

    transfer_id_normalized = transfer_id.strip()
    if not transfer_id_normalized:
        raise ValueError("El id de transferencia no puede estar vacío")

    ocr_data = await _extract_payment_data(
        file_bytes=file_bytes, content_type=content_type, model_name=model_name
    )

    detected_transfer_id = (ocr_data.numero_transferencia or "").strip()
    matched = detected_transfer_id == transfer_id_normalized

    saved_payment: Optional[SmsOcr] = None
    if matched:
        payment_payload = ocr_data.model_dump()
        payment_payload["createdAt"] = datetime.utcnow()
        saved_payment = await payments_repo.create(payment_payload)

    message = (
        "El id de transferencia coincide y el pago fue almacenado."
        if matched
        else "El id de transferencia no coincide; no se guardó el pago."
    )

    return PaymentValidationResult(
        matched=matched,
        message=message,
        detected_transfer_id=detected_transfer_id,
        extracted_data=ocr_data,
        saved_payment=saved_payment,
    )
