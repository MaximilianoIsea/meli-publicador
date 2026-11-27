# Viabilidad técnica y arquitectura

Análisis basado en la documentación oficial de developers.mercadolibre.com.ar
consultada el 2026-10-08, más pruebas directas contra `api.mercadolibre.com`.

---

## 1. Viabilidad: qué se puede hacer con la API oficial

| Necesidad | ¿API oficial? | Endpoint / mecanismo | Notas |
|---|---|---|---|
| OAuth + renovación automática | ✅ | `auth.mercadolibre.com.ar/authorization`, `POST /oauth/token` | Authorization Code (server side) + PKCE opcional |
| Predecir categoría | ✅ (pública) | `GET /sites/MLA/domain_discovery/search?q=` | Verificado: devuelve `category_id`, `domain_id` y atributos sugeridos (marca, modelo, etc.) |
| Atributos obligatorios/condicionales | ✅ | `/categories/{id}/attributes`, `/categories/{id}/attributes/conditional`, `/categories/{id}/technical_specs/input`, `/domains/{id}/technical_specs` | Tags `required`, `catalog_required`, `conditional_required`. Se consultan en cada publicación, sin hardcodear |
| Garantía | ✅ | `/categories/{id}/sale_terms` | `WARRANTY_TYPE` + `WARRANTY_TIME`. Reacondicionado exige ≥ 90 días |
| Tipos de publicación | ✅ | `/users/{id}/available_listing_types?category_id=`, `/sites/MLA/listing_types` | |
| Envíos | ✅ | `/users/{id}/shipping_modes`, `/categories/{id}/shipping_preferences` | |
| Catálogo de productos (ficha oficial de ML) | ✅ | `GET /products/search?site_id=MLA&q=` o `&product_identifier=EAN`, `GET /products/{id}` | Sirve para validar modelo exacto y completar atributos. Requiere token |
| Subir fotos propias | ✅ | `POST /pictures/items/upload` (multipart) | **No hace falta hostear las imágenes.** Hasta 10 MB, mínimo 500 px, ideal 1200×1200, máximo 1920 |
| Crear publicación | ✅ | `POST /items` | La descripción va aparte: `POST /items/{id}/description` |
| Validar antes de publicar | ✅ verificado con la cuenta real (27/11/2026) | `POST /items/validate` | Sin cuerpo si es válida; 400 con `cause` (error / warning) si no. Sin fotos: `requiresPictures` |
| Comisiones estimadas | ✅ verificado con la cuenta real (03/11/2026) | `GET /sites/MLA/listing_prices?price=&category_id=` | Exige `billable_weight` para el cargo fijo exacto |
| Publicar y cargar la descripción | ✅ implementado (Fase 5) | `POST /pictures/items/upload`, `POST /items`, `POST /items/{id}/description` | User Products: `family_name` sin `title`; SKU para no duplicar (`/users/{id}/items/search?seller_sku=`) |
| Precio sugerido / competidores de mis ítems | ✅ | `GET /suggestions/items/{id}/details` | Incluye precio de referencia, mínimo, costos (`selling_fees`, `shipping_fees`) y ítems similares. **Solo para ítems propios ya publicados** |
| Precio para ganar en catálogo | ✅ | `GET /items/{id}/price_to_win?version=v2` | Solo ítems de catálogo propios |
| Visitas, preguntas, estado, stock | ✅ | `/items/{id}`, `/questions/search`, `/users/{id}/items/search`, notificaciones | |
| Consulta múltiple de ítems | ✅ | `/items/bulk?ids=` | `/items?ids=` se depreca el **25/10/2026**: usamos `bulk` desde el inicio |
| **Búsqueda pública por palabra clave** (`/sites/MLA/search?q=`) | ❌ | — | **Verificado: devuelve 403 `forbidden`.** Ya no figura en la doc como recurso disponible |
| Sandbox | ❌ | — | No existe. Se prueba en producción con **usuarios de test** (`POST /users/test_user`, máximo 10) |

### Limitaciones importantes que cambian el diseño

1. **No hay búsqueda pública de competidores.** No podemos consultar "todas las
   publicaciones de *Sony WH-1000XM5*" por API. Alternativas oficiales:
   - **Antes de publicar:** catálogo (`/products/search` + `/products/{id}`, que
     trae `buy_box_winner` con precio cuando hay competencia) y búsqueda web
     externa (tiendas argentinas, fabricante, Amazon/eBay como respaldo).
   - **Después de publicar:** `/suggestions/items/{id}/details` (referencias de
     precio de ML con competidores internos y externos) y `price_to_win`.
   - **No hacemos scraping de mercadolibre.com.ar**: viola sus términos y es
     frágil. Playwright queda solo para sitios externos sin API, si hace falta.

2. **Modelo User Products (Precio por variación).** Si la cuenta tiene el tag
   `user_product_seller` (se activó progresivamente hasta llegar al 100% en 2025):
   - **No se envía `title`**: ML lo genera a partir de dominio, atributos y `family_name`.
   - **`family_name` es obligatorio** (≤ `max_title_length` del dominio).
   - No se puede enviar el array `variations`.
   - El generador de títulos se adapta: produce `family_name` (o `title` en
     modelo legacy). La Fase 1 ya muestra si tu cuenta tiene ese tag (`meli whoami`).

3. **Condición:** `condition` se mantiene por retrocompatibilidad, pero lo
   recomendado es el atributo `ITEM_CONDITION` (Nuevo / Usado / Reacondicionado).

4. **Cambios de precio:** desde el 18/03/2026, si el ítem tiene **automatización
   de precios activa**, un `PUT /items` que solo cambia `price` responde 400.
   El Monitoring Agent debe consultar primero el estado de automatización.
   La API nueva `/items/{id}/prices/standard` figura como "aún no disponible".

5. **OAuth:**
   - `access_token` dura **6 horas**. `refresh_token` dura **6 meses** y es
     **de uso único**: cada renovación devuelve uno nuevo y solo vale el último.
     Hay que persistirlo de forma atómica y protegerlo contra renovaciones concurrentes.
   - El usuario que autoriza tiene que ser **administrador** de la cuenta (con un
     colaborador da `invalid_operator_user_id`).
   - Invalidan tokens: cambio de contraseña, cambio de client secret, revocación
     o **4 meses sin usar la app**.
   - `redirect_uri` debe coincidir **exactamente** con el registrado (sin partes
     variables). Para datos dinámicos se usa `state`.

6. **Políticas de publicación:** no usar marcas de terceros en el título (salvo
   compatibilidad), no mencionar stock, envío ni cuotas en el título. Marcas de
   publicación limitada en MLA (Adidas, Reebok, Nike): solo tiendas oficiales o
   vendedores acreditados. Si se elige una categoría distinta a la predicha,
   ML puede moderar la publicación. En moda/deportes, los usados solo con cantidad 1.

7. **Imágenes externas:** no hay forma automática de verificar la licencia de una
   imagen de internet. Decisión: **las imágenes externas solo se usan para
   identificar el producto, nunca se publican.** Las fotos de catálogo de ML
   llegan solas si la publicación se asocia a un producto de catálogo.

8. **Notificaciones (webhooks):** requieren una URL pública HTTPS. Para el MVP
   local usamos *polling* periódico. `/missed_feeds` sirve como respaldo si más
   adelante se agregan webhooks.

**Conclusión:** el proyecto es viable con API oficial. La única pieza que no
cubre la API es el **relevamiento de precios de mercado antes de publicar**, que
se resuelve con búsqueda web externa + catálogo de ML. Después de publicar,
las referencias de precio oficiales de ML cubren el monitoreo.

---

## 2. Arquitectura propuesta (más simple que 9 agentes LLM)

No todos los "agentes" necesitan un LLM. Usar LLM donde hay ambigüedad (visión,
investigación, redacción) y **código determinístico y testeable** en el resto
(precio, API, imágenes, monitoreo, orquestación). Esto baja costos, evita
alucinaciones en decisiones críticas y facilita los tests.

| Componente | Tipo | Responsabilidad |
|---|---|---|
| **Orchestrator** | Máquina de estados (código) | Avanza cada producto por estados. Hoy: `pendiente_analisis → analizado → identificado → con_precio / requiere_revision` (más `error_analisis`, `sin_imagenes`, `duplicado`, `carpeta_no_encontrada`). Después: `investigado → con_precio → borrador → aprobado → publicado`. Reintentos, idempotencia |
| **Vision Agent** | LLM multimodal (Claude) + política de estado (código) | Fotos → JSON estructurado con confianza por atributo y evaluación del estado (nuevo/usado/reacondicionado, estado estético, defectos). Nunca rellena lo que no ve. La decisión final de condición y de revisión humana es código determinístico |
| **Grouping Agent** | LLM multimodal (Claude) + código | Separa fotos sueltas por producto. El nombre de carpeta, la validación de que cada foto quede en un solo grupo y el movimiento de archivos son código |
| **Research Agent** | LLM + búsqueda web + catálogo ML | Une "Product Research" y "Market Research": confirma modelo exacto, specs y precios con fuente y URL. Así se evita duplicar búsquedas |
| **Pricing Engine** | Código puro | Filtra outliers, convierte a ARS, aplica reglas (`factor`, márgenes, comisiones, envío) y explica el cálculo |
| **MercadoLibre Gateway** | Código puro | OAuth, cliente HTTP (retry, rate limit, 401 → refresh), categorías, atributos, fotos, ítems |
| **Listing Builder** | LLM (redacción) + código (payload) | Título/`family_name`, descripción, mapeo de atributos a IDs de ML, validación del payload |
| **Image Processor** | Código (Pillow, opcional rembg) | Recorte, centrado, fondo blanco y redimensionado. Nada que oculte defectos |
| **Monitor** | Código + LLM opcional | Polling de estado, visitas, preguntas y referencias de precio. Propone cambios dentro de límites |
| **Review UI** | FastAPI + HTML | Preview con [Aprobar y publicar] [Editar] [Rechazar] |

La especificación completa de cada agente (prompt exacto, esquema de salida, reglas en
código y tests) está en [AGENTES.md](AGENTES.md).

### Stack (MVP)

- Python 3.13, FastAPI, Pydantic v2, SQLAlchemy 2, **SQLite** (Postgres después con el mismo código).
- `httpx` para HTTP, `cryptography` (Fernet) para cifrar los tokens en la base.
- **APScheduler dentro del mismo proceso** en lugar de Celery: menos piezas, suficiente para un vendedor.
- Detección de carpetas por **escaneo periódico + hash de archivos** (más robusto que eventos del sistema de archivos).
- Claude (API de Anthropic) para visión y redacción, con salidas estructuradas validadas por Pydantic.
- Docker opcional más adelante (no es necesario para correr el MVP).

### Estructura de carpetas

```
meli-publicador/
├── instalar.sh                 # instalación en un paso
├── meli                        # atajo: ./meli <comando>
├── pyproject.toml
├── .env.example                # nunca se versiona el .env real
├── docs/                       # viabilidad, AGENTES.md, PROMPT_GENERICO.md
├── productos/                  # carpeta vigilada (ignorada por git)
│   ├── <producto>/             # una subcarpeta por producto (+ info.txt opcional)
│   ├── _revisar/               # fotos que el agrupador no supo ubicar
│   └── _historial_organizar.txt
├── data/                       # SQLite (ignorado por git)
├── src/meli/
│   ├── config.py               # settings desde variables de entorno
│   ├── logging_setup.py        # logs JSON con redacción de secretos
│   ├── errors.py
│   ├── services.py             # wiring de dependencias
│   ├── cli.py                  # setup, auth, whoami, serve
│   ├── cli_products.py         # organize, process, scan, analyze, products, show
│   ├── prompts.py              # preguntas sí/no en español
│   ├── setup_env.py            # lectura/escritura del .env para el asistente
│   ├── db/                     # modelos SQLAlchemy y sesión
│   ├── meli_api/               # Gateway: oauth, tokens, cliente HTTP, rate limit
│   ├── web/                    # FastAPI: callback OAuth (luego preview y dashboard)
│   ├── ingest/                 # (F2) escaneo, calidad de fotos, info.txt, nombres, organizador
│   ├── agents/                 # (F2) llamada común a Claude, Vision, Grouping, política de estado
│   ├── catalog/                # (F3) predictor, catálogo, comparación estricta, requisitos de categoría
│   ├── orchestrator/           # (F2-F4) análisis, identificación, precio, productos relacionados
│   ├── pricing/                # (F4) motor de precios, dólar MEP, comisiones de ML
│   ├── listing/                # (F5) mapeo de atributos, payload, validación
│   ├── images/                 # (F5) procesamiento de fotos propias
│   └── monitor/                # (F8-F9) seguimiento y ajustes
└── tests/                      # incluye test_docs.py: los prompts documentados = los del código
```

### Controles de seguridad ante errores costosos

- `AUTO_PUBLISH=false` y `PRICE_AUTO_UPDATE=false` por defecto.
- **Idempotencia al publicar:** cada producto tiene un `SELLER_SKU` determinístico.
  Antes de un `POST /items` se busca ese SKU en las publicaciones propias (endpoint de búsqueda por SKU a verificar en F6). Un
  `POST` nunca se reintenta automáticamente ante un 5xx o un timeout ambiguo:
  primero se verifica si el ítem se creó.
- Límites de cambio de precio (% máximo por ajuste, piso y techo absolutos).
- Cada acción contra ML queda registrada sin secretos (los logs redactan tokens).
