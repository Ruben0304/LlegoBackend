# Plan para cerrar el backlog de Llegó

Fecha: 5 de noviembre de 2026.

Estado: planificación terminada; las 20 tareas siguen pendientes. Este documento no acredita implementación, pruebas ni despliegues.

## 1. Alcance y decisiones acordadas

La investigación de los dos subagentes Luna y la revisión local cubrieron backend y los cinco clientes: Panel Admin, LlegoBusiness, AppMensajeros, LlegoApk y LlegoiOS.

**Se abordarán 19 tareas. La rotación de credenciales y la purga del histórico quedan excluidas por indicación del usuario y seguirán pendientes.**

Decisiones fijadas:

- Todos los cambios pasarán por **staging aislado antes de producción**.
- Mensajeros tendrá push mínimo en Android e iOS.
- El tracking funcionará únicamente con un pedido activo asignado.
- La variante Play usará **Play In-App Updates**, con apertura de Google Play como alternativa. La distribución directa conservará su actualizador APK.
- OSRM se alojará en Railway con datos de Cuba.
- El Panel se adaptará a las APIs existentes de solicitudes de socios.
- Se reutilizarán helpers, repositorios y pruebas actuales. No se añadirá refresh token ni se habilitarán métodos de pago actualmente desactivados.

## 2. Backend: P0 y P1

### Stripe: idempotencia y errores del webhook

El flujo actual marca el intento como completado antes de terminar las acreditaciones. Cambiarlo por una transacción MongoDB que incluya intento, saldos, asientos y estado de pago del pedido.

- Propagar `event.id` hasta el proveedor y deduplicar también por PaymentIntent: dos eventos diferentes pueden representar el mismo pago. [Stripe documenta duplicados y entrega sin orden garantizado](https://docs.stripe.com/webhooks).
- Guardar la marca de procesamiento en la misma transacción que las escrituras monetarias; nunca antes.
- Separar las escrituras de `mark_order_paid` de sus notificaciones. Tracking y push se enviarán después del commit.
- Un evento tardío de fallo no podrá degradar un pago completado, reembolsado o en revisión.
- Mantener el comportamiento existente para pagos de pedidos cancelados: registrar el cobro y solicitar revisión, sin reactivar el pedido.
- Eliminar los `except` que solo registran y ocultan errores en los tres handlers. Firma o payload inválidos responderán 400; fallos de procesamiento recuperables responderán 500; duplicados ya procesados responderán 200.
- Diferenciar pago duplicado, usuario inexistente e intento todavía no persistido. Estos últimos no se confirmarán silenciosamente.
- Hacer atómica también la acreditación de recargas utilizada por estos handlers: actualmente puede quedar escrito el asiento sin aumentar el saldo.
- Conciliar pagos históricos antes del cambio; los casos ambiguos quedarán para revisión, sin volver a acreditar automáticamente.

La transacción requiere MongoDB con topología compatible; no habrá fallback a escrituras parciales. [Referencia de transacciones MongoDB](https://www.mongodb.com/docs/manual/core/transactions/).

### TronDealer y registro de dispositivos

- Sustituir la lectura directa de `X-Forwarded-For` por `get_client_ip(request)`, conservando HMAC y whitelist.
- Comprobar en staging que el edge sobrescribe las cabeceras de IP utilizadas por el helper. Si permite suplantarlas, corregir la frontera de confianza antes de usar esa IP para autorizar.
- Aplicar el limitador existente a `/api/device-tokens/register` y `/unregister`: **20 solicitudes/minuto por ruta**, usando usuario validado o IP.
- Mantener el registro previo al login y las restricciones administrativas actuales.
- Verificar Redis compartido entre instancias para que el límite no dependa del proceso.

### Email: migración antes de retirar el regex

- Normalizar `strip().lower()` al buscar y guardar emails en el repositorio de autenticación, incluyendo callers REST y sociales.
- Preparar un informe realmente de solo lectura: el script actual conecta mediante una función que también intenta crear índices.
- Ensayar migración en staging. En producción: respaldo verificable, pausa breve de escrituras de email, informe de colisiones, resolución de esas colisiones y ejecución de `scripts/migrar_correos_minusculas.py --aplicar`.
- Añadir condición sobre el email original a cada actualización para no sobrescribir cambios concurrentes. La migración seguirá siendo reejecutable.
- No fusionar ni eliminar cuentas automáticamente. Las colisiones bloquearán el cierre de esta tarea hasta resolver su titularidad.
- Confirmar normalización e índice único antes de desplegar la eliminación del fallback regex. Conservar los regex de búsqueda administrativa.
- Eliminar únicamente la declaración muerta `USE_TRANSACTIONS`; no presentar esa eliminación como una corrección de las transferencias de wallet.

### Un solo intento de pago activo por pedido

El índice debe acompañarse de un cambio en la iniciación: hoy el proveedor se invoca antes de insertar el intento.

- Reservar el intento en Mongo **antes de llamar al proveedor o producir efectos monetarios**.
- Crear índice único parcial sobre `orderId`, con estados activos explícitos: `pending`, `processing`, `awaiting_proof`, `awaiting_business`, `awaiting_delivery`, `awaiting_kyc`, `disputed`, `refund_requested` y `refund_processing`.
- Usar esa misma definición en las consultas del repositorio.
- Ante colisión, releer y reutilizar el intento permitido o devolver conflicto; nunca ejecutar otra operación externa.
- En Stripe, usar el ID del intento como clave idempotente de iniciación. Un resultado externo incierto requerirá recuperación o conciliación antes de crear otro intento.
- Cambiar de método mediante CAS y solo antes de declarar el pago.
- Antes del índice, normalizar tipos de `orderId` y revisar estados desconocidos o duplicados. No cancelar automáticamente intentos con dinero involucrado.
- Desplegar con una pausa de iniciaciones, evitando que convivan instancias con la secuencia antigua. Verificar el índice como requisito de disponibilidad del flujo de pagos.

### Límite del código de entrega

- Reemplazar lectura e incremento separados por una operación atómica condicionada a `failed < 5`.
- Mantener la semántica: cinco códigos incorrectos bloquean el pedido; un código correcto no consume un fallo.
- Resolver la inicialización concurrente del contador.
- Aplicar la misma comprobación a entrega por mensajero y recogida en tienda.
- Conservar el desbloqueo de soporte y su registro de auditoría.

## 3. Clientes: P2

### Contrato común de errores y sesión

Añadir códigos estables sin retirar campos ni argumentos existentes:

- GraphQL: `errors[].extensions.code`.
- REST: campo adicional `code`, conservando status y cuerpo compatible.
- Códigos iniciales: `UNAUTHENTICATED`, `FORBIDDEN`, `VALIDATION_ERROR`, `CONFLICT`, `RATE_LIMITED`, `COURIER_NOT_APPROVED`, `ORDER_NOT_ACTIVE` e `INTERNAL_SERVER_ERROR`.

Los cinco clientes detectarán HTTP 401 y errores de autenticación dentro de HTTP 200. Solo `UNAUTHENTICATED` invalidará la sesión; 403, desconexión y 5xx no provocarán logout. Se actualizará también el enmascarado de errores para conservar los códigos públicos seguros.

La invalidación detendrá suscripciones y tracking, limpiará datos privados y desvinculará push cuando sea posible. No repetirá automáticamente mutaciones de pago.

### Panel Admin

- Migrar la sesión de UserDefaults a Keychain; borrar la copia anterior únicamente después de verificar la escritura.
- Separar almacenamiento de staging y producción.
- Añadir confirmación con identidad, acción y motivo antes de overrides KYC y rechazo o revocación de mensajeros; bloquear dobles envíos.
- Adaptar la lista y las acciones de mensajeros a `adminPartnerRequests` y `adminUpdatePartnerRequest`. Usar el ID de solicitud correspondiente y conservar la auditoría.
- Retirar las llamadas incompatibles a `adminCouriers` y `reviewCourier`, sin crear otra API de aprobación.
- Mantener los controles de rol en backend.

### LlegoBusiness

- Propagar errores de wallet hasta la UI, incluyendo el fallo de carga de transacciones que hoy se descarta. Conservar datos anteriores identificados como desactualizados y ofrecer reintento.
- Mantener distinguible una operación monetaria exitosa cuyo refresco posterior falla; no invitar a repetir la operación.
- Integrar en el uploader iOS la política existente `FotoParaSubir`: JPEG, lado máximo 1600, calidad 85 y umbral de 1,5 MB. Corregir orientación y conservar imágenes con transparencia.
- Validar tarifa antes de enviar: vacío significa sin override; un valor no vacío debe ser numérico, finito y no negativo. Aceptar coma decimal y mostrar el error junto al campo. El backend seguirá imponiendo el máximo permitido.
- Añadir CI de compilación Android y suite de tests, con resultados publicados. Registrar el conteo real y mantener los 194 tests indicados si siguen presentes; los nuevos aumentarán esa base.

### AppMensajeros

- Implementar FCM Android y APNs iOS reutilizando el envío del backend: permisos, alta, renovación, baja y apertura del pedido desde la notificación.
- Identificar correctamente app, usuario y entorno APNs; mantener staging y producción aislados.
- Mover tracking fuera del ciclo de vida de `MapScreen`: servicio de ubicación Android y ejecución de ubicación nativa iOS.
- Iniciarlo solo con pedido activo asignado; detenerlo al entregar, cancelar, cerrar sesión, perder permisos o detectar revocación.
- Validar en backend la asignación y el estado **antes** de guardar coordenadas, marcar presencia o publicar eventos.
- Al revocar acceso, limpiar presencia y excluir al mensajero de nuevos avisos.
- Añadir pruebas del gate para pendiente, aprobado, rechazado y revocado, incluyendo sesión ya abierta.

### Checkout iOS

El repositorio ya acepta `idempotencyKey`; los dos callers de checkout no la envían.

- Generar una UUID por checkout lógico y pasarla por ambos caminos.
- Reutilizarla en doble toque, timeout y reintento del mismo payload.
- Persistir el checkout pendiente para recuperar un resultado incierto tras reiniciar.
- Crear otra clave al cambiar el payload o comenzar otro pedido. Recuperar el pedido ya creado si falla la iniciación de pago.

## 4. Distribución, privacidad y limpieza: P2 y P3

- **Firma Android:** eliminar el fallback a firma debug de LlegoApk y configurar release en Mensajeros. Fallar claramente si falta configuración; preservar las identidades de firma necesarias para actualizar instalaciones existentes.
- **Maps:** resolver una única fuente `MAPS_API_KEY` en Mensajeros y revisar el manifest combinado. Restringir la clave existente a APIs y pares paquete/SHA-1 autorizados, incluyendo certificado de Play App Signing. No rotarla. [Guía oficial de seguridad](https://developers.google.com/maps/api-security-best-practices).
- **Actualizaciones:** separar canales Play y directo. Play usará actualización flexible para versiones opcionales e inmediata para obligatorias, con ficha de tienda como fallback; su variante no descargará APK ni pedirá permiso de instalación. [Play In-App Updates](https://developer.android.com/guide/playcore/in-app-updates).
- **Panel macOS:** preparar distribución Developer ID con hardened runtime, notarización y ticket adjunto. Validar instalación en un Mac limpio. [Proceso oficial de Apple](https://developer.apple.com/documentation/security/notarizing-macos-software-before-distribution?changes=_5).
- **Apollo iOS:** sustituir el fork por upstream oficial **2.4.0 fijado**, usando CLI de la misma versión. Regenerar modelos y adaptar transporte, interceptores y concurrencia en un cambio aislado. Igualar el deployment target de tests al de la app, actualmente 17.6. [Release oficial](https://github.com/apollographql/apollo-ios/releases/tag/2.4.0).
- **Privacidad:** inventariar datos, SDKs, ubicación, KYC, push y pagos por aplicación; cotejar manifiestos y formularios reales. Actualizar Data Safety y etiquetas App Store antes de publicar las nuevas funciones. [Google Play](https://support.google.com/googleplay/android-developer/answer/10787469), [Apple](https://developer.apple.com/app-store/app-privacy-details/).
- **Limpieza:** retirar dependencias sin uso confirmado, Podfiles sin consumidores y artefactos generados rastreados; conservar assets, operaciones y lockfiles necesarios. Eliminar logs de depuración iOS y sustituir diagnósticos útiles por logging con privacidad. No reescribir Git.
- **OSRM:** desplegar servicio propio en Railway con imagen fijada, perfil driving, dataset de Cuba y volumen persistente. Preprocesar fuera del proceso de la API y reemplazar datos mediante cambio de versión. Configurar URLs por entorno y conservar el fallback aproximado existente identificado como estimación, sin volver al demo público. [Proyecto OSRM](https://github.com/Project-OSRM/osrm-backend).

## 5. Validación y orden de entrega

**Primero, preparar staging:** Mongo con replica set, Redis, almacenamiento, pagos de prueba y dispositivos de prueba aislados. Cada cliente tendrá configuración de endpoint por entorno, sin copiar datos personales ni credenciales de producción.

Entregar en bloques:

1. Staging y CI para transacciones.
2. P0 de webhooks e IP.
3. P1 de concurrencia e índices; migración de email antes de retirar regex.
4. Contrato de errores, sesiones, Panel, Business y checkout iOS.
5. Push, tracking, firma, Maps y actualizaciones.
6. Apollo, OSRM, limpieza y cierre de distribución y privacidad.

Pruebas obligatorias:

- **Pagos:** duplicados simultáneos, distintos eventos del mismo PaymentIntent, eventos desordenados, fallo inyectado entre escrituras, rollback y reintento; saldo, asientos y pedido consistentes.
- **Concurrencia:** iniciaciones simultáneas con una sola llamada externa; reserva interrumpida; cinco fallos de código bajo concurrencia; desbloqueo de soporte.
- **Emails y límites:** colisiones, migración repetida, login y destinatarios con mayúsculas, índice efectivo, 429 y cabeceras IP falsificadas.
- **Clientes:** 401 y GraphQL 200 con error, 403 sin logout, desconexión sin logout, migración Keychain, errores wallet, fotos y tarifas inválidas.
- **Dispositivos reales:** push Android/iOS, apertura desde notificación, tracking con pantalla bloqueada y detención al terminar o revocar.
- **Distribución:** actualización desde versión anterior, Play y APK directo, firma válida, notarización y contratos GraphQL compatibles.

Promover el mismo commit y configuración versionada validados en staging. Las correcciones nuevas deberán pasar sus pruebas sin excepciones en la lista de fallos conocidos. Monitorizar errores de webhook, conciliación monetaria, conflictos de intentos, 401/429 y rechazos de tracking; ante inconsistencias, pausar el flujo afectado y conciliar sin revertir saldos automáticamente.

No se ejecutaron tests, migraciones ni despliegues; falta comprobar cuentas, certificados y topología real de producción.

La exposición de credenciales seguirá pendiente por decisión del usuario; ni este plan ni las demás correcciones eliminan ese riesgo.
