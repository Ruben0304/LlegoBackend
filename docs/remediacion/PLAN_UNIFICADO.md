# Plan unificado: lo que falta del plan anterior + hallazgos de la auditoría

Fecha: 9 de noviembre de 2026.

Une lo pendiente de `README.md` (verificado contra el código el 9 nov) con la auditoría adversarial del mismo día. No sustituye al README: las decisiones allí fijadas siguen vigentes.

Origen de cada tarea: **[P]** plan anterior, **[A]** auditoría nueva, **[F]** pruebas de flujo en local (detalle en `PRUEBAS_FLUJO.md`), **[R]** retirada de wallet, Stripe y QvaPay (9 nov).

**Cambio de rumbo (9 nov):** la wallet se eliminó del backend y Stripe y QvaPay se comentaron (ver `context.md`, «Wallet (eliminada)»). Eso cierra 7 tareas, modifica otras y añade #67 a #72. Las apps siguen mostrando pantallas de wallet hasta que se publiquen sin ellas (#68-#70). Marca **✔** = confirmado leyendo el código; **?** = lo reportó un subagente y falta confirmarlo antes de arreglar.

Nada de esto está desplegado. Probar todo en staging antes de producción (decisión del plan).

## Estado de implementación (9 nov, noche)

48 hechas, 6 parciales, 11 pendientes de 65. Backend: suite completa sin fallos nuevos (los conocidos son Qdrant, Anthropic y rendimiento). **Las apps no se han compilado ni probado**: los cambios se hicieron sin Gradle ni Xcode. Nada está desplegado ni commiteado.

### Parciales
| # | Proyecto | Tarea | Falta |
|---|---|---|---|
| #3 | LlegoApk | Robo de sesión por el deep link llego://auth/callback | Backend hecho (código de un solo uso). Faltan las apps: llamar a POST /apple/exchange. |
| #17 | Backend | IP de confianza y Redis compartido | Reintento de Redis hecho. Falta probar en staging que el edge sobrescribe X-Real-IP. |
| #26 | LlegoApk | El actualizador instala el APK sin verificar integridad | Verifica host, HTTPS, paquete y versión. Falta el checksum: desplegar el backend, regenerar el schema y decidir un hash único o uno por arquitectura. |
| #40 | LlegoiOS | Logs y limpieza del repo | El print global usa os.Logger. Falta sacar xcuserdata, apollo-ios-cli y settings.local.json del índice de git. |
| #48 | LlegoBusiness | Permisos solo en cliente y guard de "última sucursal" | Guard de última sucursal en backend hecho. El cliente no cambió: no hay código muerto claro. |
| #67 | Backend | Decidir qué se hace con los saldos de wallet que ya existen | Script de informe de saldos hecho. Falta decidir qué hacer con ellos. |

### Hechas
| # | Proyecto | Tarea | Nota |
|---|---|---|---|
| #1 | Backend | Los webhooks de cobro fallan abiertos | Backend con tests; no desplegado. |
| #2 | Backend | ENVIRONMENT por defecto "development" también abre /docs, /openapi.json y GraphiQL | Backend con tests; no desplegado. |
| #4 | Backend | searchUsers entrega los domicilios de cualquier usuario | Backend con tests; no desplegado. |
| #5 | Backend | Un solo intento de pago activo por pedido: cablear reserve() | Backend con tests; no desplegado. |
| #8 | Backend | No hay revocación de sesión | Backend con tests; no desplegado. |
| #9 | Backend | Un dueño con la cuenta borrada conserva poderes de dueño | Backend con tests; no desplegado. |
| #11 | Backend | El KYC de efectivo lo puede apagar cualquier manager | Backend con tests; no desplegado. |
| #14 | Backend | TronDealer acepta cualquier token | Backend con tests; no desplegado. |
| #16 | Backend | Cuentas bloqueables por terceros y mutaciones de dinero sin límite | Backend con tests; no desplegado. |
| #18 | Backend | La caché de roles falla abierta si Mongo no responde al arrancar | Backend con tests; no desplegado. |
| #19 | Backend | Las suscripciones largas no revalidan rol ni acceso | Backend con tests; no desplegado. |
| #20 | Backend | registerDeviceToken reasigna el userId de un token ajeno | Backend con tests; no desplegado. |
| #21 | Backend | adminKey comparado con != y $regex sin escapar | Backend con tests; no desplegado. |
| #23 | Backend | Guard de tracking bajo concurrencia, presencia y compatibilidad GraphQL | Backend con tests; no desplegado. |
| #24 | LlegoApk | Quitar el fallback a firma debug | Sin compilar. La build release falla sin credenciales; ./gradlew build sin ellas ahora falla. |
| #27 | LlegoApk | Detectar 401 y UNAUTHENTICATED por código | Sin compilar. |
| #28 | LlegoApk | Descuentos inventados en el feed y comisión fija si falla la tarifa | Sin compilar. |
| #29 | LlegoApk | Documentos KYC en la caché y banners con cualquier esquema | Sin compilar. |
| #31 | AppMensajeros | Push nativo FCM y APNs | Sin compilar. Faltan google-services.json, la capability Push en Xcode y APNs en el backend. |
| #32 | AppMensajeros | Tracking fuera del ciclo de vida de MapScreen | Sin compilar. Declarar el servicio en primer plano de ubicación en Play Console y el modo de fondo en App Store. |
| #33 | AppMensajeros | Firma release y una sola fuente de MAPS_API_KEY | Sin compilar. Falta rotar o restringir la clave de Maps y poner las credenciales RELEASE_* y MAPS_API_KEY. |
| #34 | AppMensajeros | UNAUTHENTICATED por código y tests del gate | Sin compilar. |
| #36 | AppMensajeros | "Éxito silencioso" tras fallar aceptar o recoger | Sin compilar. |
| #37 | AppMensajeros | iOS: Keychain débil y datos personales en UserDefaults | Sin compilar. |
| #38 | LlegoiOS | Apollo upstream 2.4.0 fijado en lugar del fork | pbxproj y Package.resolved fijados a upstream 2.4.0. Sin compilar con Xcode. |
| #39 | LlegoiOS | Invalidación de sesión incompleta y checkout pendiente | Sin compilar. |
| #43 | LlegoiOS | actionUrl abre cualquier esquema | Sin compilar. |
| #44 | LlegoBusiness | Uploader iOS con huecos frente a FotoParaSubir | Sin compilar. |
| #46 | LlegoBusiness | NaN e Infinity pasan la validación de montos | Sin compilar. |
| #47 | LlegoBusiness | Sesión: Keychain con fallback en claro y archivo del JVM | Sin compilar. |
| #50 | Panel Admin | Aprobar mensajero y reordenar el feed sin confirmación | Sin compilar. Confirmaciones en Panel Admin y log de quién reordena en el backend. |
| #51 | Panel Admin | La pantalla de push apunta a operaciones que no existen | Pantalla de push eliminada. Sin compilar. |
| #52 | Panel Admin | Caché de evidencias KYC y carrera en el historial | Sin compilar. El nonce se verifica en local; el backend recibe el hash. |
| #55 | Backend | deleteBranch (y deleteBusiness) con pedidos en curso deja el pedido imposible de cerrar | Backend con tests; no desplegado. |
| #56 | Backend | Eliminación de cuenta con pedidos activos y saldo: se pierde el dinero y quedan negocios huérfanos | Backend con tests; no desplegado. |
| #57 | Backend | El primer código de entrega erróneo dice 'Demasiados intentos… pide ayuda a soporte' | Backend con tests; no desplegado. |
| #58 | Backend | Sin tope de cantidad en los pedidos | Backend con tests; no desplegado. |
| #59 | Backend | El registro no valida correo, contraseña ni longitud de campos | Backend con tests; no desplegado. |
| #60 | Backend | Una sucursal sin acceptedCurrency parece abierta pero no puede recibir pedidos | Backend con tests; no desplegado. |
| #61 | Backend | Sucursal con transferencia habilitada y sin cuentas bancarias | Backend con tests; no desplegado. |
| #62 | Backend | createOrder acepta métodos de pago dormidos y el pedido queda atascado | Backend con tests; no desplegado. |
| #63 | Backend | Pedido en efectivo entregado sin rastro contable | Backend con tests; no desplegado. |
| #64 | Backend | Un promoCode inexistente se ignora sin avisar | Backend con tests; no desplegado. |
| #65 | Backend | Los errores de validación de variables GraphQL se enmascaran como 'Error interno' | Backend con tests; no desplegado. |
| #66 | Backend | El límite de login por IP bloquea también al usuario legítimo | Backend con tests; no desplegado. |
| #68 | LlegoApk | Quitar la wallet (y revisar Stripe/QvaPay) de la app antes de desplegar el backend | Sin compilar. Falta regenerar Apollo y schema.graphqls tras desplegar el backend. |
| #69 | LlegoBusiness | Quitar el módulo de wallet de la app de negocios antes de desplegar el backend | Sin compilar. Falta regenerar Apollo. |
| #70 | LlegoiOS | Quitar wallet, QvaPayRepository y la recarga de la app iOS antes de desplegar el backend | Sin compilar. Falta regenerar Apollo y quitar los paquetes SPM de Stripe en Xcode. |

### Pendientes
- #15 (Backend): Migrar los correos y retirar el regex
- #25 (LlegoApk): Flavors Play y directo con Play In-App Updates
- #30 (LlegoApk): Inventario de privacidad y Data Safety
- #35 (AppMensajeros): OSRM propio por entorno
- #41 (LlegoiOS): Cotejar PrivacyInfo.xcprivacy con App Store y SDK
- #45 (LlegoBusiness): Compilar y ejecutar: Gradle, CI y el umbral de 194 tests
- #49 (Panel Admin): Compilar, probar y notarizar
- #53 (Transversal): El JWT viaja también dentro del body GraphQL
- #54 (Transversal): Confirmar el contrato de errores en producción
- #71 (Backend): Desplegar la retirada en orden: apps primero, backend después
- #72 (Backend): Limpieza final tras la retirada de wallet, Stripe y QvaPay

Operativas, no son código: #15 (ejecutar la migración de correos), #45 y #49 (compilar y probar), #54 (comprobar producción) y #71 (desplegar con las apps primero y el backend después, con la etiqueta `breaking-schema-ok`). #53 no se hizo para no romper clientes publicados. #72 espera a que las apps sin wallet estén publicadas.

## Excluido por decisión previa (reconsiderar)

El plan dejó fuera la rotación de credenciales y la purga del histórico. La auditoría añade casos concretos; la decisión sigue siendo tuya:

- ✔ Clave `sk_test_51SMry82…` de Stripe trackeada en `LlegoiOS/docs/STRIPE_BACKEND_SETUP.md` (5 líneas) y `STRIPE_INTEGRATION_SUMMARY.md:134`. Es modo test; rotarla es gratis.
- Credenciales de QvaPay (`QVAPAY_APP_ID`/`QVAPAY_APP_SECRET`) que estaban escritas en `create_test_invoice.py` (versionado): se quitaron del archivo, pero siguen en el historial de git. QvaPay está desactivado, así que el riesgo baja; rotarlas en QvaPay y purgar el historial sigue siendo decisión tuya.
- Claves de Google Maps/Firebase en claro en manifiestos de LlegoApk, AppMensajeros (`shared/src/androidMain/AndroidManifest.xml:21`) y LlegoBusiness. Su riesgo depende de las restricciones por paquete+SHA-1 en Google Cloud (no verificable desde el repo): revisarlas ahí es la alternativa a rotar.

## P0: antes de cualquier lanzamiento

| # | Tarea | Dónde | Hecho cuando |
|---|---|---|---|
| 1 | **[A✔] Los webhooks de cobro fallan abiertos.** Sin secreto configurado y con ENVIRONMENT=development (el valor por defecto), la firma HMAC del webhook de TronDealer se omite: cualquiera puede mandar un "pago confirmado" falso. El webhook de QvaPay se retiró con QvaPay. | `services/payments/trondealer_service.py:410 · core/config.py:128 (el de QvaPay ya está comentado)` | Confirmar primero en Railway que ENVIRONMENT=production y ambos secretos existen. Después, fallar cerrado siempre y exigir el secreto al arrancar. Test: sin secreto, responde 4xx. |
| 2 | **[A✔] `ENVIRONMENT` por defecto `development`** también abre `/docs`, `/openapi.json` y GraphiQL. | `main.py:40-47,214` | Default seguro (producción) o variable obligatoria; docs solo con flag explícito. |
| 3 | **[A✔] Robo de JWT por deep link `llego://auth/callback`** (token de 30 días en la URL). | `LlegoApk/.../AndroidManifest.xml:71-80`, `api/endpoints/apple_auth.py:184`, `LlegoBusiness` (mismo helper de Apple) | El token no viaja en la URL: código de un solo uso canjeado por llamada autenticada, o App Links verificados. Revisar también el equivalente iOS/Business. |
| 4 | **[A✔] `searchUsers` devuelve `savedAddresses` de cualquier usuario** y no tiene límite de tasa. | `schema/users/queries.py:244-265` | Excluir direcciones salvo admin; `rate_limit_graphql`. Test con cuenta cliente. |
| 5 | **[P] Un intento de pago activo por pedido: cablear `reserve()`.** Existe pero nadie lo llama; el `DuplicateKeyError` de `create()` sube sin tratar. | `services/payments/service.py:364-415`, `repositories/payments_attempt_repository.py:76` | Las ramas digital y wallet usan la reserva; ante colisión se reutiliza el intento o se devuelve conflicto, sin segunda llamada externa. Test de concurrencia con Mongo real. |
| 55 | **[F✔] deleteBranch (y deleteBusiness) con pedidos en curso deja el pedido imposible de cerrar.** Con un pedido accepted y mensajero asignado, deleteBranch borra la sucursal. El cliente y el mensajero reciben 'Branch not found' al leer el pedido, el dueño pierde el control, el mensajero aún puede recoger y el cliente no ve el código de entrega: el pedido no se puede cerrar. Probado en local. deleteBusiness no se probó: revisar igual. | `schema/branches/mutations.py (deleteBranch) · schema/businesses/mutations.py (deleteBusiness)` | Rechazar el borrado (o desactivar en vez de borrar) mientras haya pedidos no finales de la sucursal. Test: pedido accepted + deleteBranch -> error y el pedido sigue legible. |
| 56 | **[F✔] Eliminación de cuenta con pedidos activos y saldo: se pierde el dinero y quedan negocios huérfanos.** requestAccountDeletion se acepta con pedidos activos y saldo; la cuenta sigue operando 30 días (token válido, puede pedir). El borrado definitivo solo borra el documento users: el saldo desaparece y los negocios y sucursales del dueño siguen recibiendo pedidos sin dueño. Amplía #9. Probado en local (solicitud y pedido activo); el borrado definitivo se comprobó leyendo el worker. Los saldos que ya existan en users.wallet no los mueve nadie desde la retirada de la wallet: ver #67. | `schema/users/mutations.py:226-250 · services/account_deletion_worker.py` | Rechazar o avisar la solicitud con pedidos activos o saldo > 0; al ejecutar el borrado, desactivar los negocios del dueño y resolver el saldo (retiro o reembolso). Test de cada caso. |
| 67 | **[R✔] Decidir qué se hace con los saldos de wallet que ya existen.** La wallet se eliminó, pero los saldos guardados siguen en la base y `me { wallet }` los sigue mostrando. Si hay usuarios o sucursales con dinero (recargas de Stripe, cobros por transferencia), nadie puede usarlo ni retirarlo. Dinero real sin salida. | `users.wallet · branches.wallet · platform.wallet en Mongo · schema/users/types.py (campo wallet deprecado)` | Consultar cuántos documentos tienen saldo > 0 y cuánto suman; decidir (devolver, liquidar o compensar) y ejecutarlo antes de borrar los campos. Después, poner wallet a cero o dejar de devolver el valor. |
| 68 | **[R✔] Quitar la wallet (y revisar Stripe/QvaPay) de la app antes de desplegar el backend.** El backend ya no tiene myWallet, transferMoney, depositMoney ni withdrawMoney. Las operaciones de wallet de la app fallarán y su validación contra producción (CI diario) se romperá en cuanto se despliegue. | `app/src/main/java/com/ruben/llego/repositories/WalletRepository.kt · app/src/main/graphql/wallet/{DepositMoney,TransferMoney,MyWalletDetails,MyWalletBalance}.graphql` | Eliminar pantallas, repositorio y operaciones de wallet y cualquier uso de initiateQvapayPayment/Stripe; los fragmentos que piden wallet/walletStatus pueden quedarse (siguen en el schema, deprecados). Publicar antes del backend. |
| 69 | **[R✔] Quitar el módulo de wallet de la app de negocios antes de desplegar el backend.** El módulo usa myWallet, branchWallet, transferMoney, withdrawMoney, branchTransferMoney y sus historiales, todos eliminados del backend. Los fragmentos UserFragments/BranchFragments piden wallet/walletStatus (siguen válidos, deprecados). | `composeApp/src/commonMain/kotlin/com/llego/business/wallet/ · composeApp/src/commonMain/graphql/wallet/ (8 operaciones)` | Eliminar el módulo y sus operaciones (WalletViewModel, WalletTransferSheet, repositorio y datasource); regenerar Apollo y comprobar contra el schema nuevo. Publicar antes del backend. |
| 70 | **[R✔] Quitar wallet, QvaPayRepository y la recarga de la app iOS antes de desplegar el backend.** La app usa myWalletDetails, transferMoney, depositMoney e initiateQvapayPayment, que ya no existen en el backend; hay operaciones generadas por Apollo para cada una. También cubre el aviso de 'recarga exitosa' de la antigua #42. | `LlegoiOS/ui/screens/Wallet/ · ui/sheets/Cart/QvaPayRepository.swift · ui/screens/Order/Detail/OrderDetailViewModel.swift · MyWalletDetails/TransferMoney/DepositMoney/InitiateQvapayPayment.graphql` | Eliminar pantallas, repositorios y operaciones; regenerar Apollo; revisar el uso de Stripe en el checkout. Publicar antes del backend. |

## P1: seguridad de sesión y dinero

| # | Tarea | Dónde | Hecho cuando |
|---|---|---|---|
| 8 | **[A✔] Sin revocación de sesión.** "Cerrar sesión" solo borra el token local; los JWT duran 30 días; borrar cuenta no los invalida. (El plan decidió no añadir refresh token: esto es revocación, no refresh.) | `utils/auth.py:19`, `schema/users/mutations.py:196-223`, `utils/graphql_auth.py:31` | Algo mínimo: `tokenVersion` por usuario comprobado en `require_auth`, subido en logout/borrado/cambio de contraseña. Reducir la vida del token si el cliente lo tolera. |
| 9 | **[A?] Dueño borrado conserva poderes de dueño** (`ownerId` sigue apuntando al usuario borrado). | `schema/users/mutations.py:196`, `services/access/access_checker.py:61` | `deleteUser` rechaza o transfiere si es dueño; `require_auth` comprueba que el usuario exista. |
| 11 | **[A✔ diseño] KYC de efectivo desactivable por cualquier manager.** | `schema/branches/mutations.py:316`, `services/payments/service.py:454` | Decisión de producto: restringir a dueño/admin o imponer mínimo de plataforma. |
| 14 | **[A?] TronDealer acepta cualquier token.** Un token sin valor enviado a la dirección cuenta como pago. (El HMAC de QvaPay ya no aplica: QvaPay está comentado.) | `trondealer_service.py:116,277` | Validar el token esperado; firmar también estado e importe si el proveedor lo permite. |
| 15 | **[P] Retirar el regex de email** tras migrar. | `repositories/auth_repository.py:84` | Ejecutar informe → resolver colisiones → `--aplicar` → confirmar índice único → quitar el fallback. |
| 16 | **[A?] Login: cuenta bloqueable por terceros** (límite por email compartido) y **mutaciones de dinero/pedidos sin límite**. | `schema/auth/mutations.py:25`, `utils/rate_limit.py` | Límite por IP+email separado del contador de fallos; límites en transferencias, retiros y mutaciones de pedidos. |
| 17 | **[P+A?] IP de confianza.** Comprobar en staging que el edge pisa `X-Real-IP`; Redis compartido para los límites; Redis se inicializa una vez y cae a memoria. | `utils/client_ip.py:88`, `utils/rate_limit.py:64` | Prueba en staging con cabeceras falsas; reintento de conexión a Redis. |
| 18 | **[A?] Caché de roles falla abierta** si Mongo falla al arrancar. | `clients/lifespan.py:44-58`, `utils/roles_vigentes.py:38` | Crear el worker aunque falle la primera lectura; no confiar en el rol del token mientras no haya caché. |
| 57 | **[F✔] El primer código de entrega erróneo dice 'Demasiados intentos… pide ayuda a soporte'.** find_one_and_update(upsert=True) devuelve None cuando crea el contador, así que el primer fallo de cada pedido se toma por límite agotado. El contador sí suma bien. El mensajero o la tienda llaman a soporte sin necesidad. | `services/orders/service.py:2625 (_intento_fallido) · afecta confirmDelivery y deliverPickupOrder` | return_document=ReturnDocument.AFTER (o comprobar el valor tras el upsert). Test: primer código erróneo -> 'Codigo de entrega incorrecto'; el quinto -> límite. |
| 58 | **[F✔] Sin tope de cantidad en los pedidos.** createOrder acepta quantity=1.000.000.000 (pedido de $3.850.000.000) y 100000 ($385.000). Sirve para spam a tiendas y mensajeros y para cobros absurdos. | `services/orders/service.py (creación del pedido) · schema/orders/mutations.py` | Definir un tope por ítem y un total máximo por pedido; rechazar por encima. Test con 10^9. |
| 59 | **[F✔] El registro no valida correo, contraseña ni longitud de campos.** register acepta el correo 'abc', contraseña vacía o de 1 carácter y un nombre de 100 KB. Sin verificación de correo no hay otra defensa. | `schema/auth (register) · domain de RegisterInput` | Validar formato de correo, mínimo de contraseña (acordar el valor con las apps) y longitudes máximas de nombre y teléfono. Test de cada caso. |
| 60 | **[F✔] Una sucursal sin acceptedCurrency parece abierta pero no puede recibir pedidos.** Una sucursal creada sin moneda queda activa y aceptando pedidos, pero createOrder falla con 'Falta exchangeRate valido en la sucursal…', un mensaje técnico para el cliente. | `schema/businesses/mutations.py (registerBusiness) · schema/branches/mutations.py (createBranch) · services/orders/service.py:614` | Exigir o poner por defecto acceptedCurrency al crear la sucursal, o impedir que quede abierta sin ella. Mensaje claro al cliente. |
| 61 | **[F✔] Sucursal con transferencia habilitada y sin cuentas bancarias.** initiatePayment de transferencia devuelve instructions: null cuando la sucursal no tiene cuentas: el cliente no sabe adónde pagar. | `services/payments/service.py (initiatePayment, rama transfer) · schema/branches/mutations.py` | No permitir habilitar transferencia sin al menos una cuenta (y no ofrecerla al cliente si no hay). Test. |
| 62 | **[F✔] createOrder acepta métodos de pago dormidos y el pedido queda atascado.** Si la sucursal tiene asignado un método fuera de ENABLED_PAYMENT_METHOD_TYPES (p. ej. wallet, que ya no existe), createOrder lo acepta; el pedido llega a pending_payment y initiatePayment responde 'Método de pago no soportado'. Solo se puede cancelar. | `schema/orders/mutations.py · services/orders/service.py · services/payments/enabled_methods.py` | Rechazar en createOrder y en updateBranch/registerBusiness los métodos no habilitados, y retirar los payment_methods de wallet de las sucursales. Test con wallet_usd. |
| 63 | **[F?] Pedido en efectivo entregado sin rastro contable.** Un pedido en efectivo llega a delivered con paymentStatus completed sin payment_attempt, con paidAt y deliveryEarnings vacíos. Antes la comisión pendiente se anotaba en wallet_transactions; con la wallet eliminada (9 nov) no queda ningún registro de la comisión ni de lo cobrado por el mensajero. | `services/orders/service.py (entrega) · services/payments/service.py` | Decidir dónde se registra la comisión del efectivo y lo cobrado por el mensajero (colección propia o payment_attempt); crearlo al entregar. Test de cuadre. |
| 71 | **[R✔] Desplegar la retirada en orden: apps primero, backend después.** El schema pierde 4 queries, 6 mutations y 6 tipos de wallet y QvaPay; el job schema del CI fallará hasta que se acepte el cambio. Si el backend sale antes que las apps (#68-#70), las pantallas de wallet de las versiones publicadas darán error. | `.github/workflows/ci.yml (job schema) · scripts/ci/check_schema_breaking.py` | Publicar las apps sin wallet; esperar a que no queden versiones antiguas relevantes; entonces poner la etiqueta breaking-schema-ok a la PR y desplegar. Probar antes en staging. |

## P2: backend, menor

- **[R✔] #72 Limpieza final tras la retirada de wallet, Stripe y QvaPay.** Quedan a propósito: los campos wallet y walletStatus deprecados, walletTransactionId/businessWalletTransactionId, WalletBalanceType, la colección wallet_transactions, la dependencia stripe, los ajustes de Stripe/QvaPay en config y el código comentado (DESACTIVADO-STRIPE / DESACTIVADO-QVAPAY). (`schema/wallet/types.py · domain/models.py (wallet, walletStatus) · domain/payments.py · seed_demo_store.py · api/endpoints/e2e_sandbox.py · requirements.in · core/config.py · docs/stripe-recharge.md`) Hecho cuando: Cuando ninguna app pida esos campos: quitarlos del schema y de los modelos, borrar la colección, la dependencia y los ajustes, y decidir si el código comentado se borra o se reactiva. Actualizar context.md.
- **[A?]** Suscripciones largas (`couriersPresenceStream`, `orderTrackingStream`) no revalidan rol/acceso (`schema/orders/subscriptions.py:219,355`).
- **[A?]** `registerDeviceToken` reasigna el `userId` de un token ajeno (`repositories/device_token_repository.py:99`).
- **[A?]** `businesses()`/`business(id)` anónimos devuelven pendientes/rechazados con `ownerId` y motivo (`schema/businesses/queries.py:72-105`). Confirmar si es intencional.
- **[A?]** `adminKey` comparado con `!=` en `adminBusinessesByStatus` (`:301`): usar `secrets.compare_digest`.
- **[A?]** `$regex` sin `re.escape` en `tutorial_repository.py:65` y `searches_repository.py:186`.
- **[P]** Presencia de mensajeros y filtro de push; entorno APNs; contrato GraphQL compatible (`check_schema_breaking.py`).
- **[P]** Verificar el guard de tracking bajo concurrencia (cambio de asignación/estado entre lectura y escritura).

## P2: clientes

**LlegoApk** (casi sin tocar)
- **[P]** Quitar el fallback a firma debug (`app/build.gradle.kts:161-171`): la build release debe fallar sin credenciales.
- **[P]** Flavors Play y directo; Play In-App Updates en Play; APK directo solo en la variante directa.
- **[A?]** Actualizador directo: validar host/HTTPS de `updateUrl`, comprobar paquete y versionCode con `getPackageArchiveInfo`, checksum publicado por el backend (`AppUpdateViewModel.kt:101-191`).
- **[P]** Detectar 401/`UNAUTHENTICATED` por código, no por texto (`ProfileViewModel.kt:302`).
- **[A?]** Quitar descuentos inventados del feed (`ProductFeedScreen.kt:1201-1216`) o traerlos del servidor; comisión 10% fija si falla la tarifa (`CartRepository.kt:380`).
- **[A?]** Borrar de caché los documentos KYC y comprobantes tras subirlos; filtrar esquemas de `actionUrl` de banners.
- **[P]** Inventario de privacidad / Data Safety.

**AppMensajeros** (casi sin tocar)
- **[P]** Push FCM/APNs completo: permisos, alta/renovación/baja con `registerDeviceToken`, apertura del pedido.
- **[P]** Tracking en servicio en primer plano (Android) y ubicación nativa (iOS), solo con pedido activo asignado; parar al entregar/cancelar/cerrar sesión/perder permisos.
- **[P]** Firma release; una sola fuente de `MAPS_API_KEY` y quitar el literal de `shared/src/androidMain/AndroidManifest.xml`.
- **[P]** `UNAUTHENTICATED` por código y 401 también invalidan sesión.
- **[P]** Tests del gate (pendiente/aprobado/rechazado/revocado).
- **[P+A]** OSRM propio por entorno: hoy direcciones de clientes y trayectos van a `router.project-osrm.org` (`MapConfig.kt:14`).
- **[A?]** "Éxito silencioso" tras fallo de aceptar/recoger (`OrderDetailsScreen.kt:347-369`): comparar `courierId` antes de dar por bueno.
- **[A?]** iOS: Keychain con `ThisDeviceOnly` y comprobar el resultado; email/teléfono fuera de `UserDefaults`.

**LlegoiOS**
- **[P]** Apollo upstream 2.4.0 fijado en lugar del fork.
- **[P]** Invalidación de sesión: cancelar WebSocket de búsqueda y polling; borrar `PendingCheckout` al cerrar sesión; recuperar el checkout pendiente al arrancar.
- **[P]** Cotejar `PrivacyInfo.xcprivacy` con App Store y SDK.
- **[P]** Limpieza: sacar del índice `xcuserdata`, `apollo-ios-cli`, `.claude/settings.local.json`; reducir los 805 `print(` a logging con privacidad.
- **[A?]** `signOut` debe limpiar la caché de Apollo; PII (usuario, direcciones) fuera de `UserDefaults`.
- **[A?]** Validar el esquema de `actionUrl` antes de `UIApplication.open`.

**LlegoBusiness**
- **[P]** Uploader iOS: corregir EXIF en fotos pequeñas, reducir PNG del selector, convertir HEIC, pasar `uploadAdCreative` por la política.
- **[P]** Ejecutar Gradle y el CI; registrar el conteo real y comprobar el umbral de 194.
- **[A?]** `NaN`/`Infinity` pasan la validación de combos y de precios (`AddComboScreen.kt:1296`, `BranchFormUtils.kt:19`): validar con `isFinite`; tope a la cantidad. (`WalletTransferSheet` desaparece con la wallet, #69.)
- **[A?]** iOS: no caer a `NSUserDefaults` si falla el Keychain; JVM: `chmod 600` a `~/.llego_auth`.
- **[A?]** Quitar permisos hardcodeados y el código muerto de `PermissionsHelper`; el guard de "última sucursal" debe estar también en backend.

**Panel Admin**
- **[P]** Compilar, ejecutar `check-local.sh`, notarizar en un Mac limpio; añadir `Tests/` a un target.
- **[A?]** Confirmación al aprobar mensajero; confirmación y registro de actor al reordenar el feed (`schema/feed/mutations.py`).
- **[A?]** Quitar o implementar la pantalla de push: sus operaciones GraphQL (`adminSendPush`…) no existen en el backend (✔ comprobado); el envío real es REST con `ADMIN_API_KEY`.
- **[A?]** Limpiar caché de evidencias KYC al cerrar sesión; cancelar la carga de historial al cambiar de caso (`KYCStore.swift:172`); nonce en Apple Sign-In.

### Backend: pruebas de flujo

- **[F✔] #64 Un promoCode inexistente se ignora sin avisar.** createOrder con promoCode='NOEXISTE' crea el pedido con el total sin descuento y sin error; el cliente cree que el descuento aplica. (`schema/orders/mutations.py · services/orders/service.py (promo)`) Hecho cuando: Devolver error claro si el código no existe o no es aplicable.
- **[F✔] #65 Los errores de validación de variables GraphQL se enmascaran como 'Error interno'.** Un enum inválido (p. ej. tipos:['RESTAURANT']) llega como INTERNAL_SERVER_ERROR 'Error interno', así que la app no distingue un dato malo de un fallo del servidor. (`utils/exception_handler.py · schema/extensions.py (máscara de errores; sitio exacto sin localizar)`) Hecho cuando: Dejar pasar los errores de validación de variables (código BAD_USER_INPUT) y enmascarar solo los inesperados.
- **[F✔] #66 El límite de login por IP bloquea también al usuario legítimo.** Tras ~3 logins fallidos la IP queda bloqueada un minuto, incluido un login correcto. Con IPs compartidas (CGNAT) un tercero puede bloquear a otros. (`utils/rate_limit.py · schema/auth (login)`) Hecho cuando: Límite por IP + correo, con margen mayor por IP; mismo mensaje sin enumerar cuentas.

## Cerradas por la retirada de wallet, Stripe y QvaPay

Ya no aplican porque el código se eliminó (wallet) o se comentó (Stripe, QvaPay). Si se reactiva Stripe o QvaPay, reabrir las que lo indican.

| # | Era | Por qué se cierra |
|---|---|---|
| 6 | P0: Ejecutar las pruebas con Mongo real y el job stripe-transactions | El job stripe-transactions y sus pruebas se comentaron junto con Stripe (DESACTIVADO-STRIPE). Si se reactiva Stripe, reabrir. |
| 7 | P0: Conciliar los pagos históricos ambiguos | Los intentos y recargas ambiguos eran de Stripe y de la wallet; ambos se retiraron. Lo que queda de dinero guardado pasa a la tarea #67. |
| 10 | P1: Transferencia y retiro del wallet no son atómicos | La wallet se eliminó: no hay transferencias ni retiros que hacer atómicos. |
| 12 | P1: Un manager puede sacar fondos de la sucursal a su cuenta personal | La wallet se eliminó: ya no se puede sacar fondos de la sucursal. |
| 13 | P1: QvaPay: cancel sin autenticación y un pago posterior se pierde en silencio | QvaPay se comentó (webhooks, servicio y mutation): ya no hay cancel ni pago posterior que perder. Si se reactiva, reabrir. |
| 22 | P2: Saldos en float | Los saldos en float eran de la wallet, que se eliminó. |
| 42 | P2: Caché, datos personales y "recarga exitosa" antes de tiempo | La recarga de wallet desaparece del backend; el cliente muestra la pantalla hasta que se retire (#70). La parte de caché y datos personales de la tarea sigue en #39. |

## Transversal

- **JWT duplicado en el body GraphQL** en todos los clientes (además del header): quitarlo cuando el backend deje de exigir el argumento `jwt` (no romper clientes publicados; usar `deprecation_reason`).
- **Contrato de errores:** el backend ya emite `UNAUTHENTICATED`; confirmar que producción también antes de depender de él en los clientes.
- **Propagar la verificación:** los `?` se cierran con un test o una lectura directa antes de escribir el arreglo.

## Orden sugerido

1. P0 #67 (saldos existentes, dinero real) y #68-#70 (apps sin wallet) antes de desplegar nada del backend; luego #71.
2. P0 #55-#56 (pedidos que no se pueden cerrar, dinero perdido) junto con #1-#4: todos acotados.
3. P0 #1-#4 (acotados, no dependen de nada más). Confirmar en Railway antes de tocar #1.
4. P0 #5 junto con staging y CI (el plan ya lo ordenaba así).
5. P1 #57-#63 de las pruebas de flujo (#57 es una línea) y P1 #8-#18, empezando por #8 (revocación) y #9.
6. Clientes: LlegoApk y AppMensajeros primero (son los más atrasados); luego LlegoiOS, LlegoBusiness y Panel Admin.
7. Decisiones de producto pendientes: #11, visibilidad de negocios, dónde se registra la comisión del efectivo (#63), credenciales excluidas.

## No verificado

Variables reales de Railway, restricciones de claves en Google Cloud, comportamiento de producción frente a `UNAUTHENTICATED`, y todo lo marcado con `?`. Ninguna prueba de los clientes se ha ejecutado en dispositivo. La retirada se probó en local (suite de tests sin fallos nuevos y flujo de pedido en vivo); no se ha desplegado ni compilado ninguna app. Las pruebas de flujo (#55-#66) solo cubrieron efectivo y transferencia: faltan wallet, Stripe, QvaPay, USDT, KYC de efectivo, reembolsos, pushes y seguimiento del mensajero.
