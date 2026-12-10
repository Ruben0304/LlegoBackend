# Remediación backend

## Estado

El coordinador confirmó que Jack seleccionó `gpt-6.1-terra` para esta sesión; la afirmación anterior de bloqueo por modelo era incorrecta. Implementación en curso.

Cambios locales parciales: IP de TronDealer mediante `get_client_ip`; límite de 20/min por ruta para registro y baja REST de tokens; guard de tracking por asignación y estado antes de escribir ubicación o presencia, con código GraphQL `ORDER_NOT_ACTIVE`; auditoría de correos conectada directamente con Motor, sin crear índices, y migración condicionada al correo original; eliminación del flag muerto de wallet. Se actualizó `context.md` y se añadieron pruebas para el guard, límites y migración.

El guard de tracking comparte `COURIER_ACTIVE_ORDER_STATUSES` con `myCurrentDelivery` y la selección de mensajeros ocupados; se incorporó `payment_in_progress`, donde el mensajero sigue asignado. Los pedidos modificados o pendientes de aceptación ya no pasan el guard aunque tengan una asignación residual.

Stripe: el webhook propaga `event.id`, valida firma y payload, y deja propagar fallos para reintento. Las marcas `stripe_events` y `stripe_settlements` usan `_id` único; las escrituras de intento, saldos, asientos y pedido se hacen en una transacción Mongo con notificaciones posteriores. Recargas y estadísticas de enlace se escriben transaccionalmente. Se rechazan para conciliación los intentos y recargas sin la marca de origen atómico; los enlaces históricos deben sustituirse o conciliarse antes del despliegue. No hay fallback sin replica set. El cambio aún requiere ejecutar y revisar las pruebas reales de Mongo; la iniciación de intentos y el índice parcial siguen pendientes del bloque siguiente.

## Revisión realizada

Se consultaron `docs/remediacion/README.md`, `CLAUDE.md` y `context.md`, además del estado de Git y referencias relevantes. La búsqueda encontró la lectura directa de `X-Forwarded-For` en `api/endpoints/trondealer_webhooks.py`, la declaración `USE_TRANSACTIONS` en `services/wallet_service.py` y los callers y pruebas de `mark_order_paid`. Estos hallazgos no acreditan que se haya completado la auditoría del alcance.

Revisión estática adicional: el endpoint Stripe despacha sin pasar el ID del evento y `StripeProvider` busca por PaymentIntent; la recarga usa `wallet_repo.add_balance`. Las dos rutas de entrega comparten `_check_delivery_code` y el desbloqueo usa la misma colección. `update_delivery_location` escribe ubicación y presencia; el acceso y la revocación también implican `courier_access.py` y `partner_requests_service.py`. La migración de email llama `connect_to_mongo` y actualiza por `_id`, mientras `auth_repository.py` contiene el fallback regex y altas de autenticación y sociales. Son puntos de entrada para la implementación, no una revisión exhaustiva ni una validación funcional.

## Pruebas y operaciones pendientes

- Pruebas: el usuario autorizó pruebas locales aisladas. Se creó `.venv` con Python 3.12; `jack-progress run --title 'Instalando dependencias de prueba' -- .venv/bin/pip install -r requirements.txt pytest pytest-asyncio` falló por DNS de `pypi.org` en el sandbox. No hay escalación disponible.
- El coordinador inicializó y verificó MongoDB local en `127.0.0.1:27029`, base `llego_remediation_test`, replica set `llego-remediation-rs`. El intento previo de conexión desde este sandbox falló con `[Errno 1] Operation not permitted`; las pruebas reales deben ejecutarse desde el entorno del coordinador. No se tocó ninguna base desde esta sesión.
- `env -i PATH=/usr/bin:/bin .venv/bin/python -c '...'` ejecutó las dos pruebas de planificación e informe/migración de correos con mocks, sin conexión a Mongo: pasaron. `env -i PATH=/usr/bin:/bin .venv/bin/python -m py_compile` pasó para todos los archivos Python modificados. Las pruebas HTTP y GraphQL añadidas no pudieron ejecutarse sin dependencias.
- Stripe: 49 pruebas aprobadas y 3 pruebas de Mongo omitidas usando la `.venv` raíz con dependencias fijadas, en `/private/tmp` con `env -i` y `_DOTENV_DISABLED=1`, sin `.env`. Los mocks verifican duplicados, fallos, payload inválido y estados protegidos, pero no demuestran rollback de Mongo. Los tres tests omitidos cubren recarga, pedido normal y pedido cancelado con rollback y duplicados concurrentes, incluyendo fallo tardío.
- Tras el ajuste de tracking: `tests/test_stripe_transactions.py`, `tests/test_branch_realtime_events.py` y `tests/test_courier_push.py`: 65 aprobadas y 3 omitidas (Mongo). El coordinador informó además 62 aprobadas en IP, migración, dispositivos y eventos antes de este ajuste.
- Pendiente ejecutar integración, revisar el rollout y completar el resto de las secciones 2 y backend de 3: reserva e índice de intentos, auditoría de pagos históricos, CAS de código de entrega, normalización de auth y retirada coordinada del regex, contrato general de errores, limpieza de presencia y filtro de push, entorno APNs si corresponde, CI replica set y compatibilidad GraphQL. El guard de tracking necesita validación de concurrencia frente a cambios de asignación o estado.
- Antes de retirar el fallback regex de email, ejecutar el proceso de auditoría y migración coordinado indicado en el plan; conciliar pagos históricos ambiguos antes de habilitar la nueva lógica.
- Las verificaciones de edge, Redis compartido y staging, y cualquier operación remota, corresponden a la coordinación y permanecen pendientes.
