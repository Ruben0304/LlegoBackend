# Pruebas de flujo en local (2026-11-09)

Backend real (`uvicorn main:app`) contra un MongoDB propio en `127.0.0.1:27099` (BD `llego_flowtest`), vía GraphQL con cuatro roles (cliente, dueño, mensajero x2, admin) y un intruso. Sin tocar producción. Scripts en `/tmp/flow/` (no están en el repo).

**Nota (9 nov, después de las pruebas):** la wallet se eliminó del backend y Stripe y QvaPay se comentaron; los hallazgos que dependían de ellos (wallet como método dormido en F8) se resolvieron o cambiaron de forma. Ver `PLAN_UNIFICADO.md`.

Alcance: solo los métodos activos al lanzamiento (`efectivo` y `transferencia`, ver `services/payments/enabled_methods.py`). Wallet, Stripe, QvaPay y USDT están dormidos y no se probaron.

## Fallos encontrados

| # | Sev. | Hallazgo | Cómo se reprodujo |
|---|---|---|---|
| F1 | Alta | `deleteBranch` borra la sucursal con un pedido en curso. El cliente y el mensajero ya no pueden leer el pedido (`Branch not found`), el dueño pierde el control, pero el mensajero aún puede recoger. El cliente no ve el código de entrega: el pedido no se puede cerrar. | Pedido `accepted` con mensajero, `deleteBranch`, luego `order(id)` como cliente/mensajero/dueño. |
| F2 | Alta | `requestAccountDeletion` se acepta con pedidos activos y saldo. La cuenta sigue operando 30 días (token válido, puede pedir). El borrado definitivo (`services/account_deletion_worker.py`) solo borra `users`: el saldo desaparece y los negocios/sucursales del dueño siguen recibiendo pedidos sin dueño. | Cliente con pedido `accepted` y 25 USD de saldo pide el borrado. |
| F3 | Media | El **primer** código de entrega erróneo de cada pedido responde "Demasiados intentos… pide ayuda a soporte" en vez de "código incorrecto". El contador sí suma bien. Afecta también a `deliverPickupOrder`. Causa: `_intento_fallido` (`services/orders/service.py:2625`) usa `find_one_and_update(upsert=True)`, que devuelve `None` al crear el documento. | `confirmDelivery` con `0000` en un pedido sin intentos previos. |
| F4 | Media | Sin tope de cantidad: `quantity=1_000_000_000` crea un pedido de $3.850.000.000 y `100000` uno de $385.000. | `createOrder`. |
| F5 | Media | `register` no valida: correo `abc`, contraseña vacía o de 1 carácter, nombre de 100 KB. | `register`. |
| F6 | Media | Una sucursal creada sin `acceptedCurrency` aparece abierta pero ningún pedido puede crearse: "Falta exchangeRate valido en la sucursal…". | `registerBusiness` sin moneda, luego `createOrder`. |
| F7 | Media | Una sucursal con transferencia y sin cuentas bancarias deja al cliente con `instructions: null`: no sabe adónde pagar. | `initiatePayment` transferencia. |
| F8 | Media | `createOrder` acepta un método dormido (wallet) si la sucursal lo tiene. El pedido llega a `pending_payment` y `initiatePayment` responde "no disponible temporalmente": callejón sin salida salvo cancelar. | `createOrder` con `wallet_usd`. |
| F9 | Baja | Un `promoCode` inexistente se ignora sin avisar; el pedido se crea con el total sin descuento. | `createOrder` con `NOEXISTE`. |
| F10 | Baja | Un error de validación de variables GraphQL (enum inválido) llega como "Error interno" y no distingue un dato malo de un fallo del servidor. | `registerBusiness` con `tipos:["RESTAURANT"]`. |
| F11 | A confirmar | Un pedido en efectivo llega a `delivered` con `paymentStatus: completed` sin `payment_attempt`, sin `wallet_transaction`, `paidAt` y `deliveryEarnings` vacíos. No queda rastro de la comisión ni de lo que el mensajero cobró. Puede ser diseño; si no lo es, no hay forma de cuadrar caja. | Pedido en efectivo completo. |
| F12 | Baja | El límite de login bloquea a la IP tras ~3 fallos, también al usuario legítimo. Con IPs compartidas (CGNAT) puede bloquear a gente ajena. | 4 logins fallidos y uno correcto. |

## Lo que se comprobó y funciona

- Pedido a domicilio en efectivo completo: crear → tienda acepta → mensajero acepta → preparar → listo → recoger → entregar con código. Estados y timeline coherentes.
- Recogida en tienda (`PICKUP`) completa con `deliverPickupOrder`.
- Transferencia: `initiatePayment` → `confirmPaymentSent` (solo el cliente) → `confirmPaymentReceived` (solo el negocio) → `accepted/completed`. Mensajero y cliente no pueden confirmar el recibo.
- Autorización: el intruso no puede leer, cancelar, valorar, aceptar modificaciones ni operar pedidos ajenos. El cliente no puede aceptar, preparar ni entregar. Un mensajero no asignado no puede recoger ni entregar.
- Carrera de dos mensajeros sobre el mismo pedido (3 rondas): siempre un solo ganador.
- `idempotencyKey` con 5 peticiones simultáneas: un solo pedido (ambas apps lo envían).
- Doble cancelación, doble entrega y cancelar un pedido entregado o en camino: rechazados sin efectos.
- Worker de caducidad: cancela `pending_acceptance`, `accepted` sin preparar y `pending_payment`; con transferencia declarada (`payment_in_progress`) escala a soporte (`requiresAttention`) sin cancelar.
- Validación: cantidad 0/negativa, items vacío, producto/sucursal inexistente, dirección fuera de zona, sin dirección, comentario de 1 MB, programado en pasado o a 5 años, método inexistente, tienda con pedidos pausados.
- Envío fijado por la tienda: negativo y por encima del tope rechazados.
- Rechazo de la tienda, modificación de ítems y su aceptación/rechazo por el cliente; valoraciones (rango, doble, ajeno, no entregado).
- Límite de 5 intentos del código de entrega y mismo mensaje de error en usuario inexistente y contraseña mala (sin enumeración).

## No probado

Wallet, Stripe, QvaPay, USDT (dormidos); KYC de efectivo; reembolsos (ningún método activo devuelve dinero automático); pushes y suscripciones en tiempo real; seguimiento de ubicación del mensajero; payouts y `forceOrderStatus` de admin; cancelar y aceptar a la vez; las apps cliente (solo se probó el backend); producción (variables de Railway).
