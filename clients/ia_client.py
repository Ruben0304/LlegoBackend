"""Cliente de IA: API compatible con OpenAI (oMLX en el Mac Studio, el mismo que usa SunCar).

Dos clientes del SDK `openai` sobre la misma configuración:
- asíncrono, para los resolvers y servicios `async` (chat, visión, JSON);
- síncrono, para los embeddings, que el código llama desde `asyncio.to_thread`.
"""
from typing import Optional

from openai import AsyncOpenAI, OpenAI

from core.config import settings

_async_client: Optional[AsyncOpenAI] = None
_sync_client: Optional[OpenAI] = None


def connect_to_ia() -> None:
    """Crea los clientes. No hace red: un oMLX caído no debe impedir arrancar el backend."""
    global _async_client, _sync_client
    kwargs = dict(
        base_url=settings.ia_base_url,
        # El SDK exige una clave no vacía; un oMLX sin clave la ignora.
        api_key=settings.ia_api_key or "sin-clave",
        timeout=settings.ia_timeout_s,
        max_retries=0,  # los reintentos los decide cada servicio (KYC tiene su política)
    )
    _async_client = AsyncOpenAI(**kwargs)
    _sync_client = OpenAI(**kwargs)
    print(f"✓ Cliente de IA listo ({settings.ia_base_url}, modelo: {settings.ia_model})")


async def close_ia_connection() -> None:
    global _async_client, _sync_client
    if _async_client is not None:
        await _async_client.close()
    if _sync_client is not None:
        _sync_client.close()
    _async_client = None
    _sync_client = None
    print("✓ Cliente de IA cerrado")


def get_ia_client() -> AsyncOpenAI:
    if _async_client is None:
        raise RuntimeError("Cliente de IA no inicializado. Llama a connect_to_ia() primero.")
    return _async_client


def get_ia_sync_client() -> OpenAI:
    if _sync_client is None:
        raise RuntimeError("Cliente de IA no inicializado. Llama a connect_to_ia() primero.")
    return _sync_client
