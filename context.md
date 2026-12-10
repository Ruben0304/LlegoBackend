# Llegó Backend — Contexto maestro

Documento único de referencia para trabajar en este repo. Sustituye a los `.md` sueltos
que había en la raíz (Kiro specs, transcripciones de Codex, READMEs de features).

Todo lo que dice este documento está verificado contra el código con referencias
`archivo:línea`. Si algo no cuadra, **gana el código** — y corrige este archivo.

---

## 1. Qué es

API de Llegó: plataforma de delivery multi-negocio para Cuba. FastAPI + GraphQL
(Strawberry) + MongoDB, con Qdrant para búsqueda semántica y Gemini/Anthropic para
el asistente de IA.

Sirve a seis clientes, todos en repos separados:

| App | Repo | Plataforma | Rol |
|---|---|---|---|
| Llegó (cliente) | `LlegoApk` | Android / Kotlin + Compose | Pedir |
| Llegó (cliente) | `LlegoiOS` | iOS / SwiftUI (Apollo iOS) | Pedir |
| LlegoBusiness | `LlegoBussisnes` (sic) | Kotlin Multiplatform, Android + iOS (Compose Multiplatform, Apollo Kotlin 4) | Negocio: aceptar, preparar |
| AppMensajeros | `AppMensajeros` | Kotlin Multiplatform, Android + iOS | Chofer: recoger, entregar |
| Web | `LlegoWeb` | Astro 5 + Svelte 5, SSR con `@astrojs/node` | Web pública (marketing, legales), registro de socios en `/negocios` (§15) y paneles de tutoriales/tipos de negocio; proxy GraphQL en `/api/graphql` |
| Panel Admin | `llegoadmin` (proyecto Xcode `Panel Admin`) | SwiftUI (macOS + iOS) | Operación interna de los fundadores |

No hay codegen automático de GraphQL desde este repo: no existe `codegen.yml` ni
`.graphqlconfig`. Cada app maneja su propio schema. `LlegoApk` en concreto tiene el
`schema.graphqls` desactualizado, y por eso su código de pagos usa JSON crudo en vez de
Apollo codegen.

---

## 2. Cómo se ejecuta

```bash
python -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
cp .env.example .env     # y rellenar
python main.py           # o: uvicorn main:app --reload --host 0.0.0.0 --port 8000
```

- **`ENVIRONMENT` vale `production` si no se define** (cambio del 9 nov): sin él no hay /docs, /redoc, /openapi.json ni GraphiQL. En local hay que poner `ENVIRONMENT=development` en `.env`; `tests/conftest.py` y el CI ya lo fijan.
- GraphQL: `/graphql` (GraphiQL solo si `environment == "development"`, [main.py:170](main.py:170))
- SDL en vivo: `GET /graphql/schema` y `GET /graphql/schema.graphql` ([main.py:194](main.py:194))
- Docs REST: `/docs` — **solo en development** ([main.py:34](main.py:34))
- Health: `GET /` y `GET /health/redis` ([main.py:182](main.py:182)) — `/health/redis` solo dice `connected` y `version`; nunca la URL (llevaba la contraseña)

Python 3.11+ (el `.venv` local es 3.12). `strawberry-graphql==0.232.0` y
`pydantic <2.11` están pineados; no los subas sin revisar.

**Deploy:** Railway, pero **no hay Procfile, Dockerfile ni railway.toml en el repo**.
El comando de arranque vive en el dashboard de Railway. Si necesitas cambiarlo, no lo
busques aquí.

### Variables de entorno

Obligatorias (sin default — la app no arranca sin ellas), [core/config.py:12](core/config.py:12), [:27](core/config.py:27), [:195](core/config.py:195):
`MONGODB_URL`, `GEMINI_API_KEY`, `AWS_ACCESS_KEY_ID`, `AWS_SECRET_ACCESS_KEY`,
`AWS_DEFAULT_REGION`, `AWS_ENDPOINT_URL`, `S3_BUCKET_NAME`.

**Secretos:** ni la URL de MongoDB ni claves en el código (los scripts y seeds leen `MONGODB_URL`
del entorno; `tests/test_secretos_y_saldo.py` falla si un archivo versionado lleva una URL de
Mongo con contraseña). Stripe está desactivado: `/stripe/config` ya no existe. `depositMoney` se eliminó con la wallet.

El resto tiene default y está agrupado en [core/config.py](core/config.py): Qdrant (`:15`), IA y
cuotas (`:26`), cash-KYC (`:33`), feature flags de rollout (`:41`), auth (`:64`),
push APNs/FCM (`:72`), Apple web + `WEB_AUTH_CALLBACK_URLS` (`:85`, ver §6), CORS (`:107`),
`WEB_PROXY_SECRET` (`:120`, secreto compartido con LlegoWeb, ver §6 "IP del cliente"),
Redis y caché (`:130`), Stripe (`:156`), QvaPay (`:161`), TronDealer (`:177`),
comisiones (`:185`), `ADMIN_API_KEY` (`:192`).

---

## 3. Arquitectura por capas

```
api/ + schema/   ← interfaz (REST y GraphQL)
services/        ← lógica de negocio
repositories/    ← acceso a datos (Mongo + Qdrant)
domain/          ← modelos Pydantic
clients/         ← infraestructura (Mongo, Qdrant, Gemini, S3)
core/            ← configuración
utils/           ← auth, serialización, caché, S3, rate limit
scripts/         ← seeds, migraciones, utilidades de un solo uso
```

Reglas:
- Entidades solo en `domain/`, nunca en la raíz.
- Lógica de negocio en `services/`, persistencia en `repositories/`.
- Importa repos desde las instancias ya exportadas en [repositories/__init__.py:60](repositories/__init__.py:60), no instancies clases nuevas.
- Scripts de un solo uso en `scripts/`.

**Organización de `services/`** (por dominio; los imports son `services.<paquete>.<módulo>`):

| Paquete | Contenido |
|---|---|
| `orders/` | `service.py` (ciclo de vida del pedido) + mixins `schedule`, `currency`, `snapshots`, `notifications`, `payments`, `expiry`, `delivery`, `tracking`, `modifications`; `utils.py`, `order_timeout_worker.py` |
| `payments/` | `service.py`, `cash_kyc.py` (mixin), proveedores, QvaPay, TronDealer, `shortcut_transfer_service.py` |
| `access/` | permisos y accesos, invitaciones, aprobación de negocios, solicitudes de socios, acceso de mensajeros |
| `couriers/` | presencia y push de mensajeros |
| `menus/` | OCR y búsqueda de cartas |
| `ai/` | asistente RAG, cuotas, detección de productos, recomendaciones, análisis de errores |
| `discovery/` | feed, ranking, taste vectors, búsqueda vectorial e indexado en Qdrant |
| `kyc/`, `embeddings/` | KYC de efectivo y embeddings |

**Límite de capas (se comprueba en CI):** `tests/test_arquitectura_capas.py` impide que (1) `services/`,
`repositories/`, `clients/`, `utils/` y `domain/` importen de `schema/` o `api/`, y (2) que los resolvers
escriban en repositorios (`*_repo.create/update/delete/...`). La deuda actual está en
`tests/layering_baseline.json` (5 imports hacia arriba, 130 escrituras en 33 resolvers) y solo puede
bajar: al mover lógica a un servicio, regenera con `python tests/test_arquitectura_capas.py`. Ejemplo ya
hecho: `services/couriers/delivery_service.py` (presencia, ubicación en vivo y asignación manual), que
antes vivía dentro de `schema/orders/mutations.py`; la escritura de presencia está en
`services/couriers/presence_store.py`.

`OrderService` y `PaymentService` son una sola clase hacia fuera que hereda de esos mixins; un test que
sustituya un nombre de módulo debe parchearlo en el módulo donde se usa (`tests/orders_patch.py` lo hace
para los de pedidos). Con `pytest` a secas no se importa `services`: usa `python -m pytest` o
`scripts/ci/run_tests.py`.

Los scripts sueltos de la raíz (`create_kyc_indexes.py`, `create_test_invoice.py`, `seed_demo_store.py`) ya viven en `scripts/`; se eliminaron los duplicados `export_schema.py` y `export_schema_direct.py` (queda `scripts/export_schema.py`). Los documentos de remediación están en `docs/remediacion/` y el registro diario en `docs/analisis-de-cambios.md`.

---

## 4. Datos

### MongoDB

Base `llego`. **La colección de negocios se llama `bussisnes`** — el typo es
intencional y hay que mantenerlo por compatibilidad ([repositories/business_repository.py:44](repositories/business_repository.py:44)).

Colecciones principales y su repo:

| Colección | Entidad | Repo |
|---|---|---|
| `users` | `User` | `user_repository.py`, `auth_repository.py` |
| `bussisnes` ⚠️ | `Business` | `business_repository.py` |
| `branches` | `Branch` | `branch_repository.py` |
| `products` | `Product` | `product_repository.py` |
| `orders` | `Order` | `orders_repository.py` |
| `delivery_persons` | `DeliveryPerson` (`approved`: acceso de chofer, §15) | `orders_repository.py:1028` |
| `partner_requests` | `PartnerRequest` (registro de socios, §15) | `partner_request_repository.py` |
| `order_location_updates` | `OrderLocationUpdate` | `orders_repository.py:1284` (TTL 24 h) |
| `branch_delivery_requests` | `BranchDeliveryRequest` | `orders_repository.py:1337` |
| `payment_attempts` | `PaymentAttempt` | `payments_attempt_repository.py` |
| `payment_methods` | `PaymentMethod` | `payment_method_repository.py` |
| `wallet_transactions` | — | **sin código** (wallet eliminada, la colección queda sin uso) |
| `qvapay_invoices` | `QvaPayInvoice` | `qvapay_repository.py` (**comentado**) |
| `trondealer_wallets` | `TronDealerWallet` | `trondealer_repository.py` |
| `pending_payouts` | `PendingPayout` | `payout_repository.py` |
| `kyc_verifications` | `KycVerification` | `kyc_verification_repository.py` |
| `kyc_audit_events` | `KycAuditEvent` | `kyc_audit_event_repository.py` |
| `pagos` | `SmsOcr` (capturas OCR de SMS bancarios, **no** pagos genéricos) | `payment_repository.py` |
| `branch_menus` | `BranchMenu` (OCR de cartas de menú por sucursal) | `branch_menu_repository.py` |
| `platform` | `Platform` (doc único, `_id: "platform"`) | `platform_repository.py` |

El resto (`combos`, `showcases`, `variant_lists`, `searches`, `feedbacks`, `surveys`,
`ad_campaigns`, `promo_requests`, `platform_banners`, `tutorials`, `device_tokens`,
`app_config`/`business_app_config`/`courier_app_config`,
`error_logs`, `business_access`, `branch_invitations`, `delivery_zones`, `chat_messages`…) sigue el
mismo patrón: un repo por colección en `repositories/`.

### Índices

Se crean en el arranque desde [clients/mongodb_client.py:15](clients/mongodb_client.py:15), en ~12 funciones
`_create_*_indexes()`, cada una con su propio `try/except` que solo loguea. **Un fallo
creando índices no tumba el arranque ni bloquea los demás grupos.**

Tienen índices explícitos: `orders`, `users`, `products`, `branches`, `error_logs`,
`branch_invitations`, `business_access`, `favorites_cart`, `searches`, `branch_likes`,
`chat_messages`, `delivery_zones`, `branch_delivery_requests`, `qvapay_invoices`,
`trondealer_wallets`, `pending_payouts`, `payment_methods`, `tutorials`,
`delivery_persons`, `order_location_updates`, `partner_requests`, `platform_banners`.

**No tienen ninguno**: `bussisnes`, `payment_attempts`, `kyc_verifications`, `combos`,
`showcases`, `variant_lists`, `wallet_transactions`, `promo_requests`, `ad_campaigns`.
`bussisnes` es de las colecciones más consultadas y va a `_id` pelado.

### Qdrant

Cuatro colecciones: `products`, `branches`, `businesses`, `users`
([clients/qdrant_client.py:15](clients/qdrant_client.py:15)). Los repos de business/branch/product escriben en
Mongo **y** en Qdrant en cada write (atributos `mongo_collection_name` +
`qdrant_collection_name`). No hay abstracción que garantice que no se desincronicen: si
añades búsqueda a una entidad nueva tienes que replicar el patrón a mano.

`ensure_collections_and_indexes()` es idempotente y **nunca tumba el arranque** si falla.

---

## 5. GraphQL

`Query` y `Mutation` se componen por herencia múltiple de ~24 clases por feature
([schema/schema.py:69](schema/schema.py:69), [:110](schema/schema.py:110)); `Subscription` solo de `OrderSubscription` +
`AiAssistantSubscription` ([:142](schema/schema.py:142)).

Módulos en `schema/`: `ads, ai_assistant, app_config, auth, branch_likes, branch_menus, branches,
business_types, businesses, categories, combos, error_logs, favorites_cart, feed,
feedbacks, invitations, orders, partner_requests, payments, platform_banners,
product_categories, products, promos, promotional_videos, searches, shortcut_transfers,
showcases, surveys, sync, tutorials, users, variant_lists, wallet`. Los más grandes con diferencia son `orders`
(24 queries / 26 mutations / 6 subscriptions) y `payments` (16 / 16).

### Autenticación — esto es lo que más sorprende

**No hay middleware de auth.** El contexto GraphQL nace con `user_id = None` y
`user_role = None` en cada request ([main.py:119](main.py:119)). Se rellena **dentro de cada
resolver**, llamando en la primera línea a `apply_optional_jwt` / `require_auth` /
`require_role` ([utils/graphql_auth.py:9](utils/graphql_auth.py:9)).

Por eso casi todos los resolvers declaran un argumento `jwt: String!`: el token viaja en
la operación, no en la cabecera. Es deliberado (sirve igual para HTTP y para WebSocket).

- JWT: HS256, **dura 30 días**, sin refresh token; lleva el claim `tv` (versión de sesión, ver «Revocación de sesiones» abajo) ([utils/auth.py:18](utils/auth.py:18), [:137](utils/auth.py:137)).
- `decode_access_token` se traga toda excepción y devuelve `None` ([utils/auth.py:162](utils/auth.py:162)).
- Roles reales: `customer`, `admin`, `manager`, `risk_admin`.
- El registro crea siempre `role="customer"`. No hay mutation para cambiarlo: los roles admin se ponen a mano en la BD.
- `register` valida con `validar_registro` (`schema/auth/mutations.py`): nombre 1–100, correo con formato y ≤254 (se guarda en minúsculas), contraseña 8–128, teléfono opcional (≤32). Error `VALIDATION_ERROR` en español. El login no aplica la regla de 8.
- `require_role` se invoca a mano en 43 sitios. No hay `PermissionExtension` ni registro
  central: **si olvidas la llamada, el resolver queda abierto.**

`get_current_user_id_from_header` ([utils/auth.py:246](utils/auth.py:246)) es solo para REST.
`require_admin_user_from_header` ([utils/auth.py:262](utils/auth.py:262)) es su variante para admins con
sesión de usuario (JWT con `role == "admin"`; 401 sin token, 403 con otro rol): el
equivalente REST de `require_role(..., ["admin"])`, usado por `/upload/tutorial/*`,
`/upload/promotion/*` y `/upload/platform-banner/image`.
`require_admin_api_key` ([utils/auth.py:293](utils/auth.py:293)) es una clave estática compartida, solo para
endpoints REST de ops — **nunca para GraphQL**, porque una clave estática embebida en una
app distribuida la puede extraer cualquiera.

### Revocación de sesiones (`tokenVersion`)

`users.tokenVersion` existe **solo en el documento Mongo** (no está en `User` ni en `UserType`).
`create_access_token` añade `tv` leyendo ese valor (lectura fresca). `utils/token_version.py` (`sesion_vigente`)
rechaza un token cuyo `tv` sea menor que el actual **o cuyo usuario ya no exista** (cuenta borrada); un token sin `tv` se acepta, y un `user_id` que no es ObjectId se trata como vigente. El «no existe» también se cachea. Se comprueba en `apply_optional_jwt`
(GraphQL, «Sesión caducada», `UNAUTHENTICATED`) y en los chequeos REST (`get_current_user_id_from_header`,
`require_admin_user_from_header`, `_require_admin` de `admin_tests.py`). Caché por proceso de 30 s (tope 10.000
entradas): tras `logoutAllSessions(jwt)` los otros workers aceptan el token viejo hasta 30 s. La lectura usa un
`pymongo.MongoClient` síncrono (timeouts 1 s) porque `require_auth` es síncrono; **si Mongo no responde falla abierto**
(se acepta el token, pausa de 10 s sin reintentar). Sin flujo de cambio de contraseña, nada más lo incrementa.

### Convenciones

- snake_case en Python → camelCase en GraphQL (Strawberry por defecto, sin override).
- **Dos estilos de paginación conviven**:
  - Relay (`edges` + `pageInfo`, cursores) en [schema/pagination.py](schema/pagination.py) → búsqueda y browse público.
  - Offset (`rows` + `totalCount` + `hasMore`) → listados de admin.
- Errores: `raise Exception("mensaje en español")`. No hay jerarquía de errores tipados.
- `ErrorLoggingExtension` ([schema/extensions.py:133](schema/extensions.py:133)) captura toda excepción no
  controlada, la guarda en `error_logs` y lanza un análisis con Gemini en background (que
  acaba en un push a los admins). Se salta los errores esperados de
  `EXPECTED_ERROR_PREFIXES` ([:19](schema/extensions.py:19)): hoy solo `COURIER_NOT_APPROVED`, que la
  app de mensajeros de un usuario sin aprobar recibe en cada sondeo.
- `MaskUnexpectedErrors` ([schema/extensions.py:96](schema/extensions.py:96)) sustituye por "Error interno. Inténtalo de nuevo en unos
  minutos." los errores de **fallo interno** (`should_mask_error`, [:83](schema/extensions.py:83)): `AttributeError`,
  `KeyError`, `TypeError`, Mongo/BSON, `ValidationError` de pydantic, red/`OSError`… y los
  `Exception("…{e}")` que repiten el texto de uno de ellos. Los mensajes de negocio
  (`Exception`/`ValueError`/`RuntimeError` con texto propio, `CourierNotApprovedError`…) y los
  errores de validación de la query llegan igual. Conserva `original_error`, así que
  `ErrorLoggingExtension` sigue registrando el fallo real. Si añades un error de negocio con
  un tipo de la lista (p. ej. `KeyError`), lánzalo como `ValueError` o no llegará al cliente.
- `LastSeenExtension` ([schema/extensions.py:215](schema/extensions.py:215)) escribe `users.lastSeenAt`, throttled a
  una vez por hora por usuario. Es la **única** señal de actividad que tiene el backend:
  el login no escribe nada y el JWT es stateless. El tráfico REST no pasa por aquí.

### Subscriptions — rotas con más de un worker

`OrderPubSub` ([schema/orders/subscriptions.py:32](schema/orders/subscriptions.py:32)) es un `dict` de colas en memoria
**del proceso**, con un comentario explícito de "reemplazar con Redis en producción".
Si publisher y subscriber caen en workers distintos, el evento no llega nunca.

La excepción es `couriers_presence_stream` ([:205](schema/orders/subscriptions.py:205)), que lee Redis directamente y sí
funciona multi-worker.

**Eventos de sucursal** (`newBranchOrder` → canal `branch:{branchId}`, `branchOrderUpdated`
→ `branch_updates:{branchId}`), para la app de negocios. Los publica
`OrderService._publish_branch_order_event` ([services/orders/service.py:2704](services/orders/service.py:2704)):

- `newBranchOrder`: al crear el pedido y cuando el cliente lo reenvía (vuelve a
  `pending_acceptance`: la tienda tiene que responder otra vez).
- `branchOrderUpdated`: en cada cambio de estado (todo lo que pasa por
  `_emit_tracking_event`: `update_status`, `mark_order_paid`, modificar/reenviar, escalado
  por timeout) y de pago (el cliente pulsa "Pagar", pagos registrados sin cambio de estado,
  y los webhooks de QvaPay/TronDealer vía `publish_branch_order_changed`, porque escriben
  el pedido directo en Mongo). Si añades otro camino que cambie un pedido fuera de
  `update_status`, publica tú también.
- Los pings de ubicación del chofer **no** publican en `branch_updates`: `updateDeliveryLocation`
  (cada ~10 s por pedido activo, AppMensajeros `MapScreen.kt`) llama a
  `_emit_tracking_event(order, publish_to_branch=False)`, porque no cambian ni el estado ni
  el pago. Tampoco mandan pushes (antes cada ping le repetía al cliente "Tu pedido está en
  camino"). El mapa en vivo de la sucursal va por `deliveryLocationUpdated`
  (`delivery_location:{orderId}`). Si añades otro caller de `_emit_tracking_event` que no
  sea un cambio de estado o de pago, pasa también `publish_to_branch=False`.
- Publicar nunca rompe ni frena la operación: solo encola, y un fallo se loguea.
- Mismo límite multi-worker que el resto: la app debe seguir refrescando por HTTP.

`orderUpdated` sigue sin publicador, así que no emite.

**Autorización.** Como en queries y mutations, cada subscription comprueba quién escucha
antes de suscribirse al canal (helpers en [:106](schema/orders/subscriptions.py:106)–[:144](schema/orders/subscriptions.py:144)). El JWT viaja en el
argumento `jwt` (el contexto WebSocket nace sin usuario; `connection_init` no se lee):

| Subscription | Quién puede escuchar |
|---|---|
| `orderTrackingStream`, `orderUpdated`, `deliveryLocationUpdated` | `OrderService.user_can_access_order`: cliente dueño, dueño/manager de la sucursal (`access_checker`), mensajero asignado, o `admin`/`manager` de plataforma |
| `newBranchOrder`, `branchOrderUpdated` | dueño/manager de esa sucursal (`access_checker.check_branch_access`) o `admin`/`manager` |
| `couriersPresenceStream` | solo `admin`/`manager`, igual que la query `adminCouriersPresence` |

**Denegar sin cerrar el stream** (`orderUpdated`, `deliveryLocationUpdated`,
`newBranchOrder`, `branchOrderUpdated`; [:148](schema/orders/subscriptions.py:148)–[:197](schema/orders/subscriptions.py:197)). Ninguna de las cuatro
se suscribe al canal si no hay permiso, pero tampoco termina el stream al momento:

- Sin credenciales (ni `jwt` ni usuario en el contexto): el stream **queda abierto sin
  emitir nada** hasta que el cliente lo cierre. Se loguea un warning al abrirlo.
- `jwt` inválido, pedido inexistente o sin acceso: el error llega tras
  `SUBSCRIPTION_DENIED_DELAY_SECONDS` (30 s, [:165](schema/orders/subscriptions.py:165)).

El motivo es la versión actual de LlegoBusiness. Abre `newBranchOrder` y
`branchOrderUpdated` (dos por sucursal) y `deliveryLocationUpdated` (en
`DriverLocationDialog`) **sin** `jwt`, y su WebSocket tampoco manda `Authorization`.
Si el servidor responde `data{errors}` + `complete` (graphql-ws) o `error`
(graphql-transport-ws), Apollo Kotlin 4 no lanza excepción: completa el flow,
`OrderSubscriptionSource` lo descarta con `mapNotNull` y
`SubscriptionManager.collectWithReconnect` (un `while (true)` que solo espera y cuenta
reintentos en el `catch`) **se vuelve a suscribir al instante**. Con un cierre
inmediato, cada dispositivo entraría en un bucle de reconexión a velocidad de RTT (dos
por sucursal), con un traceback de `strawberry.execution` por intento en el log.
`orderTrackingStream` y `couriersPresenceStream` siguen fallando al momento: ya pedían
JWT antes y sus clientes lo mandan.

Efecto en las apps de negocio que no se actualicen:

- `newBranchOrder` / `branchOrderUpdated`: sin `jwt` no reciben eventos (antes tampoco: no
  había publicador). Los pedidos les siguen llegando por las queries (polling).
- `deliveryLocationUpdated`: el diálogo de ubicación del chofer se queda sin posición
  (sin error visible). Es el precio de cerrar §12.5: antes cualquiera con un `orderId`
  seguía al chofer.

**Orden de despliegue.** Primero este backend (los `jwt` nuevos son opcionales y no
rompen ninguna operación existente); después la versión de LlegoBusiness que añade
`$jwt: String` a `NewBranchOrder.graphql`, `BranchOrderUpdated.graphql` y
`DeliveryLocationUpdated.graphql` y pasa el token de `TokenManager`. Al revés no
funciona: el backend anterior rechaza esas operaciones en la validación
(`Unknown argument 'jwt' on field 'Subscription.newBranchOrder'`). Esa versión de la app debe además esperar y contar el reintento en
`collectWithReconnect` cuando el flow termina normalmente o llega una respuesta con
errores, no solo en el `catch`.

Si necesitas tiempo real fiable hoy, haz polling HTTP, no subscriptions.

### Banners del feed (`platformBanners`)

Carrusel 16:9 que crean los admins y que LlegoiOS (`graphql/feed/GetPlatformBanners.graphql`)
y LlegoApk (`ProductFeedRepository.fetchPlatformBanners`, JSON crudo) piden con
`platformBanners(appTarget: "customer")`. Colección `platform_banners`
([domain/platform_banners.py](domain/platform_banners.py), [schema/platform_banners/](schema/platform_banners/)):

- `platformBanners(appTarget: String! = "customer")` es **pública**: activos y dentro de
  su ventana opcional `[startAt, endAt)`, ordenados por `order`. Un `appTarget`
  desconocido devuelve `[]`. `imageUrl` es la URL firmada del `imagePath`; `actionUrl` es
  `https://wa.me/<dígitos>` si hay `whatsapp` (un número cubano sale con `53`), si no el
  `link`, si no null ([services/platform_banners.py](services/platform_banners.py)). Las apps priorizan
  `branchId` (abrir la tienda) sobre `actionUrl`.
- Gestión solo `admin`: `adminPlatformBanners`, `createPlatformBanner` (sin `order` va al
  final), `updatePlatformBanner` (parcial; un null explícito borra un campo opcional),
  `setPlatformBannerActive`, `reorderPlatformBanners(ids)` (order = posición; todos de la
  misma app) y `deletePlatformBanner` (borra también la imagen, best-effort). La imagen se
  sube antes a `POST /upload/platform-banner/image` (admin, recorte 1920x1080 como las
  portadas). Panel Admin aún no tiene pantalla para esto.

### Versiones mínimas y mantenimiento de las apps

Tres queries públicas (sin JWT: las apps las consultan al arrancar, antes del login)
con la misma forma — `android`/`ios` con `minVersion` y `currentVersion`, `maintenance`
(`enabled`, `message`), `updateMessage`, `changelog`, `releaseDate` — y su mutation de
admin con actualización parcial ([schema/app_config/](schema/app_config/)):

| App | Query | Mutation | Colección (caché Redis) |
|---|---|---|---|
| Cliente | `appConfig` | `updateAppConfig` | `app_config` |
| Negocios | `businessAppConfig` | `updateBusinessAppConfig` | `business_app_config` |
| Choferes (AppMensajeros) | `courierAppConfig` | `updateCourierAppConfig` | `courier_app_config` |

`android` lleva además `apkSha256` (opcional, SHA-256 en hex minúsculas; `""` lo borra, `null` no cambia). Es el hash de **un** APK: los APK por arquitectura (`/download/android?abi=`) tienen hashes distintos, así que hoy solo sirve para el universal. LlegoApk lo usará cuando se regenere su schema.
`setFeedSectionOrden` registra en el log quién cambia el orden de una sección (`user_id`, `section_id`, orden anterior y nuevo).

Cada colección tiene un único documento. Las de cliente y negocios se crearon a mano y su
mutation falla si no existe; `courier_app_config` nace vacía, así que `courierAppConfig`
devuelve null (la app no bloquea nada) hasta que la primera `updateCourierAppConfig` crea
la config inicial (versiones `0.0.0`, sin mantenimiento) y aplica los cambios. AppMensajeros
bloquea si la versión instalada < `minVersion`, muestra mantenimiento si `enabled` y avisa
si < `currentVersion`; si la query falla, no bloquea.

`platformFeatures` (pública, sin documento propio) dice si QvaPay, USDT y el KYC de efectivo
están activos en la plataforma: los dos primeros si su `method` está en
`ENABLED_PAYMENT_METHOD_TYPES` **y** en `ENABLED_DIGITAL_PROVIDER_CODES` (lo mismo que exige
`initiatePayment`), el KYC si `CASH_KYC_FEATURE_ENABLED`. LlegoBusiness oculta esos ajustes de
la sucursal mientras estén apagados; al activarlos aparecen sin publicar una versión nueva.

---

## 6. REST

`api/routes.py` agrega todos los routers sin prefijo ni dependencia de auth global.

| Router | Prefijo | Auth |
|---|---|---|
| uploads | `/upload` | JWT por cabecera; `/upload/tutorial/*`, `/upload/promotion/*` y `/upload/platform-banner/*` además rol `admin` |
| apple_auth | `/apple` | Público (flujo OAuth, por diseño); destinos del callback en lista blanca (abajo) |
| error_logs | `/api/error-logs` | `ADMIN_API_KEY`, salvo `POST /mobile-report` (público a propósito: intake de crasheos) |
| kyc | `/kyc` | JWT |
| device_tokens | `/api/device-tokens` | `ADMIN_API_KEY` para listar y `cleanup-invalid`; `/register` y `/unregister` públicos a propósito (equivalen a las mutations públicas `registerDeviceToken`/`unregisterDeviceToken`) |
| push_notifications | `/api/push` | `ADMIN_API_KEY` (todo el router) |
| users | `/users` | JWT |
| stripe | `/stripe` | **desactivado (comentado, no montado)** |
| product_detection | `/products` | JWT |
| shortcuts | `/shortcuts` | `X-API-Key` estática |
| qvapay_webhooks | `/api/v1` | **desactivado (comentado, no montado)** |
| trondealer_webhooks | `/api/v1/webhooks` | HMAC-SHA256 |
| admin_payouts | `/admin` | Bearer estático (`ADMIN_API_KEY`) |
| admin_tests | `/admin` | JWT con `role == "admin"` |
| legal | — | HTML público |
| (raíz, [api/routes.py](api/routes.py)) | `/payments/validate` | JWT por cabecera + rate limit `RATE_LIMIT_UPLOADS` (6/min por usuario) |

`api/endpoints/qvapay_test.py` existe pero **no está montado** — router muerto.

Ninguna app ni el Panel Admin llaman a `/api/push` ni a `/api/device-tokens`: las apps
registran el token por GraphQL y el panel solo usa GraphQL y `/upload/promo/*`.

### Apple Sign-In web: lista blanca de destinos

`GET /apple/start?redirect_scheme=…` guarda en el `state` a dónde redirigirá
`POST /apple/callback` con `?code=<código de un solo uso>&state=…`: el JWT ya NO viaja en la URL. La app canjea el código con `POST /apple/exchange` (`{code, state}` → `{access_token, token_type, user}`; un código dura 60 s, se canjea una vez de forma atómica y se guarda solo su sha256 en `auth_codes`, con índice TTL). Mientras las apps publicadas esperen `?token=`, `APPLE_REDIRECT_LEGACY_TOKEN=true` lo añade además del código (default `false`). Limitación: el `state` vuelve en la misma URL que el código, así que una app que robe el esquema `llego://` puede canjear antes; cerrarlo del todo requiere PKCE. Por eso solo acepta
([api/endpoints/apple_auth.py:27](api/endpoints/apple_auth.py:27), [:44](api/endpoints/apple_auth.py:44)):

- `llego` → `llego://auth/callback` (LlegoApk). Es también el default sin parámetro.
- `llegobusiness` → `llegobusiness://auth/callback` (LlegoBusiness Android).
- Una URL de `WEB_AUTH_CALLBACK_URLS` (separadas por comas; por defecto
  `https://llegoweb-production.up.railway.app/auth/callback`), comparada exacta salvo la
  barra final. Es la vía de la web: `/apple/start?redirect_scheme=<URL url-encoded>`.

Cualquier otro valor → 400 y no se crea `state`. Antes aceptaba cualquier esquema y
`redirect_scheme=https://atacante/x?` se llevaba el token. El registro de socios de la web
(`/negocios`) ya pasa `redirect_scheme=<origen>/auth/callback`; el panel de tutoriales de
LlegoWeb aún llama a `/apple/start` sin parámetro (vuelve a `llego://`) y LlegoBusiness
Android tampoco pasa `redirect_scheme=llegobusiness`; tienen que pasarlo para volver a su
app/web.

### IP del cliente y rate limit

**Límites de login y escritura (9 nov).** `login` solo gasta cupo cuando falla (un login correcto no consume): 8 fallos/min por IP+correo y 60 fallos/min por IP; ya no hay límite por correo solo (un tercero no puede bloquear a la víctima desde otra IP). `register` 20/min por IP, `loginWithGoogle`/`loginWithApple` 60/min por IP. Por usuario: `createOrder`/`cancelOrder` 20/min, `initiatePayment`/`confirmPaymentSent` 30/min, `searchUsers` 30/min (valores en `RATE_LIMITS`, `utils/rate_limit.py`). Sin Redis cae a memoria por proceso. Los errores de validación de variables GraphQL salen con `extensions.code = "BAD_USER_INPUT"` y su mensaje (antes se enmascaraban como «Error interno»).

El rate limit por IP (GraphQL `rate_limit_graphql` y el `key_func` REST `get_user_or_ip`,
[utils/rate_limit.py](utils/rate_limit.py)) y la IP de los logs de errores salen de
`get_client_ip` ([utils/client_ip.py](utils/client_ip.py)). **Nunca** del `X-Forwarded-For`
que manda el cliente: antes se usaba su primer valor y, rotándolo, cada petición caía en un
cubo nuevo (§12.14). Orden:

1. **LlegoWeb con secreto.** La web llama al backend desde su servidor (proxy
   `/api/graphql`, login social), así que el backend vería la IP del servidor de la web y
   todos sus visitantes compartirían cubo. La web reenvía la IP del navegador en
   `X-Llego-Client-IP` (y en `X-Forwarded-For`) con `X-Llego-Proxy-Secret`; solo se usa si
   ese secreto coincide con `WEB_PROXY_SECRET` (`hmac.compare_digest`). Se prefiere la
   cabecera propia porque el edge de Railway reescribe `X-Forwarded-For` si la web entra por
   el dominio público. **Sin `WEB_PROXY_SECRET` (default) nunca se acepta una IP
   reenviada.** El valor tiene que ser el mismo en las variables de los dos servicios.
2. **`X-Real-IP`**: Railway la pone en el edge con la IP remota del cliente en cada petición
   HTTP (docs de Railway, Public Networking → Specs & Limits). Que el edge **sobrescriba** la
   que mande el cliente no está en la documentación: lo afirman moderadores de Railway en
   Central Station y un usuario reporta lo contrario. **Pendiente de comprobar en
   producción** tras desplegar: 45 peticiones anónimas seguidas de `{ tutorials { id } }`
   (límite `graphql`, 40/min) cambiando `X-Real-IP` en cada una tienen que acabar en error de
   rate limit hacia la 41; si pasan todas, el edge no la sobrescribe y esta regla no sirve.
   Por la red privada (`*.railway.internal`) no hay edge, pero ahí solo llegan servicios del
   proyecto.
3. **`request.client.host`** (conexión directa: local, tests). Detrás del edge suele ser la
   IP del proxy, compartida por todos; por eso no se usa `get_remote_address` de slowapi.

Las subscriptions toman la IP del WebSocket. La lista blanca opcional del webhook de
TronDealer usa el mismo helper y conserva la validación HMAC. Hay que verificar en staging
que el edge sobrescriba las cabeceras de IP antes de confiar en ellas.

---

## 7. Pedidos

### Estados

`OrderStatus` tiene **12** valores ([domain/orders.py:13](domain/orders.py:13)):

`pending_acceptance`, `modified_by_store`, `rejected_by_store`,
`awaiting_delivery_acceptance`, `pending_payment`, `payment_in_progress`, `accepted`,
`preparing`, `ready_for_pickup`, `on_the_way`, `delivered`, `cancelled`.

`PaymentStatus`: `pending`, `validated`, `completed`, `failed`, `cancelled` ([:33](domain/orders.py:33)).

Las transiciones válidas están en `ALLOWED_TRANSITIONS` ([domain/orders.py:403](domain/orders.py:403)).

### Flujo

1. Cliente crea → `pending_acceptance`
2. Negocio modifica → `modified_by_store` · rechaza → `rejected_by_store` · acepta → `awaiting_delivery_acceptance`
3. Cliente reenvía desde cualquiera de esos → `pending_acceptance`
4. Chofer acepta: efectivo → `accepted`; no efectivo → `pending_payment`
5. Cliente paga → `accepted`
6. Negocio: `accepted → preparing → ready_for_pickup`
7. Chofer recoge (desde `preparing` o `ready_for_pickup`) → `on_the_way`
8. Chofer entrega con código → `delivered`

### Timeouts

`services/orders/order_timeout_worker.py`, cada 60 s ([clients/lifespan.py:66](clients/lifespan.py:66)), actúa sobre
los pedidos con `deadlineAt` vencido. Plazos en `OrderService.STATUS_TIMEOUT_MINUTES`
([services/orders/service.py:80](services/orders/service.py:80)): 15 min en `pending_acceptance`,
`modified_by_store`, `rejected_by_store`, `awaiting_delivery_acceptance` y `pending_payment`;
30 min en `payment_in_progress`; 20 min en `accepted` (empezar la elaboración).
Al vencer se cancela, salvo que haya dinero de por medio (pagado o declarado como
enviado): entonces se escala a soporte (`requiresAttention`) y se borra el deadline
(`expire_order`, [:2463](services/orders/service.py:2463)).

### Pedidos programados (`scheduledFor`)

El cliente puede programar para hoy más tarde o para mañana (hora de Cuba); se valida
contra el horario de la sucursal de ese día, incluido su override diario.

- El plazo de aceptación de la tienda (`pending_acceptance`) y el resto de plazos previos
  (mensajero, pago, reenvío) **no cambian**.
- Los plazos que exigen empezar la elaboración (`accepted` y `payment_in_progress`)
  **nunca vencen antes de `scheduledFor - 30 min`**
  (`SCHEDULED_PREPARATION_LEAD_MINUTES`, [services/orders/utils.py:270](services/orders/utils.py:270)):
  `deadline = max(ahora + plazo normal, scheduledFor - 30 min)`.
- Se aplica al calcular el plazo (`_next_deadline_for_status`), en el worker (si el mínimo
  aún no llegó, corre el deadline y devuelve `"deferred"`: cubre pedidos viejos y los
  webhooks de QvaPay/TronDealer, que pasan a `accepted` sin recalcular el plazo) y en el
  `deadlineAt` expuesto por GraphQL (`order_to_type`), que es lo que usa la cuenta atrás de
  la app de negocios.
- `scheduledFor` puede llegar *aware* desde GraphQL y `deadlineAt` es UTC *naive*: se
  normalizan antes de compararlos.

### Horario de la sucursal: override diario ("solo hoy")

`Branch.schedule.temporaryStatus` lo escribe `setBranchDailyOverride`
([schema/branches/mutations.py:408](schema/branches/mutations.py:408)) desde el chip de estado de la app de
negocios, siempre con `date` = hoy. Reglas en [services/branch_hours.py](services/branch_hours.py):

- Con `date` (YYYY-MM-DD): aplica **solo ese día en hora de Cuba** (`America/Havana`).
  Sin `date` (legacy: seeds como la tienda demo, `updateBranch`): aplica indefinidamente.
- Cuando aplica: `temporallyClosed` cierra el día entero (también la cola de un turno
  nocturno de ayer); `openTime`/`closeTime` sustituyen al horario semanal ese día (pueden
  cruzar la medianoche); cualquier otra cosa no decide y manda el horario semanal.
- **"Abierto hoy" sin horas = horario normal** (decisión de producto). `temporallyOpen`
  sin `openTime`/`closeTime` ya no abre el día entero, con o sin `date`. Antes el switch
  "Abierto hoy" de la app de negocios (`BranchStatusChip.kt`), que manda
  `temporallyOpen=true` sin horas al deshacer un "Cerrado hoy", dejaba la sucursal
  abierta las 24 h. La tienda demo (seed con `temporallyOpen` legacy) sigue abierta
  porque su horario semanal ya es 00:00-23:59. La app de negocios dejará de escribir
  ese caso en la fase 2b (llamará a `clearBranchDailyOverride`).
- Como iOS/Android pintan "Abierto" con `temporallyOpen` sin mirar horas,
  `schedule_to_type` lo expone como `false` cuando el override no tiene horario especial
  (`exposed_temporally_open`), para que las apps calculen el estado con el horario
  semanal igual que el backend. Con horas se sigue exponiendo tal cual (y las apps
  siguen sin mirar esas horas: pintan "Abierto" todo el día).
- Lo usan `_is_branch_open_now` (pedido inmediato) y `_is_branch_open_at` (programado;
  aquí solo cuentan los overrides con fecha, los legacy se ignoran como antes).
- `schedule_to_type` ([schema/branches/utils.py:30](schema/branches/utils.py:30)) no expone un override con fecha
  distinta de hoy: iOS y Android leen `temporallyClosed`/`temporallyOpen` sin mirar la
  fecha.
- La mutación valida fecha y horas (las dos o ninguna, `HH:MM`) y las normaliza. Ojo:
  `updateBranch` con `schedule` reescribe `temporaryStatus` (lo borra si no lo manda).

### Borrados y límites de pedidos (9 nov)

- **Pedido en curso** = cualquier estado menos `delivered`, `cancelled` y `rejected_by_store` (`FINAL_ORDER_STATUSES`, `domain/orders.py`; contadores `count_active_for_*` en `orders_repo`).
- `deleteBranch` falla mientras la sucursal tenga pedidos en curso (desactivarla con `isActive=false` sí vale). `deleteBusiness` tiene el mismo guard.
- `requestAccountDeletion` falla con pedidos en curso del usuario como cliente, mensajero o dueño. El worker de borrado (`services/account_deletion_worker.py`, cada 24 h y al arrancar) desactiva sus negocios y sucursales antes de borrarlo y aplaza el borrado mientras queden pedidos activos.
- `createOrder` rechaza métodos de pago que no estén en `ENABLED_PAYMENT_METHOD_TYPES` (`PAYMENT_METHOD_NOT_AVAILABLE`; las sucursales demo se saltan la comprobación) y cualquier `promoCode` no vacío (`PROMO_CODE_INVALID`): no existe ningún sistema de códigos promocionales.
- El contador de intentos del código de entrega usa `ReturnDocument.AFTER` en el upsert: el primer código erróneo ya dice «incorrecto» y no «demasiados intentos».
- `searchUsers` para no admins devuelve `savedAddresses=[]` y anula los datos de cuenta ajenos. Roles vigentes: sin primera lectura válida los roles privilegiados se tratan como `customer` (falla cerrada) y la carga se reintenta con backoff.

### Límites, caja y sucursales (9 nov, 2.ª tanda)

- **Cantidad:** 50 por ítem y 200 por pedido (`_assert_order_quantity_limit` en `orders_service.py`; se aplica en `createOrder`, `modify_order_items` y `resubmit_order`).
- **Caja del efectivo:** al entregar un pedido en efectivo se escribe un registro en la colección `cash_settlements` (`cash_settlement_repository`, `_record_cash_settlement`): total cobrado, comisión (`serviceCharge`) y lo que debe el mensajero. Índice único por pedido. `deliveryEarnings` sigue sin fórmula definida.
- **Pagos:** `_reserve_attempt` reserva el intento antes de llamar al proveedor (sin carrera). TronDealer valida el token con `trondealer_usdt_contract` (`_is_expected_token`); **pendiente de confirmar con TronDealer: símbolo o contrato, y red BSC o TRON.**
- **Sucursales:** moneda por defecto `USD`; la transferencia exige cuentas bancarias (`require_transfer_accounts`; `payments/queries` oculta `transfer` si no hay); el KYC de efectivo solo lo cambian el dueño del negocio y admin (reenviar el mismo valor no da error); `deleteBusiness` falla con pedidos en curso en cualquiera de sus sucursales.
- **Acceso:** `access_checker` ignora a un dueño borrado o inactivo (`_user_can_hold_access`); las subscriptions de pedidos revalidan el acceso con `SubscriptionRevalidator` y cortan con `SubscriptionAccessRevoked`.
- **Moneda BOTH** exige `exchangeRate` válido al crear la sucursal (`createBranch`, registro de negocios) y al pasar a BOTH en `updateBranch` si no hay una guardada.
- `registerBusiness` / `registerMultipleBusinesses`: las sucursales heredan `isActive` del negocio (pendiente de aprobación = inactivas) y registran la ubicación con `store_locations_repo.upsert`. Antes esas dos líneas estaban dentro de un comentario por saltos de línea perdidos.
- Los regex que reciben texto del usuario (tutoriales, errores, búsquedas, métodos de pago) pasan por `re.escape`.
- **Tracking del mensajero:** `update_status` y `clear_delivery_person` filtran por `expected_delivery_person_id` en el propio update; `confirm_pickup`/`confirm_delivery` cambian primero el estado y después liberan al mensajero o liquidan el efectivo; `updateDeliveryLocation` revalida con `orders_repo.courier_holds_order` (update condicional). Al quitarle un pedido a un mensajero (`_release_courier_tracking`) se borra su `presence:courier:{id}:loc` de ese pedido y su `currentOrderId`. Observación sin tocar: `totalDeliveries` parece sumar 2 por entrega (`complete_delivery` se llama dos veces).
- `deleteBranch` y `updateBranch(isActive=false)` rechazan la última sucursal activa de un negocio.
- **Redis:** `utils/rate_limit.py` reintenta conectar cada 30 s en un hilo daemon si falla al arrancar. Los demás módulos leen `rate_limit.redis_client` en cada llamada (`_rl.redis_client`), no una copia al importar. El `limiter` de slowapi (REST) sigue fijando su `storage_uri` al importar y no se reengancha.
- `scripts/informe_saldos_wallet.py`: informe de solo lectura de los saldos de wallet que quedan en Mongo (decidir después qué hacer con ellos).

### Código de entrega

`deliveryVerificationCode` solo se expone al cliente dueño del pedido y solo en
`on_the_way`. El chofer **no** debe verlo: se lo dicta el cliente. Las apps de negocio y
chofer no pueden depender de ese campo.

Hay como mucho `MAX_DELIVERY_CODE_ATTEMPTS` (5) códigos fallidos por pedido (colección
`delivery_code_attempts`, `_id` = id del pedido); después ni el correcto vale. Soporte lo
desbloquea con `unlockDeliveryCode(orderId, reason, jwt)` (roles `admin` o `manager`): borra
el contador y deja un comentario `system` con el motivo en el pedido.

### Qué consume cada app

**Cliente** — `myOrders`, `order`, `orderByNumber`, `orderTracking`. Mutations:
`createOrder`, `acceptOrderModifications`, `rejectOrderModifications`, `resubmitOrder`,
`cancelOrder`, `addOrderComment`, `rateOrder`. Pago (solo en `pending_payment`):
`initiateQvapayPayment`, `initiateTrondealerPayment`, `initiatePayment`,
`confirmPaymentSent`, `confirmTransferByShortcut`.

UI por estado: countdown con `deadlineAt` en los estados pre-elaboración; botones de pago
solo en `pending_payment`; `ready_for_pickup` y `on_the_way` se muestran ambos como
"En camino"; el código de entrega se muestra en `on_the_way`; calificar en `delivered`.

**Negocio** — `pendingBranchOrders`, `branchOrders`, `order`, `orderStats`. Mutations:
`acceptOrder`, `modifyOrderItems`, `rejectOrder`, `updateOrderStatus`, `markOrderReady`.
Tiempo real: `newBranchOrder` y `branchOrderUpdated` (con `jwt`, ver sección 5).
Regla: no pasar a `preparing` si es no-efectivo y `paymentStatus != completed`. Desde
`preparing` el pedido ya no es cancelable.

**Chofer** — `availableOrdersForDelivery`, `myCurrentDelivery`, `myDeliveries`,
`myDeliveredOrders`, `myDeliveryStats`, `myBranchLinkRequests`, `orderTracking`. Mutations:
`setDeliveryOnlineStatus`, `acceptOrderForPayment`, `rejectOrderForPayment`,
`acceptDelivery` (legacy), `confirmPickup`, `updateDeliveryLocation`, `confirmDelivery`,
`requestBranchLink`, `cancelBranchLinkRequest`, `linkVehicle`, `confirmCashReceived`, y
`updateOrderStatus` a `AWAITING_DELIVERY_ACCEPTANCE` cuando no lo pide staff de la
sucursal (es el "Cancelar pedido" de la app: se enruta a `rejectOrderForPayment`).

**Todas exigen mensajero aprobado** (o rol `admin`/`manager`): llaman a
`require_courier` ([services/access/courier_access.py:79](services/access/courier_access.py:79)) justo después de `require_auth`.
Si no, error cuyo mensaje empieza por `COURIER_NOT_APPROVED:` (con
`extensions.code = "COURIER_NOT_APPROVED"`). Ya **no** se crea un registro en
`delivery_persons` al primer uso: nace al aprobar la solicitud de mensajero (§15).
`orderTracking`/`order` no pasan por aquí: los protege `user_can_access_order` (el
mensajero asignado puede verlos). Detalle de la regla en §15.

**Una entrega a la vez.** `acceptOrderForPayment` y `acceptDelivery` rechazan con "Ya
tienes un pedido en curso" si el mensajero tiene otro pedido en
`COURIER_ACTIVE_ORDER_STATUSES` (`orders_repo.get_current_delivery`); reintentar sobre su
propio pedido sigue siendo idempotente. Las push de "nuevo pedido disponible" tampoco
se envían a quien está repartiendo.

**Vehículo obligatorio para aceptar.** Sin `vehicleType` (se vincula con `linkVehicle`,
en Ajustes > Vehículo de AppMensajeros) los dos accept rechazan con
`VEHICLE_REQUIRED_MESSAGE` y no se recibe "nuevo pedido disponible" (bug 13, §12).

### Presencia de mensajeros

`updateDeliveryLocation` escribe en Redis (`presence:courier:{id}:online` y `:loc`, TTL
45 s) y en `DeliveryPerson.currentLocation` en Mongo. **Redis es la fuente fiable** para un
mapa en vivo; Mongo solo guarda la última posición. La lógica compartida está en
[services/couriers/courier_presence.py](services/couriers/courier_presence.py).

"En línea" = la app abierta en el mapa: `availableOrdersForDelivery` (AppMensajeros la
sondea cada ~5 s) también renueva la presencia con la posición del sondeo y el pedido en
curso, si lo hay (para no pisar el `orderId` de `updateDeliveryLocation`). Por eso los
choferes libres aparecen ahora en el mapa de Panel Admin, y son los que reciben "nuevo
pedido disponible".

`latitude`/`longitude` de `availableOrdersForDelivery` son opcionales: sin GPS la app no
las manda. Sin posición real el chofer cuenta como en línea pero no se escribe `:loc` (no
sale en el mapa de Panel Admin) y, si es libre, no ve pedidos cercanos (los vinculados ven
los de sus sucursales igual). Las versiones ya publicadas de AppMensajeros sondean sin GPS
con Ciudad de México (19.4326, -99.1332): esa posición se trata como "sin posición"
(`_courier_poll_position` en [schema/orders/queries.py](schema/orders/queries.py)).

### Pushes a choferes

Audiencia `courier` en `device_tokens` ([repositories/device_token_repository.py](repositories/device_token_repository.py)):
tokens con `bundleId` que empieza por `com.llego.appmensajeros` sin distinguir mayúsculas
(iOS `com.llego.AppMensajeros`, que es también el topic de APNs; Android
`com.llego.appmensajeros`). AppMensajeros registra el token con `registerDeviceToken` al
iniciar sesión y lo da de baja con `unregisterDeviceToken` al cerrarla. Lógica en
[services/couriers/courier_push.py](services/couriers/courier_push.py); nada de esto rompe la operación que lo dispara.

- **Al chofer asignado** (`type: courier_order_update`), salvo lo que hace él mismo
  (actor `delivery`): asignación por admin (`assignDeliveryPerson`), cancelación, pago
  confirmado (`mark_order_paid`, o `update_status` de pendiente de pago a `accepted`),
  `preparing` y `ready_for_pickup`. Sale de `OrderService.update_status` y `mark_order_paid`.
  Los webhooks de QvaPay/TronDealer escriben el pedido directo y **no** avisan al chofer.
- **Al chofer que se queda sin el pedido** (`courier_order_update`): `modify_order_items`
  (el negocio cambia el pedido) y `resubmit_order` (el cliente lo reenvía) le quitan el
  chofer en el repo (`update_items` / `resubmit_order` ponen `deliveryPersonId: null`) sin
  pasar por `update_status`; `_notify_courier_unassigned` le avisa para que no vaya a
  recogerlo. Si añades otro camino que quite el chofer fuera de `update_status`, llámalo
  también.
- **"Nuevo pedido disponible"** (`type: courier_new_order`), en segundo plano, cuando un
  pedido pasa a `awaiting_delivery_acceptance` sin chofer: a los choferes en línea (Redis)
  que lo verían en `availableOrdersForDelivery` (vinculados: solo sus sucursales; libres: a
  ≤ 30 km de la tienda; sin posición conocida, se les avisa igual), salvo al que lo acaba de
  soltar (`reject_order_for_payment` lo pasa a `update_status` como
  `released_by_delivery_person_id`: el pedido ya llega sin chofer) y a los que ya tienen
  una entrega en curso (`get_delivery_person_ids_with_active_order`, mismos estados que
  `myCurrentDelivery`: la app trabaja con una entrega a la vez). No sale para la tienda
  demo ni para pedidos de recogida. Al tocarla, AppMensajeros busca el pedido entre sus
  disponibles (`order(id)` no se lo devuelve: aún no es suyo).
- Datos de la push: `type`, `orderId`, `orderNumber`, `status`. FCM usa el mismo proyecto
  de Firebase que las otras apps: la app Android `com.llego.appmensajeros` tiene que estar
  dada de alta en él (y su `google-services.json` en AppMensajeros) para que sus tokens
  sirvan.

---

## 8. Pagos

### Métodos y por dónde van

**Desde el 9 nov 2026**: la wallet está eliminada y Stripe y QvaPay están desactivados (código
comentado y marcado `DESACTIVADO-STRIPE` / `DESACTIVADO-QVAPAY`: `grep` para reactivarlos). Solo
quedan efectivo, transferencia y, dormido, USDT (TronDealer). Los tests de lo desactivado están
comentados y la dependencia `stripe` sigue en `requirements`.

| Método | Mutation | Servicio | Confirmación | Colecciones |
|---|---|---|---|---|
| efectivo | `initiatePayment` | `payments_service.py` | `confirmCashReceived` (chofer), con posible gate de KYC | `payment_attempts` |
| transferencia manual | `initiatePayment` → `AWAITING_PROOF` | `payments_service.py` | `confirmPaymentSent` → `confirmPaymentReceived`, o auto por `confirmTransferByShortcut` | `payment_attempts`, `wallet_transactions` |
| QvaPay | ~~`initiateQvapayPayment`~~ | **desactivado**: código comentado (`DESACTIVADO-QVAPAY`) | sin webhook | — |
| USDT (TronDealer) | `initiateTrondealerPayment` | `services/payments/trondealer_service.py` | webhook `POST /api/v1/webhooks/trondealer` | `trondealer_wallets`, `pending_payouts` |
| Stripe | — | **desactivado**: código comentado (`DESACTIVADO-STRIPE`) | sin webhook | — |
| wallet | — | **eliminada** (9 nov 2026) | — | — |

**QvaPay y TronDealer se saltan por completo el sistema de `PaymentAttempt`.** No crean
documento en `payment_attempts`; mutan `orders` directamente desde el webhook. Consecuencia
práctica: `paymentAttemptsByOrder`, `activePaymentAttempt` y `adminPaymentAttempts` **no
muestran nada** para pedidos pagados por esas dos vías. Solo aparecen en
`pending_payouts` / `admin_payouts`.

**Monto del webhook.** Antes de completar nada, los dos webhooks comparan lo recibido con
lo esperado ([services/payments/webhook_amounts.py](services/payments/webhook_amounts.py)), con tolerancia de un centavo:
QvaPay contra `QvaPayInvoice.invoicedAmount` (lo facturado, que difiere de `amount` con
`QVAPAY_TEST_AMOUNT`; las facturas anteriores al campo usan `amount`) y TronDealer contra
`TronDealerWallet.expectedAmount`. Si llega menos, o el monto es ilegible: la
factura/wallet queda `underpaid` con `receivedAmount`; el pedido **no** se marca pagado ni
cambia de estado; no hay payout ni transferencia automática; y el pedido queda
`requiresAttention`, sin `deadlineAt` (el worker de timeout no lo cancela) y con una
entrada de timeline para el cliente. Resolverlo es manual (cola `ordersRequiringAttention`).
Un depósito USDT adicional sobre una wallet `underpaid` no se suma solo: vuelve a marcar
el pedido con el detalle.

Las sucursales demo (`branch.isDemoStore`) se auto-completan sin pasar por nada de esto
([services/payments/service.py:330](services/payments/service.py:330)).

### Transferencia confirmada por Atajos (SMS)

Un Atajo de iOS en el teléfono que recibe el SMS de Transfermóvil llama a
`POST /shortcuts/register-transfer` (API key estática) con `transfer_id`, `amount` y el
teléfono del pagador. `confirmTransferByShortcut` (la app iOS lo sondea cada 5 s sin
`transferId`) empareja ese registro con el pago por el teléfono del perfil o por el ID.

El teléfono del perfil es texto libre y **no se verifica**, así que
`confirm_transfer_by_shortcut` exige además: intento en CUP (el SMS no trae moneda),
monto de la transferencia ≥ total, transferencia registrada después de crear el pedido,
que ninguna otra cuenta tenga ese teléfono (solo en el camino por teléfono) y activación
compare-and-set (`activated: False`) para que una transferencia no pague dos pedidos.
El registro es idempotente por `transfer_id` (índice único): si el Atajo se dispara dos
veces con el mismo SMS no nacen dos transferencias. Con `payment_method_id` en el registro
la transferencia queda atada a esa cuenta receptora y solo confirma pagos de ese método;
los Atajos antiguos que no lo mandan siguen valiendo para cualquiera (conviene
actualizarlos para que lo manden).
Los teléfonos se comparan normalizados a 8 dígitos nacionales con
[utils/phone.py](utils/phone.py): el perfil puede tener `+53 5XXX XXXX` y el SMS `5XXXXXXX`.

### Habilitar métodos por sucursal

Dos mecanismos distintos, y hay que conocer los dos:

- La mayoría: `Branch.paymentMethodIds` ([domain/models.py:209](domain/models.py:209)), lista de IDs. La query
  `paymentMethods(branchId)` ([schema/payments/queries.py:55](schema/payments/queries.py:55)) resuelve esa lista.
- QvaPay y USDT: **booleanos dedicados en `Branch`** — `acceptsQvapay` ([:234](domain/models.py:234)) y
  `acceptsZelle` ([:235](domain/models.py:235), que además hace de interruptor de TronDealer). Se comprueban
  en las propias mutations ([schema/payments/mutations.py:607](schema/payments/mutations.py:607), [:677](schema/payments/mutations.py:677)).

**`paymentMethods` no expone `acceptsQvapay` ni `acceptsZelle`** — los clientes tienen que
leerlos del `Branch`. No existe un `acceptsUsdt`: USDT va colgado de `acceptsZelle`.

### Efectivo vs no efectivo

Dos clasificadores independientes que pueden divergir:
- `OrderService.CASH_PAYMENT_METHODS` / `NON_CASH_PAYMENT_METHODS` ([services/orders/service.py:108](services/orders/service.py:108)):
  sets estáticos, normaliza el token, cae a buscar el doc en `payment_methods`, y ante la
  duda asume **no efectivo** (conservador).
- `PaymentService` confía directamente en `PaymentMethod.method == "cash"` de la BD.

### KYC de efectivo

`services/kyc/` evalúa documento + selfie con Gemini y produce un veredicto
(`valid|invalid|needs_review|insufficient_data|error`) con `confidenceScore`.
Solo `valid` con confianza ≥ 0.85 aprueba automáticamente; 0.60–0.85 va a `needs_review`.
Todo queda en `kyc_verifications`, con auditoría en `kyc_audit_events`.

`overrideCashKycDecision` ([schema/payments/mutations.py:541](schema/payments/mutations.py:541)) permite a un humano
aprobar/rechazar/forzar reevaluación. Está protegida dos veces (en el resolver y dentro
del servicio) con `["admin", "risk_admin"]`. **Ojo:** Panel Admin deja entrar a `manager`,
que puede *ver* la cola pero recibirá error al intentar el override. Es intencional.

### Correo único (idx_users_email_unico)

`users.email` tiene un índice único insensible a mayúsculas (collation `en`, strength 2; los
vacíos y nulos no cuentan). Si la base tiene correos repetidos el índice no se crea: el arranque
lo avisa («Unique email index not created») y sigue. Para activarlo en producción: ejecutar
`python scripts/migrar_correos_minusculas.py` (informa), resolver a mano los choques que liste,
`--aplicar`, y reiniciar el servicio. El registro responde «Email already registered» si dos
peticiones chocan a la vez, y el login social enlaza la cuenta por correo sin distinguir
mayúsculas (si choca al crearla, se enlaza a la que creó la otra petición).

### Importes (utils/dinero.py)

Todo cálculo de importes de pedidos y pagos usa `utils/dinero.py`: aritmética con `Decimal` y
redondeo al céntimo con los medios hacia arriba (`round()` sobre float daba 2.67 para 2.675).
`total_pedido(subtotal, envío, cargo de servicio, descuentos)` es la única fórmula del total y
la usan crear, aceptar con envío propio, modificar y reenviar el pedido, y
`PaymentService._calculate_amounts`, así que lo cobrado coincide con `order.total`. En Mongo y en
GraphQL los importes siguen siendo float con dos decimales. Queda fuera por ahora: billeteras,
payouts y comisiones de QvaPay/TronDealer siguen con float.

### Roles vigentes (M6)

El JWT dura 30 días y lleva el rol. `utils/roles_vigentes.py` guarda en memoria quién tiene
cada rol privilegiado (`admin`, `manager`, `risk_admin`) según `users.role`, leído al arrancar
y cada 60 s (worker en `clients/lifespan.py`). `apply_optional_jwt` (y con él `require_role`
y todo lo que lee `user_role` del contexto) y los dos chequeos REST de admin usan
`rol_vigente`: un rol privilegiado que la base ya no confirma pasa a `customer`, así que
quitar un rol corta el acceso en un minuto sin esperar a que caduque el token. Los roles sin
privilegios no se comprueban (una cuenta borrada conserva su token de cliente hasta que caduca).

### Wallet (eliminada)

Se borró del backend el 9 nov 2026: `WalletService`, `WalletTransactionRepository`, el módulo
`schema/wallet/` (queries `myWallet`, `myWalletTransactions`, `branchWallet`,
`branchWalletTransactions`; mutations `transferMoney`, `depositMoney`, `withdrawMoney`,
`branchTransferMoney`, `branchWithdrawMoney`, `adminSetUserWalletStatus`), el pago con wallet, el
reembolso a wallet, el cobro de campañas con la wallet de la sucursal y las escrituras en
`wallet_transactions` (incluida la comisión pendiente del efectivo: ya no queda registro de ella).

Queda a propósito, porque las apps ya publicadas lo piden en sus fragmentos de `me` y de sucursal:
`UserType.wallet`, `BranchType.wallet` y `walletStatus`, marcados `deprecation_reason`, y
`WalletBalanceType` en `schema/wallet/types.py`. Los saldos guardados en `users.wallet`,
`branches.wallet` y `platform.wallet` siguen en Mongo sin que nada los mueva. **Pendiente de decidir:
qué se hace con los saldos que ya existan** y dónde se registra la comisión del efectivo.
Retirar los campos cuando ninguna app los pida.

### Payouts

Liquidación a negocios de lo cobrado por TronDealer: `pending_payouts` +
`api/endpoints/admin_payouts.py` (Bearer estático). La transferencia automática de QvaPay
está comentada (`DESACTIVADO-QVAPAY`): el payout se confirma a mano.

---

### Descarga del APK de Android

`GET /download/android` redirige (302) a una URL firmada del APK en S3. Con `?abi=arm64-v8a`
o `?abi=armeabi-v7a` entrega `apps/llego-<abi>.apk` si está subido (~10 MB menos que el
universal) y, si no, `apps/llego.apk`, el universal, que sirve en cualquier teléfono. La web
(`/api/download/android`) reenvía el parámetro; la app de clientes lo añade sola al bajar una
actualización cuando `appConfig.android.updateUrl` apunta a `/download/android`.

Al publicar una versión de LlegoApk, `./gradlew assembleRelease` deja en
`app/build/outputs/apk/release/` los tres APK: `app-universal-release.apk` se sube como
`apps/llego.apk`, y `app-arm64-v8a-release.apk` / `app-armeabi-v7a-release.apk` como
`apps/llego-arm64-v8a.apk` / `apps/llego-armeabi-v7a.apk`. Súbelos juntos: un APK por ABI
de una versión anterior se serviría a quien lo pida.

## 9. IA y búsqueda

- **Embeddings e indexado**: `services/embeddings/gemini_service.py`, `qdrant_indexing_service.py`.
- **Asistente**: `services/ai/ai_rag_service.py` con **Anthropic** (`anthropic_model` en config), tool use
  (`search_products`, `search_branches`) y salida estructurada. Expuesto por `aiChat` y por la
  subscription `aiChatStream`. **No crea pedidos**: el prompt dice "Avoid create_draft_order" y el
  código que lo hacía está comentado. Los modelos de salida viven en `services/ai/ai_models.py`
  (también los usa `product_recommendation_service.py`). El antiguo `ai_assistant_service.py`
  (dos fases, Gemini) estaba sin llamadores y se eliminó.
- **Gemini** solo se usa para embeddings (`services/embeddings/gemini_service.py`), detección de
  productos por foto y KYC de efectivo (`services/kyc/gemini_kyc_adapter.py`).
- **Cuotas**: `services/ai/ai_quota_service.py`, límites `ai_free_lifetime_limit` /
  `ai_pro_monthly_limit`, con tracking anónimo por cabecera `x-device-id`.
- **Feed y ranking**: `feed_service.py`, `scoring_service.py`, `reranking_service.py`,
  `recommendation_diversity.py`, `taste_vector_service.py`, `price_positioning_service.py`.

### Búsqueda por cartas (OCR)

Flujo: negocio sube foto de carta (una por sucursal) → worker OCR cada 10 s → líneas con cajas
normalizadas (0-1) + índices (tokens/trigramas) en `branch_menus` → búsqueda por texto libre
devuelve cartas que lo contienen + polígonos (4 puntos) para subraye en app.

**Servicios y repos:**
- `services/menus/menu_ocr_utils.py`: `query_terms(query)` → `{"tokens","trigrams"}`, `search_lines(lines, query, max_matches)` → `[{"lineIndex","start","end","text","polygon"}]`, métricas de calidad (`ocr_metrics`, `assess_quality`).
- `repositories/branch_menu_repository.py`: `get_by_branch`, `upsert_image(branch_id, image)`, `set_active`, `delete_by_branch`, `find_candidates(trigrams, tokens, branch_ids)`.
- `services/menus/menu_search_service.py`: `search_menus(query, branch_ids, limit)` → `[{"menu": BranchMenu, "matches": [...], "matchCount": int}]`, `rank_results(items)` puro.
- `schema/branch_menus/`: queries (`branchMenu`, `searchMenus`) y mutations (`setBranchMenu`, `deleteBranchMenu`, `toggleBranchMenu`).
- `services/menus/menu_ocr_service.py`: `analyze_image(bytes)` hace TODO el trabajo pesado (decodificar, métricas
  de OpenCV, RapidOCR, índice) y se ejecuta en un único hilo (`asyncio.to_thread`) para no bloquear el
  event loop; un OCR a la vez (semáforo), timeout de 90 s, imagen a ≤1920 px, ≤400 líneas.
  `process_menu` lo orquesta y guarda `done`/`failed`.
- `services/menus/menu_ocr_worker.py`: `process_pending_menus` (lote de 5; re-encola `processing` atascados >10 min).

**Índices en MongoDB:**
- Único por `branchId` (una carta por sucursal).
- Multikey en `tokens` y `trigrams` para búsqueda rápida de candidatos.

**Subida (dos pasos):** `POST /upload/branch-menu/image` recibe `branch_id` e `image` como multipart,
comprueba acceso a la sucursal y sube a `branch_menus/<branchId>/…`. Devuelve `image_path`; luego
`setBranchMenu(branchId, image)` vuelve a comprobar acceso a la sucursal y encola el OCR
(`ocrStatus: pending → processing → done | failed`). El endpoint **no reduce la imagen** como el de productos
(1440×1800): conserva hasta 2560 px porque la letra pequeña de cartas densas es lo que se indexa.
`setBranchMenu` exige el prefijo `branch_menus/<branchId>/` y rechaza `..`; al reemplazar o borrar solo
se eliminan imágenes con ese mismo prefijo, para impedir el borrado de cartas de otra sucursal.
El reemplazo devuelve la imagen anterior en una sola operación atómica de MongoDB: dos ediciones
simultáneas no pierden la referencia que debe limpiarse en S3.

**Búsqueda (`searchMenus`):** Mongo filtra candidatas con `tokens`/`trigrams` (umbral de solapamiento 0.4:
con 0.6 "piza" no llegaba a las cartas con "pizza") y Python localiza la palabra con `find_spans`:
subcadena exacta (tolera palabras pegadas por el OCR: `norm.PIZZA`) y, si no hay, erratas por **palabra
completa** con similitud de Levenshtein ≥80 % (consultas ≥4 letras). No usar `partial_ratio_alignment`:
daba falsos positivos ("SALE" por "salad", "fres" de "fresh" por "fries"). Solo se buscan sucursales de
negocios aprobados; si falla esa resolución la query falla, **nunca** amplía el alcance. Rate limit propio
`menu_search` (30/min), `first` positivo y máximo 20 resultados. Es búsqueda literal/difusa, **no semántica**: "pizza" no encuentra "Margarita".

**Calidad:** `assess_quality` decide `good|fair|bad` por el resultado del OCR; la foto solo aporta consejos
(`tips`: dark, blurry, glare, low_resolution, tilted). Umbrales **provisionales**, calibrados con 26 fotos de
Wikimedia, no con cartas reales de negocios. Un OCR `failed` no se reintenta solo: hay que volver a subir.

**Limitaciones conocidas:** el timeout de `wait_for` no mata el hilo del OCR (solo deja de esperar); sin
cartas manuscritas/pizarra probadas; el OCR por defecto pierde tildes/ñ (la búsqueda normaliza, pero el
texto guardado no las tiene).

**Dependencias nuevas:** `rapidocr-onnxruntime` (trae OpenCV), `rapidfuzz`, `numpy`.

---

## 10. Workers en background

Todos se registran en [clients/lifespan.py](clients/lifespan.py) como `asyncio.create_task`, cada uno con su
try/except propio para que un fallo no impida arrancar.

| Worker | Cadencia | Qué hace |
|---|---|---|
| `order_timeout_worker` | 60 s | Cancela (o escala si hay dinero) pedidos con `deadlineAt` vencido; difiere los programados (sección 7) ([lifespan.py:66](clients/lifespan.py:66)) |
| `access_expiration_worker` | 15 min | Revoca `business_access` e invitaciones caducadas ([:44](clients/lifespan.py:44)) |
| `account_deletion_worker` | 24 h | Borrado definitivo tras los 30 días de gracia de Apple ([:91](clients/lifespan.py:91)) |
| recomendaciones nocturnas | 24 h (tras 180 s de warmup) | Recalcula taste vectors, price positioning y complementos ([:116](clients/lifespan.py:116)) |
| `menu_ocr_worker` | 10 s (tras 20 s de warmup) | OCR de cartas pendientes (`branch_menus`); ver "Búsqueda por cartas" |

El nocturno **no** tiene su propio `_worker.py`: se ensambla inline en `lifespan` a partir
de tres servicios.

---

## 11. Trampas conocidas

### ⚠️ La grande: añadir un campo a un modelo de dominio rompe queries en runtime

`to_strawberry_dict` ([utils/serialization.py:26](utils/serialization.py:26)) hace `model_dump()` de **todos** los
campos, sin lista blanca. Hay **78 sitios** que hacen `SomeGraphQLType(**to_strawberry_dict(modelo))`.

Si añades un campo a `Business`, `Branch`, `Product` o `User` en `domain/models.py` y no lo
declaras también en el tipo GraphQL correspondiente, **todas** esas queries revientan con
`unexpected keyword argument` — **en tiempo de request**. `py_compile`, mypy y el linter no
lo detectan. Ya ha pasado dos veces.

Antes de añadir un campo a esos modelos:

```bash
grep -rn "BusinessType(\|BranchType(\|ProductType(\|UserType(" schema/
```

Y entonces o lo declaras en cada tipo GraphQL, o lo excluyes.

- **Branch** tiene un único sitio central: `branch_to_dict()` con su set `exclude`
  ([schema/branches/utils.py:92](schema/branches/utils.py:92)), que cubre `BranchType`/`ScoredBranchType`/`NearbyBranchType`
  de una vez.
- **Business, Product y User no tienen helper central**: hay que tocar cada call site.
- El aviso está escrito en el propio código, encima de `Business` ([domain/models.py:102](domain/models.py:102)) y
  encima de `User.lastSeenAt` ([:90](domain/models.py:90)).

### Otras

- **`_to_object_id` copiado en cada repo**, y ante un id inválido **devuelve el string
  original en vez de lanzar** ([repositories/orders_repository.py:33](repositories/orders_repository.py:33) y gemelos). Un id
  malformado se convierte en una query que no encuentra nada, no en un error.
- **Fechas naive vs aware**: 47 archivos usan `datetime.utcnow()` (naive), unos pocos usan
  `datetime.now(timezone.utc)` (aware). Restarlos entre sí lanza `TypeError`.
- **Excepciones tragadas en repositorios**: `try/except Exception` que loguea y devuelve
  `None`/`[]`/`False` por todas partes. El llamante no distingue "no existe" de "falló la BD".
- **Clases duplicadas**: `TransferAccount`, `QrPayment` y `TransferPhone` están definidas
  dos veces, en [domain/models.py:16](domain/models.py:16) (las usa `Branch`) y en [domain/platform.py:16](domain/platform.py:16)
  (las usa `Platform`), con campos distintos. Es fácil importar la equivocada.
- **IDs de tipo mixto**: `PaymentMethod.id`, `Branch.paymentMethodIds` y
  `PaymentAttempt.paymentMethodId` son `Union[PyObjectId, str]` porque algunos métodos usan
  códigos literales como `"cash"`. Un `ObjectId(...)` a ciegas revienta con esos.
- **Sin convención de borrado**: conviven flags `isActive` y `delete_one` real, sin regla de
  cuál usar ni cascada (borrar un `Branch` no limpia sus productos, combos ni showcases).

---

## 12. Bugs verificados

Todos comprobados leyendo el código, no reportados por nadie. Los marcados ✅ se
arreglaron en la rama `fix/f1-backend-seguridad` (con tests); el resto siguen abiertos.

1. ✅ **Obsoleto desde el 9 nov 2026 (la wallet se eliminó) — `branchTransferMoney` y `branchWithdrawMoney` lanzaban `NameError`
   después de mover el dinero.** Usaban `db.wallet_transactions` sin definir `db`. Ahora
   hacen `db = get_database()` como las otras tres mutations del archivo
   ([schema/wallet/mutations.py:226](schema/wallet/mutations.py:226), [:288](schema/wallet/mutations.py:288)). Arreglo mínimo a propósito: la wallet no es
   feature del MVP (la app de negocios la tiene comentada). Sigue abierto en esas dos
   mutations que `is_manager = user_id in branch.managerIds` compara un `str` con
   `ObjectId`s, así que solo el dueño del negocio pasa la comprobación.

2. **Obsoleto desde el 9 nov 2026 (Stripe está comentado) — Stripe: transacciones en implementación, pendientes de validar en replica set.**
   El webhook acredita en `users.wallet` con un asiento y marcas por evento y PaymentIntent
   dentro de una transacción; los pagos de pedidos agrupan también intento, saldos y pedido.
   Los cobros anteriores sin marca de origen atómico requieren conciliación manual antes
   de acreditarse. `WalletRepository.add_balance` es legado y no es el camino del webhook.

3. ✅ **Resuelto — endpoints de push y device tokens sin autenticación.** `GET
   /api/device-tokens/`, `DELETE /api/device-tokens/cleanup-invalid` (borraba **todos** los
   tokens) y todo `/api/push` (notificación a todos los dispositivos de una app) exigen
   ahora `ADMIN_API_KEY`, el mismo patrón que `/api/error-logs`
   ([api/endpoints/device_tokens.py:13](api/endpoints/device_tokens.py:13), [api/endpoints/push_notifications.py:20](api/endpoints/push_notifications.py:20)). `/register` y
   `/unregister` siguen públicos a propósito (ver §6). Ningún cliente los llamaba.

4. ✅ **Resuelto — los webhooks de QvaPay y TronDealer no validaban el monto recibido.**
   Un pago de menos confirmaba el pedido y generaba el payout por lo que llegara. Ahora la
   factura/wallet queda `underpaid`, sin pago ni payout, y el pedido `requiresAttention`
   ([services/payments/qvapay_service.py:223](services/payments/qvapay_service.py:223), [trondealer_service.py:193](services/payments/trondealer_service.py:193)). Detalle en §8
   ("Monto del webhook").

5. ✅ **Resuelto — `order_tracking_stream` no verificaba propiedad.** Cualquiera con un
   `orderId` podía seguir un pedido ajeno. Ahora usa `user_can_access_order`, y de paso se
   cerraron `orderUpdated`, `deliveryLocationUpdated`, `newBranchOrder` y
   `branchOrderUpdated` (no pedían ni JWT) y `couriersPresenceStream` (cualquier usuario veía
   a todos los mensajeros). Tabla de permisos en §5. LlegoBusiness aún no manda `jwt`:
   para que no entre en un bucle de reconexión, esas subscriptions no se cierran al
   denegar (se quedan abiertas sin emitir, o el error llega tras 30 s). Orden de
   despliegue y efecto en la app en §5 ("Denegar sin cerrar el stream").

6. ✅ **Resuelto — `POST /payments/validate` era público y sin rate limit.** Ahora exige
   JWT por cabecera y aplica `RATE_LIMIT_UPLOADS` (6/min por usuario) ([api/routes.py:185](api/routes.py:185)).
   El `key_func` del rate limit (`get_user_or_ip`, [utils/rate_limit.py:194](utils/rate_limit.py:194)) reconoce ahora
   `bearer` en minúsculas, que es lo que manda la app iOS; antes caía al límite por IP.

7. ✅ **Resuelto — código muerto en `api/endpoints/kyc.py`.** El `return` iba antes del log
   `kyc_evaluation_completed`, que nunca se emitía; ahora se asigna `response`, se loguea y
   se devuelve.

8. ✅ **Resuelto — Apple Sign-In web aceptaba cualquier `redirect_scheme`**, y
   `/apple/callback` redirigía allí con `?token=JWT` (hoy lleva un código de un solo uso, ver §6) (robo de sesión con
   `redirect_scheme=https://atacante/x?`). Ahora hay lista blanca (ver §6). De paso,
   `GET /apple/callback` referenciaba `ANDROID_DEEP_LINK`, inexistente, y respondía 500.

9. ✅ **Resuelto — tutoriales sin comprobación de rol.** `createTutorial`, `updateTutorial`,
   `deleteTutorial`, `toggleTutorialActive` y `POST /upload/tutorial/*` dejaban hacerlo a
   cualquier usuario autenticado (TODO explícito). Ahora exigen rol `admin`
   (`require_role` / `require_admin_user_from_header`). La web de tutoriales necesita una
   cuenta con `role: "admin"` en la BD.

10. ✅ **Resuelto — vídeos promocionales sin comprobación de rol.** Mismo agujero que
    tenían los tutoriales: `createPromotionalVideo`, `updatePromotionalVideo`,
    `deletePromotionalVideo`, `togglePromotionalVideoActive`
    ([schema/promotional_videos/mutations.py](schema/promotional_videos/mutations.py)) y
    `POST /upload/promotion/video|thumbnail` ([api/endpoints/uploads.py](api/endpoints/uploads.py)) solo pedían JWT
    (`TODO: Add admin role check`). Ahora exigen rol `admin` (`require_role` /
    `require_admin_user_from_header`), con tests en
    `tests/test_promotional_videos_admin_only.py` (rama `feat/f2a-backend-mensajeros`).
    Ningún cliente las usaba aún.

11. ✅ **Resuelto — cualquier usuario autenticado podía operar como mensajero.** Las
    operaciones de chofer solo llamaban a `require_auth` y la primera le creaba un registro
    en `delivery_persons`. Ahora exigen mensajero aprobado (§7 "Chofer", §15).

12. **`confirmCashReceived` no puede confirmar nunca.** El resolver pasa el `user_id` como
    `delivery_person_id` y `confirm_cash_received` lo compara con `order.deliveryPersonId`,
    que es el `_id` del registro de `delivery_persons`
    ([services/payments/service.py:1421](services/payments/service.py:1421)): nunca coinciden y responde "No autorizado".
    Ninguna app lo usa (el efectivo se cierra con `confirmDelivery`). Abierto.

13. ✅ **Resuelto — `deliveryPerson` fallaba si el mensajero no tenía vehículo.**
    `DeliveryPersonType.vehicleType` es `VehicleTypeEnum!` y los resolvers de
    `OrderType.deliveryPerson` y `BranchDeliveryRequestType.deliveryPerson` hacían
    `dp.vehicleType.value`; con `None` (registros de `approve_user`, de staff y los que creaba
    el primer uso) la query devolvía `deliveryPerson: null` y error. Hacerlo nullable rompería
    a las apps ya publicadas, que lo tienen generado como no nulo. Ahora:
    - `VehicleTypeEnum` tiene un valor más, `SIN_VEHICULO`, solo de salida, que devuelve
      `vehicle_type_for_graphql` cuando no hay vehículo o el valor ya no existe en el enum.
      Apollo (iOS y Kotlin) lo trata como valor desconocido sin fallar: LlegoiOS no lo
      muestra; LlegoApk y LlegoBussisnes enseñan su texto crudo hasta que se actualicen.
    - Sin vehículo no se aceptan pedidos: `acceptOrderForPayment` y `acceptDelivery`
      rechazan con `VEHICLE_REQUIRED_MESSAGE` ("Vincula tu vehículo en Ajustes > Vehículo…").
      Reintentar sobre un pedido ya asignado sigue siendo idempotente.
    - "Nuevo pedido disponible" no se envía a mensajeros sin vehículo.
    Así `SIN_VEHICULO` solo aparece en pedidos asignados antes de la regla.

14. ✅ **Resuelto — el rate limit por IP se saltaba falsificando `X-Forwarded-For`.**
    `get_identifier_from_context` usaba el primer valor de esa cabecera, que escribe el
    cliente: rotándolo, cada petición anónima tenía su propio cubo. Y el `key_func` REST
    usaba `request.client.host`, que detrás de Railway es la IP del proxy (un cubo para
    todos). Ahora los dos usan `get_client_ip` (§6 "IP del cliente y rate limit"), con
    tests en `tests/test_client_ip.py`; los de `TestRateLimitXFFBypass`
    (`tests/test_security_adversarial.py`) pasan a comprobar la defensa.

---

## 13. Tests

```bash
pytest tests/ -v
pytest tests/test_combo_pricing.py -v
```

**No hay `conftest.py` ni configuración de pytest** (`pytest.ini`, `pyproject.toml`,
`setup.cfg`) en ningún sitio. Los tests dependen del entorno.

Estilo dominante: `AsyncMock` + `SimpleNamespace` para mockear repos y servicios; las
funciones puras (`services/orders/utils.py::compute_fee_recommendation`,
`services/user_metrics.py`) se extraen a propósito para poder testearlas sin Mongo. Ese
es el patrón a seguir para lógica nueva.

**Hay entre 46 y 48 fallos preexistentes** no relacionados (Qdrant, `JWT_SECRET` real,
QvaPay). Compara contra esa línea base, no contra cero.

Ojo: `scripts/test_*.py` y `tests/create_qvapay_test_invoice.py` **no son tests de pytest**,
son scripts manuales.

Excepción al estilo de mocks: los tests "Mongo real" de `tests/test_partner_requests.py`
(índice único parcial, upsert del registro de mensajero) crean una base temporal
`llego_test_partner_*` en `MONGODB_URL`, la borran al terminar y se saltan si no hay Mongo.

---

## 14. Al escribir código aquí

- Entidad nueva → `domain/`, lógica → `services/`, datos → `repositories/`, script → `scripts/`.
- Repos: importa las instancias de `repositories/__init__.py`.
- Campo nuevo en `Business`/`Branch`/`Product`/`User` → lee la sección 11 primero.
- Resolver de admin nuevo → **no olvides `require_role(jwt, info, [...])` en la primera línea**.
- Operación de chofer nueva → `require_auth` y justo después `await require_courier(info, user_id)`
  (§15), fuera del `try` para que el error llegue con su `extensions.code`.
- Colección nueva que se vaya a consultar en caliente → añádele índices en
  `clients/mongodb_client.py`.
- Entidad nueva con búsqueda semántica → replica el patrón dual Mongo+Qdrant a mano.
- Tiempo real fiable → polling, no subscriptions (sección 5). Si cambias un pedido fuera de
  `OrderService.update_status`, publica el evento de sucursal (`publish_branch_order_changed`).
- Exportar el schema: `python scripts/export_schema.py`, o `GET /graphql/schema.graphql` en vivo.

---

## 15. Registro de socios y acceso de mensajeros

Quien quiere vender en Llegó o ser mensajero lo pide en la web (`/negocios` de LlegoWeb):
inicia sesión con Google o Apple y envía una **solicitud** (`partner_requests`). El equipo
la gestiona desde el Panel Admin (sección "Solicitudes"): llama al solicitante, la marca
como contactada y la aprueba o la rechaza. **Aprobar da acceso.**

Código: [domain/partner_requests.py](domain/partner_requests.py), [repositories/partner_request_repository.py](repositories/partner_request_repository.py),
[services/access/partner_requests_service.py](services/access/partner_requests_service.py), [schema/partner_requests/](schema/partner_requests/),
[services/access/courier_access.py](services/access/courier_access.py), [services/access/business_approval.py](services/access/business_approval.py).

### Solicitudes

- Tipos `business` (vender) y `courier` (repartir). Estados `pending` → `contacted` →
  `approved` | `rejected`.
- **Una sola solicitud activa** (`pending`/`contacted`) por usuario y tipo. El servicio lo
  comprueba y el índice único parcial `idx_partner_requests_user_type_active_unique` lo
  garantiza ante envíos simultáneos. Filtra por el booleano `active` (copia de "estado
  activo") porque un `partialFilterExpression` con `$in` no existe antes de MongoDB 6.
- Tampoco se puede pedir un acceso que ya se tiene (mensajero aprobado o legado, o una
  solicitud `business` aprobada). Tras un rechazo sí se puede volver a pedir.
- El teléfono se valida y normaliza con `normalize_phone` ([utils/phone.py:75](utils/phone.py:75)): un
  número cubano de 8 dígitos en cualquier formato habitual queda `+53XXXXXXXX`; con otro
  código de país (`+`/`00`) se respeta, sin separadores; cualquier otra cosa es un error
  claro. Se guarda el email de la cuenta (no lo escribe el solicitante).
- Fechas *aware* en UTC: el repositorio marca como UTC las que Mongo devuelve sin zona,
  para que GraphQL las emita con `+00:00` (la web hace `new Date()` con ellas).

GraphQL (contrato compartido de la fase 2a):

| Operación | Auth | Qué hace |
|---|---|---|
| `submitPartnerRequest(input, jwt)` | JWT | Crea la solicitud `pending` |
| `myPartnerAccess(jwt)` | JWT | `courierApproved`, `merchantApproved` y la última solicitud de cada tipo |
| `adminPartnerRequests(status, type, limit, offset, jwt)` | admin/manager | Página `{items, total}`, de la más nueva a la más antigua (`limit` ≤ 100) |
| `adminUpdatePartnerRequest(id, status, adminNotes, jwt)` | admin/manager | Cambia el estado y aplica el acceso; guarda `reviewedAt`/`reviewedBy` |

- Lo que ve el solicitante (`submitPartnerRequest`, `myPartnerAccess`) no incluye
  `adminNotes` ni `reviewedBy` (llegan a `null`): son internos del equipo.
- `adminNotes: null` deja las notas como estaban; `""` las borra.
- Una solicitud aprobada o rechazada **no vuelve** a `pending`/`contacted`: se aprueba o se
  rechaza (pasar de rechazada a aprobada y al revés sí vale). Repetir la aprobación vuelve
  a aplicar el acceso (idempotente).
- El acceso se aplica **antes** de guardar el estado (si falla, la solicitud no cambia y
  basta con repetir), y el cambio de estado es condicional al estado leído: si otro admin
  la cambió entretanto, error "La solicitud cambió mientras la revisabas".

### Qué da aprobar

- **COURIER aprobada** → mensajero aprobado: `delivery_persons.approved = True`
  (`DeliveryPersonRepository.approve_user`, upsert por `userId`). Si no tenía registro, nace
  con el nombre y el teléfono de la solicitud; si lo tenía, solo cambia `approved`.
  El registro nuevo no tiene vehículo hasta que el mensajero use `linkVehicle`, y sin
  vehículo no puede aceptar pedidos (bug 13, §12).
- **BUSINESS aprobada** → se aprueban los negocios `pending` que el usuario posee
  (`approvalStatus "approved"`, `approvedAt`, activos, sucursales reactivadas; los
  `rejected` no se tocan), y `registerBusiness`/`registerMultipleBusinesses` de ese usuario
  crean el negocio **ya aprobado** (`is_merchant_approved`: tiene una solicitud `business`
  aprobada). El resto de usuarios sigue como antes: negocio `pending` hasta aprobarlo.
- **REJECTED** no da acceso. Si la solicitud de mensajero estaba aprobada, se lo quita
  (`approved = False`). Rechazar una `business` aprobada no rechaza sus negocios (se hace
  uno a uno con `rejectBusiness`), pero los nuevos vuelven a nacer pendientes.
- `merchantApproved`/`courierApproved` de `myPartnerAccess` reflejan exactamente esto.
  `courierApproved` es el mismo criterio que las operaciones de chofer (rol incluido).

`approveBusiness`/`rejectBusiness` aceptan JWT de admin/manager (Panel Admin) además de
`adminKey` (`ADMIN_API_KEY`, se mantiene por compatibilidad y se compara en tiempo
constante). Si llega un JWT, manda el JWT.

### Acceso de mensajeros

Regla de `require_courier` ([services/access/courier_access.py:79](services/access/courier_access.py:79)), que llaman todas las
operaciones de chofer (§7):

- Registro con `approved = True` → acceso.
- Registro **sin el campo** `approved` (anterior al registro de socios) → acceso: los
  mensajeros que ya trabajaban no lo pierden.
- Registro con `approved = False` (rechazado) o sin registro → `COURIER_NOT_APPROVED: …`.
  Ya **no** se crean registros al primer uso.
- `admin`/`manager` entran por su rol. Si no tienen registro se les crea con
  `approved = False`: el acceso les dura lo que dure el rol.

`COURIER_NOT_APPROVED` no se registra en `error_logs` (§5). `adminPushCourierLocation` sigue
creando registros sintéticos (con un `userId` inventado) para simular el mapa en vivo.
El mundo E2E (`POST /e2e/world`) crea a `courier` y `courier2` ya aprobados.

Clientes: la web `/negocios` envía la solicitud y muestra su estado con
`myPartnerAccess`; el Panel Admin las gestiona; AppMensajeros debe tratar
`COURIER_NOT_APPROVED` como "cuenta pendiente de aprobación" y no como un fallo.
