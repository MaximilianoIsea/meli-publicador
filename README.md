# Meli Publicador

[![CI](https://github.com/MaximilianoIsea/meli-publicador/actions/workflows/ci.yml/badge.svg)](https://github.com/MaximilianoIsea/meli-publicador/actions/workflows/ci.yml)

Publicación automatizada en Mercado Libre Argentina a partir de fotos en carpetas.

| Documento | Para qué |
|---|---|
| [docs/VIABILIDAD_Y_ARQUITECTURA.md](docs/VIABILIDAD_Y_ARQUITECTURA.md) | Qué permite la API de Mercado Libre, arquitectura y estructura de carpetas |
| [docs/AGENTES.md](docs/AGENTES.md) | Cada agente de IA: prompt exacto, qué devuelve y qué reglas deciden sobre su resultado |
| [docs/PROMPT_GENERICO.md](docs/PROMPT_GENERICO.md) | Prompt autosuficiente para recrear el proyecto y sus agentes desde cero |
| [docs/PLAN_FASE5.md](docs/PLAN_FASE5.md) | Fase 5 (completa): vista previa, aprobación, publicación, panel web y fotos desde Google Drive |
| [docs/PLAN_UI.md](docs/PLAN_UI.md) | La web como forma principal de uso: decisiones e implementación |
| [docs/ANALISIS_COMPETITIVO_FASE4.md](docs/ANALISIS_COMPETITIVO_FASE4.md) | Comparación con las herramientas de Mercado Libre y diseño de la Fase 4 |

## Estado

| Fase | Estado |
|---|---|
| 1. OAuth con Mercado Libre + asistente de configuración | ✅ |
| 2. Carpetas, orden de fotos sueltas, identificación por visión y estado del artículo | ✅ |
| 3. Confirmación del producto contra el catálogo y la categoría de Mercado Libre | ✅ |
| 4. Investigación de precios, precio recomendado y reconocimiento de productos existentes | ✅ |
| 5. Vista previa y aprobación (terminal y web), fotos desde Google Drive ([plan](docs/PLAN_FASE5.md)) | ✅ |
| 6. Publicación por API | ✅ |
| Panel web completo (plan de la UI) | ✅ |
| 7. Detección automática de fotos y carpetas nuevas | ✅ |
| 8-9. Monitoreo y actualización de precios (la "Fase 6" del plan de trabajo) | ✅ |
| 10. Dashboard | ✅ |

## Cómo se ve

| Productos | Vista previa de una publicación |
|---|---|
| ![Productos](docs/ui/capturas/01-productos.png) | ![Vista previa](docs/ui/capturas/06-vista-previa.png) |

Más capturas y el diseño en [docs/ui/](docs/ui/README.md).

## Probar sin datos reales: `./meli demo`

```bash
./meli demo            # abre en http://127.0.0.1:8010/?k=demo (o con el PIN 123456)
./meli demo --reiniciar  # empieza de cero
```

Levanta el sistema completo con **Mercado Libre y Claude simulados**, en una carpeta aparte
(`data/demo/`).
- **Qué trae:** fotos de ejemplo (tres productos y dos fotos sueltas, una con código de barras) y
  una publicación "hecha a mano" para ver el monitoreo.
- **Qué podés recorrer:** todo, desde la web, como con tu cuenta real: novedades, orden de fotos
  sueltas, análisis, preguntas, precios, publicación, monitoreo con propuestas de precio,
  respuestas sugeridas y dashboard.
- **Qué no toca:** tu `.env`, tu base, tus fotos ni tu cuenta, y no gasta nada (los costos que
  muestra son de ejemplo).

### Demo online (para probar sin instalar nada)

La misma demo puede correr en la nube para pruebas exploratorias: datos de ejemplo, Mercado Libre y
Claude simulados, sin claves ni costo. Entrás con el link `…/?k=demo` o con el PIN `123456`.
- **Es compartida:** otras personas pueden estar probándola a la vez. "Reiniciar la demo" (en el aviso
  de arriba) la vuelve al principio para todos.
- **En Render (gratis):** cada vez que se "despierta" después de un rato sin uso arranca de cero; la
  primera carga tarda unos 30 a 60 segundos.
- **Deploy:** en [render.com](https://render.com) → New → Blueprint → elegí este repo. Usa `render.yaml`
  y el `Dockerfile`, que solo levantan `meli demo --publica`: la imagen no incluye `.env`, `data/` ni
  `productos/` (ver `.dockerignore`), así que no hay forma de llegar a una cuenta real.
- **Localmente con Docker:** `docker build -t meli-demo . && docker run -p 8010:8010 meli-demo`.

## Inicio rápido

1. Creá una aplicación en <https://developers.mercadolibre.com.ar/devcenter>
   con permisos de **lectura, escritura y `offline_access`**, y un **redirect URI**
   HTTPS fijo (puede ser una página tuya aunque no exista: solo vas a copiar la
   URL a la que te redirige).
2. Instalá y configurá todo con un solo comando:
   ```bash
   ./instalar.sh
   ```
   El asistente te pide el App ID, la Secret Key, el redirect URI y la API key
   de Anthropic (para analizar las fotos), genera la clave de cifrado y vincula tu cuenta (tiene que ser la **administradora**,
   no un colaborador). Al final muestra si tu cuenta publica con el modelo
   **User Products** o con el modelo legacy.

Para volver a configurar en cualquier momento: `./meli setup`.

## Cómo cargar productos

**La forma más fácil:** tirá todas las fotos juntas en `productos/`, aunque sean de
varios productos, y corré `./meli process`. La IA detecta cuántos productos distintos
hay, qué fotos son de cada uno (1, 2 o las que sean) y te propone una carpeta por
producto con un nombre corto armado con marca y modelo (por ejemplo,
`sony_wh-1000xm5`). Te muestra el plan y, si confirmás, mueve las fotos:

```
Se encontraron 3 producto(s) en 7 foto(s):
  → sony_wh-1000xm5/  (3 foto(s)) Auriculares Sony negros
  → zapatillas_nike/  (2 foto(s)) Zapatillas Nike blancas
  → termo_stanley/  (1 foto(s), 3 unidades) Termos Stanley verdes sellados
  → _revisar/  (1 foto(s) para que las ubiques vos)
¿Muevo las fotos así? [S/n]
```

- Si hay varias unidades **nuevas e iguales**, quedan en una sola carpeta y se anota
  la cantidad en `info.txt`. Si son **usadas** y se distinguen entre sí, van en
  carpetas separadas, porque cada una tiene su propio estado.
- Las fotos dudosas van a `_revisar/` en lugar de adivinar.
- Nada se pisa: si un nombre ya existe, se agrega `_2`. Cada movimiento queda
  registrado en `productos/_historial_organizar.txt`.
- Si una carpeta ya existente mezcla productos: `./meli organize <carpeta>`.

> **Recomendación: sacá una foto del código de barras** (caja, etiqueta o base). Con el código
> el producto se identifica exacto en el catálogo de Mercado Libre y el precio de referencia
> llega gratis por la API oficial. Sin él, hay que reconocer el producto por la imagen y
> buscar precios en la web, que es lo que más gasta.

**Si preferís ordenarlas vos:** creá **una carpeta por producto** dentro de
`productos/` y poné ahí las fotos (`.jpg`, `.png`, `.webp` o `.heic` del iPhone):
   ```
   productos/
   ├── auriculares_sony/
   │   ├── frente.jpg
   │   ├── dorso.jpg
   │   ├── caja.jpg
   │   └── info.txt        ← opcional
   └── zapatillas/
       └── ...
   ```
2. Corré:
   ```bash
   ./meli process
   ```
   Detecta las carpetas nuevas, revisa la calidad de las fotos y las analiza con IA.
3. Mirá el resultado con `./meli products` y el detalle con `./meli show <número>`.

### `info.txt` (opcional)

Sirve para decir lo que las fotos no muestran. Una línea por dato:

```
estado: usado
cantidad: 1
costo: 250000
peso: 800 g
notas: funciona perfecto, la batería dura unas 20 horas
```

- `costo` (opcional): lo que te costó. Se usa para mostrarte tu margen y **nunca se envía a la IA**.
- `peso` (opcional): peso con embalaje. Mercado Libre lo usa para calcular el cargo fijo exacto.
- Para **artículos sin marca** (muebles, artesanías), poné las medidas y el material en `notas:`
  (por ejemplo, `notas: alto 55 cm, ancho 45 cm, madera maciza`). Se usan para buscar artículos
  parecidos y poner precio, y Mercado Libre las pide como atributos.
- Para **coleccionables en caja sin precinto** (Funko y similares), poné `estado: nuevo` si nunca
  se abrió: por fotos no se puede saber. Una foto del código de barras de la caja permite identificarlo
  exacto en el catálogo.

`estado` acepta `nuevo`, `caja abierta`, `usado` o `reacondicionado`. Si lo indicás, manda tu
declaración. Si las fotos la contradicen (por ejemplo, declarás "nuevo" y se ve
desgaste), el producto queda marcado para revisión.

### Estado del artículo

La IA clasifica cada producto como **Nuevo**, **Caja abierta**, **Usado** o
**Reacondicionado**, los estados que admite Mercado Libre. Además le asigna un estado estético
(sin uso, como nuevo, muy bueno, bueno, aceptable o con fallas) y detalla los
defectos visibles con la foto donde se ven. Para no publicar nada engañoso:

- **Nuevo** desde las fotos solo se acepta si se ve la **caja sellada**. Si no,
  pide que lo confirmes en `info.txt`.
- **Caja abierta** (sin uso, con el embalaje abierto) se acepta si no hay ningún
  rastro de uso.
- **Reacondicionado** nunca se asume por fotos: tenés que confirmarlo. Mercado
  Libre exige además 90 días de garantía o más.
- Los defectos graves siempre quedan para revisión, porque tienen que figurar en la descripción.
- Si la marca o el modelo no se pueden leer con seguridad, también queda para revisión.

### Identificación en Mercado Libre (Fase 3)

Con la cuenta vinculada, `./meli process` (o `./meli identify`) confirma cada producto analizado:

1. **Categoría** con el predictor oficial de Mercado Libre.
2. **Producto del catálogo:** primero por código de barras y si no por marca, modelo y
   variante. Se asocia solo si la coincidencia es **exacta**: misma marca y modelo, ningún
   dato en contra y las variantes vistas confirmadas. "iPhone 13" nunca se confunde con
   "iPhone 13 Pro". Si hay varios candidatos o falta verificar algo, queda para revisión
   con los candidatos a la vista. Asociar un producto equivocado del catálogo genera
   reclamos y puede suspender la cuenta.
3. **Requisitos de la categoría**, leídos en el momento:
   - qué estados admite (por ejemplo, los termos no admiten "Caja abierta");
   - qué atributos obligatorios faltan;
   - cuáles pueden ser obligatorios según el resto de la publicación;
   - si se publica obligatoriamente en catálogo.

Si la categoría que sugiere Mercado Libre no es la correcta, cambiala con `./meli categoria <número>`
o desde la web ("Cambiar la categoría" en el producto): es gratis y el precio se recalcula sin
volver a investigar.

`./meli show <número>` muestra la categoría, el producto del catálogo y cada atributo
con su origen (catálogo, fotos o estado).

### Precio recomendado (Fase 4)

`./meli process` (o `./meli price`) investiga cada producto identificado:

1. **Busca precios en la web** con la búsqueda de Claude: fabricante y tiendas argentinas
   primero, marketplaces internacionales como respaldo. No mira Mercado Libre por la web: el
   precio dentro de Mercado Libre entra por la API oficial (precio ganador del catálogo).
2. **Verifica cada precio:** se descarta si la URL no apareció en la búsqueda, si es otra
   variante o si es un valor atípico. Cada descarte queda con su motivo.
3. **Pasa a pesos con el dólar MEP del día** y guarda la cotización usada.
4. **Valúa tu artículo según su estado:** nuevo, caja abierta, usado (por estado estético y
   defectos) o reacondicionado.
5. **Calcula cuánto recibís:** comisión real de Mercado Libre para esa categoría y tipo de
   publicación, menos el envío estimado si lo configurás. Si cargaste `costo:`, también tu margen.
6. **Propone tres precios** (vender rápido, equilibrado o mejor precio) con la explicación paso a paso.

`./meli show <número>` muestra el precio, cuánto recibís, el cálculo y cada fuente, usada o descartada.

Si unas fotos nuevas parecen de un producto que ya existe (mismo producto del catálogo, mismo
código de barras, fotos casi iguales o misma marca y modelo), el producto queda para revisión y
te pregunta si son más fotos del mismo artículo, otra unidad nueva o otra unidad usada. Al
ordenar fotos sueltas, las que son de un artículo ya registrado se proponen para su carpeta.

### Preguntas antes de investigar

Después de analizar las fotos e identificar el producto (lo barato), el sistema arma las
**preguntas** que faltan, sin usar IA, **antes** de investigar precios (lo caro):

| Nivel | Qué significa | Ejemplos |
|---|---|---|
| BLOQUEA | Sin la respuesta no se investiga el precio | Estado de una figura en caja sin precinto; medidas de un mueble sin marca |
| MEJORA | Mejora la identificación o el precio | Foto del código de barras; material |
| PUBLICAR | Mercado Libre lo pide para publicar | Atributos obligatorios de la categoría |
| OPCIONAL | Para tu margen y la comisión exacta | Costo, peso |

- `./meli completar` te pregunta todo con opciones, propone lo que vio la IA y permite aplicar
  el mismo estado a varios productos. Guarda las respuestas en cada `info.txt` y recalcula.
- Responder **no vuelve a pagar** el análisis de fotos: la huella del producto depende solo de las
  fotos. Un cambio en `info.txt` recalcula el estado con código, vuelve a identificar (gratis) y
  recién después investiga, reusando la investigación si sigue vigente.
- Antes de investigar se muestra el costo estimado y se pide confirmación (`--si` para saltearla).
- Las respuestas sobre atributos se guardan con el nombre de Mercado Libre ("Altura: 55 cm"), así
  sirven también para la publicación.

### La ficha se completa sola

Para que tengas que escribir lo menos posible, los atributos de Mercado Libre se completan
primero con fuentes gratis y después, sin costo extra, dentro de la misma búsqueda de precios:

1. **API de Mercado Libre (gratis):** si el producto coincide con el catálogo, se copian los datos
   de la ficha completa del catálogo y de la publicación ganadora (nunca el estado, el SKU ni los
   códigos de otro vendedor). Si hay varios candidatos, `completar` te pregunta cuál es el tuyo y
   con eso la ficha se llena. Lo que falta se pregunta con opciones: las permitidas por la
   categoría o los valores más usados en Mercado Libre.
2. **Búsqueda de precios (sin búsquedas extra):** la IA recibe la lista de atributos que faltan y
   los completa solo con lo que figura en las páginas que ya encontró. Cada valor se acepta solo si
   la URL salió de la búsqueda real y el valor encaja con la categoría (opción válida, número con
   unidad). Queda guardado con origen "web" y su URL, y `_PENDIENTES.txt` se actualiza.

Lo que declares vos en `info.txt` siempre manda. Los artículos sin marca no usan el paso 2: sus
medidas son únicas y las tenés que dar vos.

### Gastar menos en la investigación de precios

- La investigación de un producto se **reusa durante 72 horas** (`RESEARCH_CACHE_HOURS`): cambiar
  costo o peso, volver a procesar u otra unidad del mismo modelo no la pagan de nuevo.
- Máximo 5 búsquedas por producto (`RESEARCH_MAX_SEARCHES`) y esfuerzo medio (`RESEARCH_EFFORT`).
- `RESEARCH_MODEL=claude-sonnet-5-5` reduce el costo por token a la mitad (medí la calidad antes).
- `./meli costs` muestra cuánto se gastó.

### Búsqueda intensa o económica

Cada vez que se investiga un precio elegís el modo, y se ve el costo de cada uno antes de confirmar
(en la web, en la pantalla de confirmación; en la terminal, `./meli price` pregunta o `--modo`):

| Modo | Cómo busca | Costo aprox. | Conviene para |
|---|---|---|---|
| **Intensa** (por defecto) | Modelo principal, hasta 5 búsquedas y una vuelta extra solo en tiendas argentinas | ≈ US$ 0,20 a 0,40 | Coleccionables, importados, productos con pocas ventas |
| **Económica** | Sonnet 5.5, esfuerzo bajo, 2 búsquedas, sin vuelta extra | ≈ US$ 0,05 a 0,10 | Productos comunes con muchas tiendas argentinas (muebles, electrodomésticos) |

El costo estimado de cada modo sale del promedio de tus investigaciones anteriores en ese modo.
`RESEARCH_MODE` cambia el modo por defecto. Con la foto del código de barras, si el producto está
en el catálogo de Mercado Libre, se usa el precio ganador y la búsqueda es gratis en los dos modos.

### Precios más precisos

- **Mercado Libre de todos los países** está bloqueado en la búsqueda web: antes las búsquedas se
  iban a ML de Chile, Colombia o México. El precio dentro de ML llega por la API oficial.
- **Argentina primero:** 1 o 2 búsquedas en tiendas argentinas; el exterior solo como respaldo.
  Si el informe no trae ningún precio de Argentina, una vuelta corta (hasta 3 búsquedas) busca
  solo tiendas locales (`RESEARCH_LOCAL_RETRY`).
- **Precisión del precio** (alta / media / baja) en `show` y en la vista previa. Con precisión
  baja (solo precios del exterior) hay un aviso y `AUTO_PUBLISH` nunca publica solo.
- **Productos internacionales** (marcas sin tienda en Argentina, como Funko o Eaglemoss): la
  búsqueda va a la **tienda oficial de la marca** (por ejemplo funko.com) y el precio de lista se
  convierte con el **dólar MEP del día**, más la **ganancia recomendada** de un importado
  (`PRICING_IMPORT_MARGIN_PCT`, 30 % por defecto). Eso es la referencia de nuevo; después se aplica
  el descuento por estado. Los precios de Amazon o eBay y los usados del exterior no se mezclan,
  porque no incluyen la importación. Si hay precios de tiendas argentinas, mandan esos.
- **`PRICING_IMPORT_FACTOR`:** ajuste opcional para referencias solo del exterior (impuestos y
  envío de importación). Por defecto 1; calibralo con ventas reales.
- **Número de la colección:** para coleccionables que no lo muestran se pregunta (es lo que
  identifica una Eaglemoss o un Funko) y se usa en el catálogo y en la búsqueda.

### Publicar (Fase 5)

Cuando un producto tiene precio, se arma la publicación y vos decidís:

1. `./meli preparar` redacta el nombre y la descripción (IA, unos centavos por producto) y
   valida todo con Mercado Libre **sin publicar**. Si los datos no cambiaron, reusa los textos.
2. `./meli revisar` muestra la vista previa: nombre y alternativas, categoría, estado, garantía,
   envío, precio con la comisión y lo que recibís, fotos, atributos con su origen, descripción y
   controles (✗ bloquea, ! aviso). Elegís **aprobar y publicar**, **editar** (nombre, precio,
   cantidad, descripción o tipo de publicación, sin IA) o **rechazar**.
3. Para publicar hay que escribir `publicar`. Nada se publica solo (`AUTO_PUBLISH=false`).

Cómo se cuida la publicación:

- **Estado y defectos:** los escribe el código al final de la descripción, tal como los informó
  la revisión. La IA no puede omitirlos.
- **Fotos:** se suben sin metadatos (la ubicación GPS del celular no se publica) y a 1920 px
  como máximo.
- **Sin duplicados:** cada publicación lleva un SKU propio del producto. Antes de crearla se
  busca en tu cuenta. Si un intento se cortó, `./meli publicar <n>` verifica qué pasó y nunca
  vuelve a crearla a ciegas.
- **Mercado Libre valida dos veces:** al preparar y justo antes de publicar, con las fotos ya
  subidas.
- **Lo que exige la categoría:** si pide el código de barras, escribilo en `info.txt`
  (`código de barras: 7791234567890`). Si es usado y no tiene, alcanza con el motivo
  (`código de barras: El producto no tiene código registrado`); para un nuevo de marca, no. Si la categoría no admite el estado (por ejemplo, "caja
  abierta" en figuras), elegí `nuevo` o `usado` en `info.txt`. Si la caja está abierta pero el
  producto no se usó, la descripción lo aclara.
- **Garantía:** `LISTING_WARRANTY_TYPE` (por defecto "Sin garantía") y `LISTING_WARRANTY_TIME`.
- **Arreglos con un clic:** desde la vista previa podés elegir el estado que admite la categoría,
  cargar el código de barras o elegir el producto del catálogo. Se guarda en `info.txt` y se
  recalcula sin IA (reusa la investigación y los textos). Si hiciera falta investigar de nuevo, se
  muestra el costo y se pide confirmación.
- **Calidad estimada** antes de publicar (Básica / Estándar / Profesional) con lo que falta, y
  **Clásica contra Premium** con la comisión y lo que recibís en cada una.
- **Aprobación por lote:** `./meli revisar --lote` (o los casilleros en la web) publica juntas las
  que no tienen pendientes ni avisos, escribiendo `publicar N`.
- **Auditoría:** cada preparación, edición, aprobación, rechazo y publicación queda registrada
  (tabla `listing_events`, con origen terminal, web o automático).

### Panel web: todo desde el navegador o el celular

`./meli serve` levanta el panel. En la computadora entrás con el link que imprime. Desde el
celular, con tu PIN (`./meli web pin`, de 6 a 12 números). Desde el panel podés:

- **Ver tus productos como tarjetas,** con la foto de portada, el precio y el próximo paso.
- **Procesar las fotos nuevas, analizar, investigar el precio y preparar la publicación:** todo lo
  pago muestra antes el costo estimado y lo que llevás gastado hoy.
- **Responder lo que falta en formularios** (estado, medidas, código de barras...). Se guarda en
  `info.txt` y se recalcula sin IA.
- **Subir fotos desde la cámara del celular** (Agregar producto) y bajar las de Google Drive.
- **Revisar, editar, aprobar o rechazar publicaciones:**
  - la comisión de Clásica y Premium se recalcula mientras escribís el precio;
  - podés elegir el producto del catálogo viendo las fotos;
  - hay aprobación por lote.
- **Seguir las tareas largas,** que corren de a una dentro de `meli serve`, y ver los costos de IA.

La estética está inspirada en Mercado Libre (barra amarilla, botones azules, tarjetas blancas),
pero sin su logo ni su nombre: es tu herramienta, no una página de Mercado Libre.

**Seguridad del panel:**
- **Sesión:** dura 30 días; `./meli web revocar` las cierra todas.
- **PIN:** máximo 5 intentos fallidos cada 15 minutos.
- **Protecciones:** cookie segura, anti-CSRF en cada formulario y una política de seguridad sin
  scripts externos (htmx va incluido en el proyecto).
- **Publicar** pide escribir `publicar`.

Para usarlo desde el celular fuera de tu casa, exponé el puerto con un túnel HTTPS.

### Gasto de IA bajo control

- **Tope diario** `AI_DAILY_BUDGET_USD` (por defecto US$ 3): si una acción lo supera, pide una
  confirmación extra. Con `--si`, en la terminal frena en lugar de seguir solo.
- **Código de barras leído en tu computadora, gratis:** si alguna foto muestra el código, se lee
  sin IA y se busca el producto exacto en el catálogo. Con coincidencia exacta y precio ganador de
  Mercado Libre, **no se paga la búsqueda web** (`RESEARCH_SKIP_WITH_BUY_BOX`). Incluí la foto del
  código desde el principio: sumar fotos después obliga a volver a analizarlas. Si el producto ya
  está analizado, escribí los números en la pregunta del código de barras.
- `./meli costs` y la página Costos muestran lo gastado hoy, en el mes y en total.

### Detección automática (Fase 7)

No hace falta correr comandos cada vez que sacás fotos. Mientras `meli serve` está prendido (o con
`./meli vigilar` en la terminal), cada 5 minutos (`DETECT_INTERVAL_MINUTES`), **gratis**:

- baja lo nuevo de tu carpeta de Google Drive, si la conectaste;
- detecta fotos sueltas y carpetas nuevas o cambiadas, esperando a que terminen de copiarse;
- deja avisos en **Novedades**, en el inicio de la web: "Producto nuevo", "Fotos listas para
  analizar (≈ US$ X)" o "Hay N fotos sueltas". Cada aviso aparece una sola vez.

**Lo pago, solo si lo activás**, y siempre dentro del tope diario (si se pasa, se pausa y te avisa):

| Opción | Qué hace sola |
|---|---|
| `AUTO_ANALYZE=true` | Analiza con IA las fotos nuevas |
| `AUTO_RESEARCH=true` | Investiga el precio cuando no falta información |
| `AUTO_PREPARE=true` | Arma la publicación cuando hay precio |
| `AUTO_PUBLISH` | **Sigue en false:** publicar siempre lo aprobás vos |

**Fotos sueltas desde la web:** "Ordenar fotos sueltas" pide confirmar el costo. Después la IA
arma un plan con miniaturas y, recién si lo aprobás, mueve las fotos a una carpeta por producto.

### Dashboard (Fase 10)

En la web, **Dashboard** resume todo en una página, con filtro de 7, 30 o 90 días:

- **Ventas estimadas:** las unidades vendidas por el precio de cada revisión del monitor (el
  detalle exacto de cada venta está en Mercado Libre).
- **Tarjetas:** publicaciones activas, unidades vendidas, visitas, conversión (ventas cada 100
  visitas) y gasto de IA, cada una comparada con el período anterior.
- **Gráficos:** visitas por día, gasto de IA por día (fotos, precios y textos, con tu tope
  diario de referencia) y productos por etapa del flujo.
- **Tabla de publicaciones:** precio, referencia del mercado, visitas con un mini-gráfico,
  vendidas, conversión y calidad real contra la estimada antes de publicar.

Cada gráfico tiene tooltip (también con el teclado) y su versión en tabla. Se arma con lo que ya
guardaron el monitoreo y el registro de costos: abrirlo no llama a ninguna API ni gasta nada.

### Monitoreo de publicaciones

Una vez publicado, el sistema sigue cada publicación sin gastar IA (solo lee la API de Mercado
Libre): estado, precio, referencia del mercado, visitas, ventas, stock, preguntas y calidad.

- `./meli monitor` revisa ahora y muestra la tabla, las alertas nuevas y las propuestas.
  Mientras corre `meli serve`, revisa solo cada hora (`MONITOR_INTERVAL_MINUTES`).
- `./meli monitor adoptar` suma las publicaciones que ya tenías, creadas a mano.
- **Alertas:** pausada o en revisión, sin stock, ventas, preguntas sin responder, baja de
  calidad, sin visitas y **mercado alejado más del 10%** de tu precio.
- **Precios:** cuando el mercado se mueve, el monitor propone un precio. **Nunca lo cambia
  solo** (`PRICE_AUTO_UPDATE=false`): lo aplicás con `./meli monitor precios` o desde la página
  Monitoreo.
  - **Límites de precio:** cada publicación los tiene; por defecto, ±15% del precio inicial y
    nunca por debajo de tu costo. Se cambian con `./meli monitor limites`. Para aplicar algo fuera
    de esos límites hay que escribir `aplicar`.
  - **Si cambiaste el precio en Mercado Libre,** la propuesta vence en lugar de pisarlo.
  - **Con la automatización de precios de Mercado Libre activa,** no se toca.
- **Stock y preguntas:** `./meli monitor stock <publicación> <cantidad>` suma unidades y
  `./meli monitor preguntas` te deja responder; las dos cosas también se hacen desde la web.
- **Respuestas sugeridas por la IA:** en cada pregunta, "Sugerir respuesta con IA" (≈ un centavo)
  arma un borrador con los datos reales de la publicación y tus respuestas anteriores.
  - Si falta un dato, no lo inventa: lo deja `[entre corchetes]` y te dice qué falta.
  - Antes de enviar se revisa que no tenga datos de contacto ni links (Mercado Libre bloquea esas
    respuestas) ni un `[dato]` sin completar.
  - **La enviás siempre vos.** Con `AUTO_SUGGEST_ANSWERS=true`, el borrador se prepara solo cuando
    llega una pregunta y aparece en Novedades.

### Fotos desde Google Drive

1. `./meli drive connect`: te guía para crear el cliente OAuth de Google (tipo "App de
   escritorio"), abre el navegador para autorizar **solo lectura** y guarda la carpeta.
2. `./meli process --drive` (o `./meli drive sync`): baja a `productos/` solo lo nuevo o
   modificado, con la misma estructura (subcarpeta = producto, fotos sueltas, `info.txt`).

Nunca se modifica ni se borra nada en Drive. Lo que el orden automático movió localmente no se
vuelve a bajar. Con una **cuenta personal** y la app de Google en modo Testing, Google hace vencer
el permiso a los 7 días: el sistema avisa y se reconecta con `./meli drive connect`. Con **Google
Workspace** y la app interna no pasa.

### Qué se revisa en cada foto

| Aviso | Qué significa |
|---|---|
| Menos de 500 px | Mercado Libre no la acepta: la foto se descarta |
| Menos de 1200 px | Se acepta, pero no permite zoom |
| Parece desenfocada | Conviene repetirla |
| Foto repetida | Es igual a otra de la carpeta: se descarta |
| Más de 10 MB | Se recomprime al publicar |

### Otras reglas

- Las carpetas que empiezan con `_` se ignoran: sirven para archivar.
- Una carpeta con exactamente las mismas fotos que otra se marca como **duplicado** y no se analiza.
- Si renombrás una carpeta, el producto se conserva y no se vuelve a analizar.
- Si agregás fotos o cambiás `info.txt`, el producto se vuelve a analizar.
- Las fotos que se están copiando se esperan unos segundos antes de procesarlas.
- Cada análisis cuesta unos centavos de dólar de API de Anthropic, con hasta 10 fotos por producto.

## Comandos

Todos se ejecutan como `./meli <comando>`.

| Comando | Qué hace |
|---|---|
| `meli setup` | Asistente de configuración (credenciales + vinculación) |
| `meli process` | Ordena las fotos sueltas, escanea `productos/`, analiza, identifica, arma las preguntas que faltan e investiga precios de lo que no está bloqueado (`--si` no pide confirmaciones) |
| `meli organize [carpeta]` | Agrupa fotos sueltas (o una carpeta mezclada) en una subcarpeta por producto |
| `meli scan` | Solo escanea (detecta carpetas y fotos nuevas, sin IA) |
| `meli analyze [números]` | Analiza los pendientes, o los indicados (`--reintentar` incluye los que fallaron) |
| `meli identify [números]` | Confirma en Mercado Libre: categoría, producto del catálogo, estados admitidos y atributos obligatorios (requiere la cuenta vinculada) |
| `meli price [números]` | Investiga precios (web + Mercado Libre) y recomienda un precio con su explicación (`--modo intensa` o `economica`) |
| `meli categoria <número> [código]` | Muestra las categorías posibles de Mercado Libre (`--buscar "texto"`) o fija la elegida; `--sugerida` vuelve a la del predictor. Gratis |
| `meli pendientes` | Lista lo que falta en cada producto y actualiza `productos/_PENDIENTES.txt` |
| `meli completar [números]` | Te pregunta lo que falta producto por producto y lo guarda en cada `info.txt` |
| `meli costs` | Costo estimado de la IA (análisis de fotos e investigación de precios) |
| `meli products` | Lista los productos y su estado |
| `meli show <número>` | Detalle: fotos, datos detectados con confianza y estado del artículo |
| `meli preparar [números]` | Arma y valida la publicación con Mercado Libre, sin publicar |
| `meli revisar [números]` | Vista previa: aprobar y publicar, editar o rechazar |
| `meli publicar <n>` | Retoma una publicación que se cortó (verifica por SKU) o reintenta la descripción |
| `meli publicaciones` | Lista borradores, publicadas y rechazadas |
| `meli revisar --lote` | Aprueba juntas las publicaciones sin pendientes ni avisos |
| `meli demo [--reiniciar]` | Todo el sistema con Mercado Libre y Claude simulados, para probar sin datos reales ni gastos |
| `meli serve` | Panel web con todas las funciones (también desde el celular) y login desde el navegador. Imprime un link secreto; el callback nunca reemplaza una cuenta ya vinculada |
| `meli web pin` / `meli web revocar` | PIN para entrar al panel desde el celular / cerrar todas las sesiones |
| `meli vigilar` | Detección automática en la terminal: novedades cada pocos minutos y monitoreo (Ctrl+C para salir) |
| `meli monitor` | Revisa las publicaciones ahora (gratis): alertas y propuestas de precio |
| `meli monitor adoptar` / `precios` / `limites` / `stock` / `preguntas` / `visto` | Sumar las que ya tenías, aprobar precios, límites, sumar stock, responder, marcar alertas vistas |
| `meli drive connect` / `sync` / `status` / `disconnect` | Fotos desde una carpeta de Google Drive (solo lectura) |
| `meli process --drive` | Baja lo nuevo de Drive y procesa todo |
| `meli auth login` | Vincula la cuenta (flujo manual: pegás la URL de redirección) |
| `meli auth status` | Muestra el usuario vinculado y el vencimiento del token |
| `meli auth refresh` | Fuerza la renovación del token |
| `meli auth logout` | Borra los tokens locales |
| `meli whoami` | `GET /users/me` |
| `meli create-test-user` | Crea un usuario de test (ML no tiene sandbox) |
| `meli price <números> --investigar-de-nuevo` | Investiga de nuevo aunque haya una investigación vigente (se paga; pide confirmación) |

Si `MELI_REDIRECT_URI` apunta a `meli serve` (por ejemplo, detrás de un túnel
HTTPS), el login también funciona desde el navegador en `/auth/login`.

## Seguridad

- Los secretos se leen de variables de entorno. `.env` está en `.gitignore`.
- `access_token` y `refresh_token` se guardan **cifrados** (Fernet) en la base.
- El `refresh_token` es de un solo uso. La renovación corre bajo un lock de archivo
  (`TOKEN_LOCK_PATH`, compartido por todos los procesos de la máquina) y nunca se
  reintenta a ciegas, para no quemar un token ya consumido. Si ML rechaza el token
  pero otro proceso ya lo renovó, se usa el token nuevo de la base.
- Los logs son JSON y se redactan tokens, secretos y contraseñas.

## Tests

```bash
.venv/bin/pytest            # suite completa
.venv/bin/pytest -m smoke   # smoke suite: flujos críticos en segundos
```

Ningún test usa red ni credenciales: las APIs de Mercado Libre y de Anthropic están
simuladas, así que no se gasta nada.

La **smoke suite** (`-m smoke`) corre el CLI real como proceso y verifica las invariantes
que nunca se pueden romper:
- no duplicar publicaciones ante errores;
- rotación del refresh token y tokens cifrados;
- "nuevo" solo con caja sellada y "reacondicionado" nunca por fotos;
- cada foto en un solo grupo y nunca pisar archivos;
- prompts documentados iguales a los del código.

### CI (GitHub Actions)

`.github/workflows/ci.yml` corre en cada push y pull request:

1. **Smoke tests** (Python 3.13). Si fallan, se corta ahí.
2. **Suite completa** en Python 3.12 y 3.13.

No necesita secretos. Si llega un commit nuevo a la misma rama, la corrida anterior se cancela.

## Recrear el proyecto

[docs/PROMPT_GENERICO.md](docs/PROMPT_GENERICO.md) tiene un prompt listo para pegar en un
agente de IA y reconstruir este sistema desde cero, incluidos los agentes con sus prompts
exactos. `tests/test_docs.py` verifica que los prompts documentados sean los mismos que usa
el código: si cambiás uno, el test te avisa que actualices la documentación.

## Licencia

[MIT](LICENSE).
