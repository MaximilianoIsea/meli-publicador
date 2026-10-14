# Prompt genérico para recrear este proyecto

Copiá todo lo que está debajo de la línea y pegalo en Claude Code (o en otro
agente de programación) dentro de una carpeta vacía. Antes, ajustá los valores
de **Parámetros**.

---

## Parámetros

- País / sitio de Mercado Libre: **Argentina (MLA)**, dominio `mercadolibre.com.ar`, moneda `ARS`
- Carpeta vigilada: `productos/` (una subcarpeta por producto)
- Idioma de títulos y descripciones: **español rioplatense**
- Lenguaje: **Python 3.12+**
- Modelo de IA para visión y redacción: **Claude** (API de Anthropic)

## Objetivo

Construir una integración automatizada con la **API oficial de Mercado Libre**
que cree, mantenga y actualice publicaciones a partir de fotos de productos
guardadas en carpetas. El sistema tiene que ser **fácil de usar**, modular y
orientado a agentes de IA.

Flujo ideal: agrego fotos a una carpeta → se detecta el producto nuevo → se
identifica (marca, modelo, variante) → se investigan specs y precios → se
convierten a moneda local → se calcula el precio → se determinan categoría y
atributos de ML → se generan título y descripción → se preparan las imágenes →
preview para aprobación → se publica → se guarda el item_id → se monitorea
precio, stock y estado → se sugieren o aplican ajustes.

## Requisito central: facilidad de uso

Quien lo use no es necesariamente programador. Por eso:

- **Instalación en un solo comando** (`./instalar.sh`) que detecta Python, crea el entorno e instala dependencias.
- Preguntas sí/no que acepten respuestas en español ("s", "sí", "n", "no").
- **Asistente interactivo** (`./meli setup`) que pide las credenciales, valida el redirect URI, genera la clave de cifrado, escribe el `.env` sin pisar valores existentes y vincula la cuenta en el mismo paso.
- **Atajo `./meli <comando>`**, sin necesidad de activar entornos virtuales.
- Abrir el navegador automáticamente cuando haga falta autorizar.
- Mensajes de error en español que digan **qué hacer** (por ejemplo: "Corré `./meli auth login`"), nunca solo un stack trace.
- Valores por defecto seguros: nada se publica ni cambia de precio sin aprobación.
- README con un "inicio rápido" de 3 pasos como máximo.

## Funcionalidades

1. **Monitoreo de carpetas:** detectar subcarpetas o imágenes nuevas. Llevar un registro (hash de archivos) para no procesar dos veces el mismo producto. Esperar a que terminen de copiarse los archivos, detectar carpetas duplicadas o renombradas, e ignorar las carpetas que empiezan con `_`.
   - **Fotos sueltas:** si las fotos se dejan todas juntas en la carpeta raíz (o una carpeta mezcla productos), un agente de agrupamiento decide cuántos productos distintos hay y qué fotos son de cada uno (1, 2 o n fotos por producto). Las unidades nuevas idénticas van juntas con su cantidad, y las usadas distinguibles van separadas. Cada grupo se mueve a una subcarpeta con nombre **corto** (máximo configurable, 40 caracteres), armado por código con marca y modelo o, si no se leen, con el tipo de producto. Hay que mostrar el plan y pedir confirmación antes de mover, nunca pisar archivos, mandar las fotos dudosas a `_revisar/` y dejar un historial de movimientos. El código valida que cada foto quede en un solo grupo.
2. **Visión:** de todas las fotos (hasta un máximo configurable, primero las que no tienen avisos de calidad), extraer tipo de producto, categoría, marca, modelo, variante, versión, color, tamaño, capacidad, número de modelo, códigos (EAN/UPC), estado, accesorios, características y defectos visibles. **Confianza por atributo**: no inventar nada y marcar para revisión lo que tenga baja confianza.
   - **Estado del artículo:** clasificar como Nuevo / Usado / Reacondicionado (los estados de ML, atributo `ITEM_CONDITION`), con estado estético, tipo de embalaje y defectos con gravedad e imagen. La decisión final la toma una **política determinística y testeada**, no el LLM: "nuevo" solo con caja sellada y confianza alta, "reacondicionado" nunca por fotos (exige 90 días de garantía), los defectos graves siempre a revisión y la declaración del vendedor manda, pero si las fotos la contradicen queda para revisión.
   - Archivo opcional `info.txt` por carpeta (`estado:`, `cantidad:`, `notas:`) para declarar lo que las fotos no muestran.
   - Control de calidad de cada foto antes del análisis: mínimo 500 px, recomendado 1200 px, 10 MB, desenfoque y fotos repetidas.
3. **Investigación web:** fabricante, ML del país, tiendas locales y, como respaldo, Amazon/eBay. Specs oficiales y precios nuevo/usado (promedio, mínimo, máximo). Priorizar precios locales y convertir otras monedas con un tipo de cambio actualizado. Registrar fuente, URL, precio y moneda originales, tipo de cambio, precio convertido y fecha. Descartar publicaciones que no sean exactamente la misma variante.
4. **Pricing:** combinar condición, estado, estadísticas de mercado, comisiones de ML, envío, margen configurable y velocidad de venta deseada. Generar precio mínimo, recomendado y máximo, con una explicación breve. Regla configurable `precio_final = promedio_mercado * factor`.
5. **Imágenes:** usar las fotos propias como principales. Las imágenes externas solo sirven para identificar el producto y **nunca se publican** sin una licencia verificable. Procesamiento opcional (recorte, centrado, iluminación, fondo blanco) sin ocultar el estado real.
6. **Categoría y atributos:** consultar dinámicamente en la API category_id, atributos obligatorios, opcionales y condicionales, condiciones, tipos de publicación, envíos y garantía. No hardcodear atributos. Completar con datos de las fotos, fuentes oficiales y catálogo de ML, sin inventar.
7. **Título:** claro, sin spam, dentro de `max_title_length`, con 2 o 3 alternativas y selección automática de la mejor. Respetar las políticas de ML: sin stock, envío ni cuotas en el título, y sin marcas de terceros salvo para indicar compatibilidad.
8. **Descripción:** profesional, en el idioma configurado y solo con afirmaciones verificadas.
9. **Payload:** title/family_name, category_id, price, currency_id, available_quantity, buying_mode, condition, listing_type_id, pictures, attributes, shipping y sale_terms. Validarlo antes de enviarlo.
10. **Preview:** fotos, datos detectados, categoría, título, descripción, atributos, precios con referencias y comisiones, con las opciones [APROBAR Y PUBLICAR] [EDITAR] [RECHAZAR]. `AUTO_PUBLISH=false` por defecto. Con `true`, publicar solo si se cumplen todos los controles.
11. **Publicación:** OAuth, crear el ítem, subir fotos y guardar item_id, permalink, precio, fecha y toda la metadata usada.
12. **Base de datos:** tablas `products`, `listings`, `price_history` y `research_sources`.
13. **Monitoreo:** precios de mercado, estado, visitas, ventas, stock, preguntas y advertencias. Alertar si el mercado se mueve más de 10%. `PRICE_AUTO_UPDATE=false` por defecto. Nunca cruzar los límites de precio configurados sin aprobación.
14. **Nuevos productos:** escaneo periódico y procesamiento completo con aprobación según la configuración.

## Seguridad y robustez

- Secretos solo en variables de entorno. Tokens **cifrados** en la base. Logs JSON con **redacción** de tokens, secretos y contraseñas.
- OAuth con renovación automática, protección contra solicitudes falsas (`state`) y PKCE si la app lo tiene habilitado.
- Retry con backoff exponencial y jitter, rate limiting, timeouts y renovación del token ante un 401.
- **Idempotencia:** nunca reintentar un `POST /items` ante un 5xx o un timeout ambiguo. Primero verificar si el ítem se creó (por ejemplo, por SELLER_SKU).
- Guardar el motivo exacto de cada error de la API y permitir reintentar.

## Restricciones de la API ya verificadas (octubre 2026; confirmalas de nuevo)

- **Consultá la documentación oficial actual antes de cada integración.** No asumas endpoints. La web de developers bloquea algunos fetchers: probá con un User-Agent de navegador.
- OAuth: `access_token` de 6 h. `refresh_token` de 6 meses y **de un solo uso**: solo vale el último, así que hay que renovar bajo un lock y persistir de forma atómica. Debe autorizar el **administrador** de la cuenta, no un colaborador. `redirect_uri` debe coincidir exactamente con el registrado. Hace falta el scope `offline_access`.
- **La búsqueda pública por palabra clave (`/sites/MLA/search?q=`) devuelve 403.** El precio de mercado previo a publicar sale de una búsqueda web externa más el catálogo (`/products/search`, `/products/{id}`). Después de publicar: `/suggestions/items/{id}/details` y `price_to_win`. No hacer scraping de Mercado Libre.
- Modelo **User Products**: si el usuario tiene el tag `user_product_seller`, no se envía `title` (lo genera ML), se envía `family_name` y no se permite el array `variations`.
- Condición: preferir el atributo `ITEM_CONDITION` sobre `condition`.
- Fotos: `POST /pictures/items/upload` (multipart), mínimo 500 px, ideal 1200×1200, máximo 10 MB.
- La descripción se crea aparte, después del ítem: `POST /items/{id}/description`.
- `/items?ids=` está deprecado: usar `/items/bulk?ids=`.
- Si el ítem tiene **automatización de precios** activa, un `PUT` que solo cambia el precio se rechaza.
- No hay sandbox: usar usuarios de test (`POST /users/test_user`, máximo 10).

## Arquitectura recomendada

Usar IA solo donde hay ambigüedad (visión, investigación, redacción) y código
determinístico y testeable para el resto (pricing, gateway de la API,
imágenes, monitoreo y orquestación como máquina de estados). Unir la
investigación de producto y la de mercado en un solo agente para no duplicar
búsquedas. Stack: FastAPI, Pydantic, SQLAlchemy, SQLite (Postgres después),
httpx y APScheduler dentro del proceso. Docker opcional.

## Forma de trabajo

1. Primero analizar la viabilidad y las limitaciones actuales de la API.
2. Después proponer la arquitectura y la estructura de carpetas.
3. Implementar por fases, con código funcional y tests con pytest (API de ML mockeada) en cada una:
   1. OAuth y asistente de configuración.
   2. Lectura de carpetas.
   3. Identificación por visión.
   4. Investigación y pricing.
   5. Preview.
   6. Publicación.
   7. Detección automática.
   8. Monitoreo de precios.
   9. Actualizaciones.
   10. Dashboard.
4. Ante cualquier riesgo de publicar datos incorrectos, cambiar precios mal o duplicar publicaciones, implementar primero la validación y la aprobación humana.
