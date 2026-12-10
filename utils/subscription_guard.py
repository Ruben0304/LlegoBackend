"""Revalidacion periodica de acceso en subscriptions de larga duracion.

El acceso se comprueba al abrir el WebSocket, pero la conexion puede durar horas:
si despues le quitan a alguien el rol o la sucursal, seguiria recibiendo eventos
hasta cerrar. `SubscriptionRevalidator` repite la comprobacion cada
`interval` segundos (por conexion y en memoria: no depende del numero de
workers, solo lee Mongo) y corta el stream con `SubscriptionAccessRevoked`.
"""
import asyncio
import time
from typing import Awaitable, Callable, Optional

# Maximo que puede seguir recibiendo eventos alguien a quien le quitan el acceso.
REVALIDATION_INTERVAL_SECONDS = 60.0


class SubscriptionAccessRevoked(Exception):
    """El usuario ya no tiene acceso a lo que escucha."""


class SubscriptionRevalidator:
    """`check` debe lanzar (cualquier excepcion) si ya no hay acceso."""

    def __init__(
        self,
        check: Callable[[], Awaitable[None]],
        interval: Optional[float] = None,
    ):
        self._check = check
        self._interval = REVALIDATION_INTERVAL_SECONDS if interval is None else interval
        self._last = time.monotonic()  # el acceso se acaba de verificar al abrir

    def _remaining(self) -> float:
        return max(0.0, self._interval - (time.monotonic() - self._last))

    async def tick(self) -> None:
        """Revalida si toco. Llamar en cada vuelta del bucle del stream."""
        if self._remaining() > 0:
            return
        try:
            await self._check()
        except SubscriptionAccessRevoked:
            raise
        except Exception as exc:
            raise SubscriptionAccessRevoked(str(exc) or "No autorizado") from exc
        self._last = time.monotonic()

    async def get(self, queue: asyncio.Queue):
        """`queue.get()` que revalida aunque no lleguen eventos."""
        while True:
            await self.tick()
            try:
                return await asyncio.wait_for(queue.get(), timeout=self._remaining() or 0.001)
            except asyncio.TimeoutError:
                continue
