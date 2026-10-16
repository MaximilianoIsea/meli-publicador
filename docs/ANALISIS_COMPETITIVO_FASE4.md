# Fase 4: comparación con las herramientas de Mercado Libre

> **Estado (2026-10-16):** implementado. El detalle técnico está en `docs/AGENTES.md`
> (secciones 4 y 5). Queda pendiente el punto 7 de la estrategia: medir con productos reales
> antes de afirmar que el precio es mejor que el de Mercado Libre.

Objetivo: entender qué ofrece hoy Mercado Libre para armar publicaciones y fijar precios,
dónde es débil y dónde lo es este proyecto, para diseñar un Research Agent y un motor de
precios que le ganen donde se puede ganar. Relevamiento del 2026-10-14.

## 1. Qué ofrece Mercado Libre

### Para armar la publicación

| Herramienta | Qué hace | Limitaciones documentadas |
|---|---|---|
| "Sugerir título", "Sugerir características", "Sugerir descripción" | Botones con IA dentro del formulario de publicación. Completan campos y el vendedor confirma, edita o deshace | Funcionan campo por campo, sobre una publicación que ya se está armando. Las características se deducen "a partir de la información que se proporciona" ([ficha técnica](https://vendedores.mercadolibre.com.mx/nota/ficha-tecnica-la-forma-de-mostrar-lo-que-vendes)) |
| Código universal (EAN) | Con el código, ML completa datos del catálogo | Hay que tipearlo o escanearlo a mano |
| Fotos con IA | A partir de la foto de portada genera imágenes del producto en contexto y desde otros ángulos | La versión masiva exige 5 publicaciones con fotos pendientes, al menos una venta y reputación verde. ML pide revisar que "no haya cambios en tu producto" ([nota oficial](https://vendedores.mercadolibre.com.ar/nota/agrega-fotos-con-ia-mas-facil-y-rapido)) |

### Para fijar y mantener el precio

| Herramienta | Qué hace | Limitaciones documentadas |
|---|---|---|
| **Referencias de precios** (`/suggestions/items/{id}/details`) | Precio sugerido según competidores internos y externos, mínimo, costos de venta y envío, y un gráfico de ítems similares | **Solo para ítems ya publicados**: el primer precio se pone a ciegas. No todos los ítems tienen referencia (error "ítem sin referencias") ([doc](https://developers.mercadolibre.com.ar/es_ar/referencias-de-precios)) |
| **Automatización de precios** | Sube o baja el precio solo, entre un mínimo obligatorio y un máximo opcional. Dos estrategias: ganar dentro de ML (`INT`) o dentro y fuera, incluido Google (`INT_EXT`) | Solo si el ítem "puede automatizarse" (error `has_no_rules_available`). Se pausa con promociones o si no hay competidores. **Desde el 18/03/2026 bloquea la edición de precio por API** ([doc](https://developers.mercadolibre.com.ar/es_ar/automatizaciones-de-precios), [nota](https://vendedores.mercadolibre.com.ar/aprender/nota/vende-mas-con-ajustes-automaticos-de-precio)) |
| `price_to_win` | Precio para ganar la compra en la página de producto del catálogo | Solo publicaciones de catálogo |

## 2. Fortalezas de Mercado Libre (difíciles de igualar)

1. **Datos propios:** ventas reales, conversión, demanda y los precios de todos los
   competidores. Este proyecto no puede ni buscar competidores por API, porque la búsqueda
   pública devuelve 403.
2. **Costos exactos:** comisiones y envío calculados por la propia plataforma.
3. **Integración y costo cero:** está dentro del flujo de publicación, no requiere instalar nada y
   ajusta precios en tiempo real.
4. **Señales externas:** la estrategia `INT_EXT` considera precios fuera de ML, incluido Google.

## 3. Debilidades de Mercado Libre (oportunidades)

1. **No hay flujo "de fotos a publicación".** La IA asiste campo por campo dentro de un
   formulario que el vendedor ya empezó. No identifica el producto a partir de fotos sueltas ni
   procesa varios productos de una vez.
2. **El primer precio es a ciegas.** Las referencias existen solo después de publicar, y
   justamente el precio inicial define las primeras visitas.
3. **No evalúa el estado del artículo.** El estado lo declara el vendedor, sin controlarlo contra
   las fotos. No hay valuación documentada que considere el estado estético o los defectos de un usado.
4. **Optimiza visibilidad y volumen, no el margen del vendedor.** La automatización solo conoce
   un piso. No sabe el costo, no calcula cuánto recibe el vendedor y tiende a bajar el precio (lo
   presenta como "descuento"). Hay vendedores que critican el precio sugerido como "un precio que
   nadie va a pagar" ([La Nación](https://www.lanacion.com.ar/economia/la-explicacion-de-mercado-libre-a-supuestos-reportes-de-precios-dinamicos-en-su-plataforma-nid10032026/)).
   En marzo de 2026 hubo polémica pública por precios distintos para un mismo producto
   ([Infobae](https://www.infobae.com/economia/2026/03/10/polemica-entre-usuarios-de-mercado-libre-por-precios-distintos-para-un-mismo-producto-las-explicaciones-de-la-empresa/)).
5. **Es opaco.** No muestra qué competidores externos usa ni con qué URL y fecha. El vendedor no
   puede auditar por qué se le sugiere un precio.
6. **Las herramientas exigen historial.** Las fotos con IA masivas piden reputación verde y ventas
   previas: un vendedor nuevo no accede.
7. **Las fotos generadas pueden no ser fieles al artículo.** Para un usado, una foto generada puede
   ocultar su estado real. ML mismo pide revisarlas.
8. **Lock-in:** con la automatización activa, ninguna integración puede cambiar el precio por API.

## 4. Fortalezas y debilidades de este proyecto

**Fortalezas (ya construidas):**
- **Flujo completo desde fotos:** agrupa fotos sueltas, identifica el producto, evalúa el estado
  (incluida "Caja abierta"), lo confirma contra el catálogo con criterio estricto y lee los
  requisitos de la categoría.
- **Estado verificado:** contrasta la declaración del vendedor con las fotos, detecta defectos y
  exige caja sellada para publicar como nuevo.
- **Transparencia:** cada dato tiene confianza, evidencia y origen, y cada decisión tiene un
  motivo legible.
- **Control humano** en todo lo riesgoso.
- **Alineado con el vendedor:** no tiene incentivo a bajar precios.
- **Sin requisitos de reputación.**

**Debilidades (hay que asumirlas):**
1. **No tiene los datos de ventas y demanda de ML**, ni acceso por API a los precios de los
   competidores dentro de ML antes de publicar.
2. **Investigación web ruidosa:** precios de tiendas que no son ML, desactualizados o de otra
   variante. El tipo de cambio argentino es volátil y hay varios (oficial, MEP).
3. **Cuesta dinero por producto** (llamadas a la IA) y es más lento que un botón.
4. **Todavía no se probó con datos reales:** ni fotos reales, ni cuenta vinculada.
5. **Sin monitoreo en tiempo real** (Fases 8-9).
6. **No puede convivir con la automatización de ML** sobre el mismo ítem (bloqueo de la API).

## 5. Estrategia: no competir con los datos de ML, sumarlos

Donde ML tiene datos que nunca vamos a tener (demanda, competencia interna), **usarlos como una
señal más**. Ganar donde ML es débil: antes de publicar, en usados, en margen y en transparencia.

### Diseño del Research Agent y del motor de precios

1. **Precio antes de publicar (ML no lo da):**
   - Research Agent con la herramienta de búsqueda web de Claude (`web_search`), priorizando
     fabricante y tiendas argentinas, con Amazon/eBay solo como respaldo.
   - Cada precio llega con fuente, URL, fecha, moneda, condición y variante.
   - Cuando hay coincidencia exacta de catálogo, se suma el `buy_box_winner` de `/products/{id}`
     (API oficial, con token): es el precio real de la competencia dentro de ML.
2. **Valuación por estado (ML no la tiene):**
   - Precio de un usado = referencia de nuevo × factor por estado estético
     (como nuevo, muy bueno, bueno...) × ajuste por defectos.
   - Se contrasta con precios de usados encontrados.
   - La tabla de factores es configurable y se muestra en la explicación.
3. **Precio orientado a margen (ML solo conoce un piso):**
   - Costo opcional en `info.txt` (`costo: 300000`).
   - Comisiones reales por categoría y tipo de publicación con `/sites/MLA/listing_prices`
     (a verificar con token) y envío estimado.
   - Para cada precio candidato se muestra **cuánto recibís** y tu margen.
4. **Explicable y auditable:**
   - Filtro de valores atípicos con mediana y desvío absoluto.
   - Conversión a ARS con un tipo de cambio de fuente explícita y guardada.
   - Explicación paso a paso del cálculo.
5. **Estrategia elegible:** "vender rápido" (percentil bajo), "equilibrado" o "maximizar
   precio", dentro de piso y techo.
6. **Después de publicar, combinar con ML:**
   - Leer las referencias de precios de ML como una señal más.
   - Si el vendedor prefiere la automatización de ML, configurarla con nuestro piso calculado
     como mínimo, en lugar de pelear con el bloqueo de la API.
7. **Medir antes de afirmar que es mejor.** Armar un set de evaluación con productos reales y
   comparar:
   - nuestro precio recomendado contra la referencia de ML una vez publicado;
   - el precio final de venta y el tiempo hasta vender.

   Sin esa medición no hay forma honesta de decir que el agente es mejor.

### Decisiones tomadas (2026-10-14)

- **Tipo de cambio: dólar MEP**, con la fuente y la cotización guardadas junto a cada conversión.
- **Búsqueda web: herramienta `web_search` de Claude**, con la misma API key de Anthropic y sin
  otro proveedor.
- **Factores de depreciación por estado:** se proponen valores iniciales, que el vendedor ajusta.

### Nota para la Fase 4: reconocer fotos de un producto que ya existe

Hoy cada carpeta nueva se trata como un producto nuevo. Solo se detectan las carpetas con
**exactamente** las mismas fotos (duplicado) o renombradas. Hace falta que los agentes
reconozcan cuando **fotos nuevas corresponden a un producto ya registrado**. Por ejemplo:
- el vendedor saca más fotos de algo ya cargado (o ya publicado) y las deja sueltas o en otra carpeta;
- llega otra unidad del mismo modelo.

Diseño previsto, con el mismo principio de que la IA sugiere y el código decide:

1. **Señales determinísticas primero:**
   - mismo código de barras o mismo `catalog_product_id`;
   - misma marca y modelo normalizados;
   - fotos casi idénticas, con hash perceptual (no solo SHA-256 exacto).
2. **Contexto para el Grouping Agent:** además de las fotos sueltas, recibe una miniatura de
   portada y marca/modelo de los productos existentes, y puede asignar fotos a uno de ellos
   (`existing_product_id`) en lugar de crear un grupo nuevo.
3. **Distinguir "más fotos del mismo artículo" de "otra unidad del mismo modelo",** con las
   mismas reglas que ya usa el agrupador:
   - **Mismo artículo:** se propone sumar las fotos a su carpeta, lo que dispara un nuevo
     análisis. Si ya está publicado, se propone actualizar las fotos de la publicación.
   - **Otra unidad nueva e idéntica:** se propone sumar stock (`cantidad`) en lugar de duplicar
     la publicación.
   - **Otra unidad usada:** es un producto nuevo (cada usado tiene su propio estado), pero queda
     vinculado al existente, para reutilizar la investigación de precios y no pagarla dos veces.
4. **Siempre con confirmación humana.** Nunca se mezclan fotos ni se cambia el stock de una
   publicación activa sin aprobación. Ante la duda, se crea un producto nuevo marcado
   "posible duplicado de #N".
