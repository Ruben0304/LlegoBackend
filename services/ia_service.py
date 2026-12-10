"""Llamadas a la IA (API compatible con OpenAI) que devuelven JSON validado.

Gemini aplicaba `response_schema` en el servidor. Con Gemma en oMLX el modo estricto
(`response_format=json_schema`) no es fiable: en las pruebas 2 de 3 respuestas salieron
inválidas (caracteres de control o espacios hasta agotar los tokens). Por eso aquí:

1. el esquema JSON va en el prompt del sistema y se pide "solo JSON";
2. la respuesta se parsea con tolerancia (quita ```json y texto alrededor);
3. se valida con el modelo pydantic y, si falla, se reintenta contando al modelo el error.
"""
from __future__ import annotations

import base64
import json
import logging
import re
from dataclasses import dataclass, field
from typing import Any, AsyncIterator, Dict, List, Optional, Type, TypeVar, Union

from pydantic import BaseModel, ValidationError

from clients.ia_client import get_ia_client
from core.config import settings

logger = logging.getLogger(__name__)

T = TypeVar("T", bound=BaseModel)

# Parte de un mensaje: texto suelto o imagen (bytes + mime type).
ImagePart = tuple[bytes, str]
Part = Union[str, ImagePart]


class IAResponseError(ValueError):
    """La IA respondió, pero no con un JSON que cumpla el esquema tras los reintentos."""


def image_part(data: bytes, mime_type: str) -> dict[str, Any]:
    """Imagen en el formato de contenido de la API de chat (data URL base64)."""
    b64 = base64.b64encode(data).decode("ascii")
    return {"type": "image_url", "image_url": {"url": f"data:{mime_type};base64,{b64}"}}


def _content(parts: List[Part]) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for part in parts:
        if isinstance(part, str):
            out.append({"type": "text", "text": part})
        else:
            out.append(image_part(*part))
    return out


_FENCE = re.compile(r"```(?:json)?\s*(.*?)```", re.DOTALL | re.IGNORECASE)


def extract_json(text: str) -> str:
    """Devuelve el JSON dentro de la respuesta: quita fences ``` y texto sobrante."""
    text = (text or "").strip()
    fenced = _FENCE.search(text)
    if fenced:
        text = fenced.group(1).strip()
    starts = [i for i in (text.find("{"), text.find("[")) if i != -1]
    if not starts:
        return text
    start = min(starts)
    end = max(text.rfind("}"), text.rfind("]"))
    return text[start : end + 1] if end > start else text[start:]


def _schema_instruction(model_cls: Type[BaseModel]) -> str:
    schema = json.dumps(model_cls.model_json_schema(), ensure_ascii=False)
    return (
        "Responde ÚNICAMENTE con un objeto JSON válido, sin texto antes ni después y sin "
        "bloques de código. Debe cumplir este esquema JSON (los números van como números, "
        f"sin símbolos de moneda ni comillas):\n{schema}"
    )


async def generate_json(
    model_cls: Type[T],
    parts: List[Part],
    *,
    system: Optional[str] = None,
    temperature: float = 0.1,
    model: Optional[str] = None,
    max_tokens: int = 4096,
    attempts: int = 3,
) -> T:
    """Pide a la IA un JSON que cumpla `model_cls` y lo devuelve ya validado.

    Los errores de red/servidor del SDK (`openai.APIError` y derivados) se propagan sin
    tocar para que cada llamador aplique su política de reintentos; solo se reintenta aquí
    cuando la respuesta llega pero no es JSON válido para el esquema.
    """
    client = get_ia_client()
    system_text = f"{system}\n\n{_schema_instruction(model_cls)}" if system else _schema_instruction(model_cls)
    messages: list[dict[str, Any]] = [
        {"role": "system", "content": system_text},
        {"role": "user", "content": _content(parts)},
    ]
    last_error = ""
    for attempt in range(1, attempts + 1):
        response = await client.chat.completions.create(
            model=model or settings.ia_model,
            messages=messages,
            temperature=temperature,
            max_tokens=max_tokens,
        )
        raw = response.choices[0].message.content or ""
        try:
            return model_cls.model_validate_json(extract_json(raw))
        except (ValidationError, ValueError) as exc:
            last_error = str(exc)[:400]
            logger.warning("ia_json_invalid attempt=%s/%s model=%s error=%s", attempt, attempts, model_cls.__name__, last_error)
            messages = messages + [
                {"role": "assistant", "content": raw[:2000]},
                {
                    "role": "user",
                    "content": f"Tu respuesta no es válida: {last_error}\nCorrígela y responde solo con el JSON.",
                },
            ]
    raise IAResponseError(f"validation failed: la IA no devolvió un JSON válido tras {attempts} intentos: {last_error}")



# --------------------------------------------------------------------------- #
# Chat libre, llamadas a herramientas y streaming (formato OpenAI)
# --------------------------------------------------------------------------- #

@dataclass
class ToolCall:
    """Llamada a una herramienta pedida por el modelo (`input` ya viene como dict)."""

    id: str
    name: str
    input: Dict[str, Any] = field(default_factory=dict)


@dataclass
class ChatTurn:
    """Un turno del modelo: texto y/o llamadas a herramientas.

    `message` es el mensaje del asistente en formato OpenAI, listo para añadir al historial
    antes de los mensajes `role=tool` con los resultados.
    """

    text: str
    tool_calls: List[ToolCall]
    message: Dict[str, Any]


def to_openai_tools(tools: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """Convierte herramientas `{name, description, input_schema}` al formato `function` de OpenAI."""
    return [
        {
            "type": "function",
            "function": {
                "name": t["name"],
                "description": t.get("description", ""),
                "parameters": t.get("input_schema") or {"type": "object", "properties": {}},
            },
        }
        for t in tools
    ]


def tool_result_message(call_id: str, content: str) -> Dict[str, Any]:
    """Mensaje con el resultado de una herramienta, para devolvérselo al modelo."""
    return {"role": "tool", "tool_call_id": call_id, "content": content}


_THINK = re.compile(r"<think>.*?</think>", re.DOTALL | re.IGNORECASE)


def strip_reasoning(text: str) -> str:
    """Quita bloques <think>…</think> si el modelo los deja en el texto (oMLX suele separarlos)."""
    return _THINK.sub("", text or "").strip()


def _with_system(messages: List[Dict[str, Any]], system: Optional[str]) -> List[Dict[str, Any]]:
    return ([{"role": "system", "content": system}] if system else []) + list(messages)


def _parse_arguments(raw: Optional[str]) -> Dict[str, Any]:
    if not raw:
        return {}
    try:
        data = json.loads(raw)
    except ValueError:
        try:
            data = json.loads(extract_json(raw))
        except ValueError:
            logger.warning("ia_tool_arguments_invalid raw=%r", raw[:200])
            return {}
    return data if isinstance(data, dict) else {}


async def chat_text(
    messages: List[Dict[str, Any]],
    *,
    system: Optional[str] = None,
    temperature: float = 0.5,
    max_tokens: int = 1024,
    model: Optional[str] = None,
) -> str:
    """Respuesta de texto libre. Los errores del SDK se propagan (cada llamador decide)."""
    response = await get_ia_client().chat.completions.create(
        model=model or settings.ia_model,
        messages=_with_system(messages, system),
        temperature=temperature,
        max_tokens=max_tokens,
    )
    return strip_reasoning(response.choices[0].message.content or "")


async def chat_turn(
    messages: List[Dict[str, Any]],
    tools: List[Dict[str, Any]],
    *,
    system: Optional[str] = None,
    temperature: float = 0.0,
    max_tokens: int = 1024,
    tool_choice: str = "auto",
    model: Optional[str] = None,
) -> ChatTurn:
    """Un turno con herramientas (sin streaming): el modelo responde o pide llamarlas.

    `tools` va en formato `{name, description, input_schema}` y se convierte aquí.
    """
    response = await get_ia_client().chat.completions.create(
        model=model or settings.ia_model,
        messages=_with_system(messages, system),
        tools=to_openai_tools(tools),
        tool_choice=tool_choice,
        temperature=temperature,
        max_tokens=max_tokens,
    )
    msg = response.choices[0].message
    calls = [
        ToolCall(id=tc.id, name=tc.function.name, input=_parse_arguments(tc.function.arguments))
        for tc in (msg.tool_calls or [])
    ]
    message: Dict[str, Any] = {"role": "assistant", "content": msg.content or None}
    if msg.tool_calls:
        message["tool_calls"] = [
            {
                "id": tc.id,
                "type": "function",
                "function": {"name": tc.function.name, "arguments": tc.function.arguments or "{}"},
            }
            for tc in msg.tool_calls
        ]
    return ChatTurn(text=strip_reasoning(msg.content or ""), tool_calls=calls, message=message)


async def stream_text(
    messages: List[Dict[str, Any]],
    *,
    system: Optional[str] = None,
    temperature: float = 0.7,
    max_tokens: int = 900,
    tools: Optional[List[Dict[str, Any]]] = None,
    tool_choice: Optional[str] = None,
    model: Optional[str] = None,
) -> AsyncIterator[str]:
    """Texto de la respuesta en trozos, según llega. El razonamiento (campo aparte) no se emite."""
    kwargs: Dict[str, Any] = {}
    if tools:
        kwargs["tools"] = to_openai_tools(tools)
        if tool_choice:
            kwargs["tool_choice"] = tool_choice
    stream = await get_ia_client().chat.completions.create(
        model=model or settings.ia_model,
        messages=_with_system(messages, system),
        temperature=temperature,
        max_tokens=max_tokens,
        stream=True,
        **kwargs,
    )
    in_think = False
    async for chunk in stream:
        if not chunk.choices:
            continue
        piece = chunk.choices[0].delta.content
        if not piece:
            continue
        # Defensa: si el modelo mete <think> en el contenido, no se envía al usuario.
        if "<think>" in piece.lower():
            in_think = True
        if in_think:
            if "</think>" in piece.lower():
                in_think = False
                piece = piece.split("</think>", 1)[-1] if "</think>" in piece else ""
            else:
                continue
        if piece:
            yield piece
