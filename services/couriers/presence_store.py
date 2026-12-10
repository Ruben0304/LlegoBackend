"""Presencia de mensajeros en Redis (TTL corto: sin pings, el mensajero cae solo a fuera de línea)."""

import json
from datetime import datetime
from typing import Optional

from utils import rate_limit as _rl

COURIER_PRESENCE_TTL_SECONDS = 45


def _redis_key_courier_online(delivery_person_id: str) -> str:
    return f"presence:courier:{delivery_person_id}:online"


def _redis_key_courier_location(delivery_person_id: str) -> str:
    return f"presence:courier:{delivery_person_id}:loc"


def set_courier_presence(
    delivery_person_id: str,
    *,
    online: bool,
    longitude: Optional[float] = None,
    latitude: Optional[float] = None,
    order_id: Optional[str] = None,
) -> None:
    """
    Best-effort presence write.

    We use Redis TTL so couriers naturally "fall offline" if the app stops sending updates.
    This function must never raise (GraphQL mutation should still work without Redis).
    """
    if _rl.redis_client is None:
        return
    try:
        if not online:
            _rl.redis_client.delete(
                _redis_key_courier_online(delivery_person_id),
                _redis_key_courier_location(delivery_person_id),
            )
            return

        now_iso = datetime.utcnow().isoformat()
        _rl.redis_client.setex(
            _redis_key_courier_online(delivery_person_id),
            COURIER_PRESENCE_TTL_SECONDS,
            "1",
        )

        if longitude is None or latitude is None:
            return

        payload = {
            "type": "Point",
            "coordinates": [float(longitude), float(latitude)],
            "timestamp": now_iso,
        }
        if order_id:
            payload["orderId"] = str(order_id)

        _rl.redis_client.setex(
            _redis_key_courier_location(delivery_person_id),
            COURIER_PRESENCE_TTL_SECONDS,
            json.dumps(payload, default=str),
        )
    except Exception:
        # Best-effort only
        return
