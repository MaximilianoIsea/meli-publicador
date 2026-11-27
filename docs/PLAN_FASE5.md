# Fase 5: plan

> Siguiente paso de la interfaz (todas las funciones desde la web, estética tipo Mercado Libre):
> ver [PLAN_UI.md](PLAN_UI.md), pendiente de revisión.

Contenido previsto de la Fase 5 (vista previa y aprobación) y notas agregadas por el usuario.

## 1. Vista previa y aprobación (alcance original)

- **Listing Agent:** redacta el título (o el `family_name` si la cuenta usa User Products) y la
  descripción, solo con datos verificados e incluyendo los defectos que exige la política de estado.
- **Vista previa** con fotos, datos, categoría, atributos, precio con su cálculo, comisiones y
  controles, y las opciones [Aprobar y publicar] [Editar] [Rechazar].
- `AUTO_PUBLISH=false` por defecto.

**Estado (2026-11-27): implementado en la terminal** (`preparar`, `revisar`, `publicar`,
`publicaciones`). Lo verificado con la cuenta real (solo `validate`, sin publicar):
- la categoría Figuras de Acción (MLA3422) no admite "Caja abierta";
- pide el GTIN. `EMPTY_GTIN_REASON` (solo por `value_id`) alcanza para un usado, pero no
  para un producto nuevo de marca: ahí el código de barras es obligatorio;
- sin fotos responde `requiresPictures`, que en la vista previa se ignora;
- el envío obligatorio de la cuenta es ME2.

**Estado (2026-11-27, cierre de la fase): completa.**
- Vista previa en la web (también desde el celular), con aprobación por lote, edición con
  comisión en vivo y elección del producto de catálogo con fotos.
- Google Drive de solo lectura.
- Puntos de mejora de la sección 3 (abajo, con lo que se implementó en cada uno).

## 2. Nota: fotos desde Google Drive (pedido del 2026-10-16)

**Implementado (2026-11-27), de solo lectura:** `drive connect`, `drive sync`, `drive status`,
`drive disconnect` y `process --drive`, con OAuth de escritorio (loopback + PKCE) y token cifrado.
Verificado en la documentación de Google:
- `drive.readonly` es un permiso restringido;
- con la app en Testing y un usuario externo (cuenta personal), el refresh token vence a los 7 días;
- con Workspace y la app interna, no.

El orden automático dentro de Drive (punto 5, con permiso de escritura) no se implementó: el orden
se hace en la copia local y un manifiesto evita volver a bajar lo que se movió.

Además de la carpeta local `productos/`, poder conectar una **cuenta de Google Drive** e indicar
**una carpeta** de Drive como origen de las fotos. Así se sacan fotos con el celular, se suben a
Drive y el sistema las procesa igual que si estuvieran en la computadora.

### Diseño previsto

1. **Conexión:**
   - OAuth de Google con un flujo de escritorio: el usuario autoriza en el navegador, como ya hace
     con Mercado Libre.
   - Lo guía el asistente: `./meli setup` (paso opcional) o `./meli drive connect`.
   - El refresh token se guarda **cifrado**, igual que los tokens de Mercado Libre.
2. **Carpeta:** el usuario pega el link de la carpeta de Drive y el sistema extrae el ID.
   - Se guarda en `.env` como `DRIVE_FOLDER_ID`.
   - Se admiten carpetas propias, compartidas y de unidades compartidas (`supportsAllDrives`).
3. **Permisos mínimos:**
   - Solo lectura (`drive.readonly`) si nada más se descargan las fotos.
   - Permiso de escritura únicamente si el usuario quiere que el **orden automático** (Grouping
     Agent) también mueva las fotos dentro de Drive. Se pregunta al conectar.
4. **Sincronización a una copia local:**
   - Drive se baja a una caché local (`data/drive/<carpeta>/`) con la misma estructura: una
     subcarpeta por producto, fotos sueltas en la raíz e `info.txt` opcional.
   - El resto del sistema (escáner, agentes, base) no cambia: ya funciona sobre carpetas locales.
   - Solo se descarga lo nuevo o modificado (comparando `md5Checksum` y `modifiedTime` de la API
     de Drive). Las fotos de Google Fotos o HEIC del celular se procesan igual.
   - Un archivo que se está subiendo (tamaño 0 o modificado hace segundos) se espera, como hoy con
     los archivos a medio copiar.
5. **Orden en Drive:** con permiso de escritura, el plan del Grouping Agent se aplica también en
   Drive: crea las subcarpetas con nombre por marca y modelo y mueve los archivos. Siempre con el
   mismo plan, la misma confirmación y el mismo historial.
6. **Comandos previstos:**
   - `./meli drive connect`: autorizar y elegir la carpeta.
   - `./meli drive sync`: bajar lo nuevo.
   - `./meli process --drive`: sincronizar y procesar todo.
   - Más adelante, la detección automática periódica (Fase 7).
7. **Seguridad:**
   - Nunca se borra nada en Drive.
   - Con solo lectura, Drive no se modifica.
   - Los tokens nunca se loguean.
   - Las fotos se procesan igual que las locales: el costo de `info.txt` tampoco se envía a la IA.
8. **Antes de escribir código:**
   - consultar la documentación oficial actual de la API de Google Drive v3 (OAuth para
     aplicaciones de escritorio, `files.list` con `q` por carpeta, descargas, `changes`);
   - definir con el usuario si usa una cuenta personal o de Google Workspace, porque las apps sin
     verificar tienen límites en el consentimiento de OAuth.

## 3. Puntos de mejora frente a Mercado Libre y a lo que ya tenemos (2026-10-16)

**Implementado (2026-11-27):**
1. **Publicación de punta a punta:** sí.
2. **Respaldo de cada dato:** el origen de cada atributo (catálogo, publicación ganadora, web con
   URL, vendedor, fotos) se ve en la vista previa. El estado y los defectos los escribe el código.
3. **Controles antes de publicar:** reglas del nombre, mínimo de precio, catálogo obligatorio,
   máximo de descripción y `POST /items/validate` dos veces. Los endpoints sueltos (condicionales
   y validador de GTIN) no hacen falta: `validate` ya devuelve esos errores.
4. **Calidad estimada:** sí (`listing/quality.py`). La calibración con `/item/{id}/performance` es
   de la Fase 6.
5. **Arreglos con un clic:** estado, código de barras y producto del catálogo (`workflow.py`).
6. **Fotos honestas:** la portada es la mejor foto propia; no hay fotos generadas. El recorte y
   el fondo blanco quedan opcionales para más adelante.
7. **Clásica o Premium con números:** sí.
8. **Aprobación por lote:** sí.
9. **Edición con recálculo y auditoría:** sí (`listing_events`).
10. **Sin duplicados:** SKU determinístico más un aviso si ya publicaste el mismo producto de
    catálogo. "Sumar stock" a una publicación existente es de la Fase 6.
11. **User Products automático:** sí.
12. **Desde el celular:** sí (`./meli serve`).

Qué ofrece hoy Mercado Libre para armar una publicación: botones con IA campo por campo
("Sugerir título", "Sugerir características", "Sugerir descripción"), datos del catálogo si se
carga el código universal, fotos generadas con IA (la versión masiva exige reputación verde y
ventas previas) y un puntaje de calidad (`/item/{id}/performance`, niveles Básica / Estándar /
Profesional) que **solo existe después de publicar**. Las validaciones de calidad
(doc "Validaciones") se aplican **al crear** el ítem: si fallan, la publicación se rechaza o
queda con advertencias.

Dónde la Fase 5 puede ser mejor:

1. **Publicación lista de punta a punta, no campo por campo.** El Listing Agent arma título (o
   `family_name`), descripción y ficha completa a partir de todo lo que ya sabemos (fotos,
   catálogo, specs con URL verificada, estado y defectos). El vendedor revisa una vez, en lugar de
   tocar cada botón.
2. **Cada afirmación con su respaldo.** En la vista previa, cada dato del título y la descripción
   muestra de dónde salió: foto N, catálogo de ML o URL de la especificación. ML no explica de
   dónde sacan sus sugerencias.
3. **Controles antes de publicar, no después.** Simular en código las validaciones documentadas de
   ML y prevenir el rechazo o la moderación:
   - **Título:**
     - largo mínimo y máximo (`max_title_length`, `item.title.minimum_length`);
     - género coherente con `GENDER` (`invalid.title.gender`);
     - nada de stock, envío, cuotas, "nuevo" o "usado";
     - marcas de terceros solo para indicar compatibilidad.
   - **Atributos:**
     - obligatorios y condicionales completos (`item.attributes.missing_required`,
       `item.attribute.missing_conditional_required`, validado con
       `POST /categories/{id}/attributes/conditional`);
     - GTIN válido para el dominio y la marca, con `/product-identifier/validator`.
   - **Fotos y descripción:** cantidad máxima de fotos por categoría (`max_pictures_per_item`),
     tamaño mínimo y largo de la descripción (`max_description_length`).
   - **Validación oficial final:** `POST /items/validate` antes del `POST /items`.
4. **Puntaje de calidad estimado antes de publicar.** ML mide la calidad recién publicada. Se puede
   estimar antes con lo que ya tenemos (atributos completos, cantidad y calidad de fotos, GTIN,
   descripción) y mostrar qué falta para el nivel "Profesional". Después de publicar, se compara
   con el puntaje real de `/item/{id}/performance` para calibrar la estimación.
5. **Arreglos con un clic para los motivos de revisión.** Cada motivo trae una acción sugerida,
   por ejemplo:
   - "La categoría no admite Caja abierta" → "Publicar como Nuevo" o "como Usado";
   - "Falta el peso" → un campo para cargarlo;
   - "Posible mismo producto que #1" → "Sumar fotos", "Sumar stock" o "Es otro artículo".
6. **Fotos honestas.** Usar como portada la mejor foto propia (la más nítida, sin avisos) y,
   opcionalmente, fondo blanco y recorte que no tapen defectos. La foto del defecto queda en la
   galería y la descripción la referencia. ML genera fotos con IA que pueden no ser fieles al
   artículo, sobre todo en usados.
7. **Clásica o Premium, con números.** Calcular con `listing_prices` cuánto recibís en cada tipo de
   publicación (Premium cobra más, pero ofrece cuotas sin interés) y recomendar uno según el precio y
   el margen.
8. **Aprobación por lote.** Aprobar o rechazar varios productos a la vez, con filtros (todos los
   que no tienen motivos de revisión, todos los de una categoría). En ML se publica de a uno.
9. **Edición con recálculo en vivo.** Al editar precio, título o tipo de publicación se recalculan
   comisión, recibís, margen y controles. Cada aprobación queda registrada (qué se aprobó, cuándo y
   con qué datos), como auditoría.
10. **Sin duplicados en ML.** Antes de publicar, buscar en tus publicaciones activas si ya existe el
    mismo producto (por SKU determinístico y por `catalog_product_id`) y ofrecer "sumar stock" en
    lugar de crear otra publicación. Esto va junto con el reconocimiento de productos existentes de
    la Fase 4.
11. **Modelo User Products automático.** Según el tag `user_product_seller` de la cuenta, armar el
    payload con `family_name` y sin `title`, o al revés, sin que el vendedor tenga que saberlo.
12. **Vista previa también desde el celular.** La UI web es responsive, así se puede aprobar desde
    el teléfono, sobre todo si las fotos se suben desde Drive.

Pendientes de lo que ya tenemos, que conviene cerrar en esta fase:
- Probar todo con **fotos reales** y la cuenta vinculada (nada de lo que usa IA o token corrió
  todavía con datos reales).
- Armar un **set de evaluación** con productos reales: identificación correcta, estado correcto y
  precio frente al de venta real y a la referencia de ML. Sin eso no se puede afirmar que el agente
  es mejor.
- Ajustar los factores de valuación por estado con ventas reales.

## 4. Hallazgos con la cuenta real (2026-11-03)

Primera prueba con la cuenta vinculada (`MAXI_ISEA`, tag `user_product_seller`), solo lecturas:

- **Modelo User Products confirmado:** el Listing Agent arma `family_name` y no `title`.
- **`/products/search` funciona como se esperaba, pero el catálogo tiene datos sucios.** Para
  "Sony WH-1000XM5" aparecieron almohadillas de repuesto, un modelo cargado como "Sony
  WH-1000XM5 Preto", un "In-ear" con modelo WH-1000XM5 y un número de modelo "1". El comparador
  estricto no asocia nada equivocado, pero va a dejar muchos productos como "ambiguo".
  **Prioridad para la Fase 5:** elegir el producto del catálogo con un clic, mostrando las fotos y
  los atributos de cada candidato.
- **Los 5 resultados tenían `listing_strategy: catalog_required`:** en auriculares la asociación
  al catálogo es obligatoria, así que resolver la ambigüedad bloquea la publicación.
- **`/products/{id}`** trae `family_name`, `children_ids`, `parent_id` y `pickers`. `buy_box_winner`
  puede venir vacío, y el código ya lo contempla.
- **`/sites/MLA/listing_prices`** coincide con lo implementado: Clásica 15,5% para Auriculares a
  $ 399.900, sin cargo fijo con logística drop_off y 800 g.

## 5. Requisito: preguntar antes de investigar (pedido del 2026-11-13)

**Motivo:** en la primera prueba real, la investigación de precios fue lo más caro (US$ 0,97 de
US$ 1,43) y no sirvió para los muebles, porque faltaban sus medidas. Preguntar los datos faltantes
**antes** de la investigación evita pagar búsquedas que se descartan o se repiten.

**Diseño:**
1. **Orden:** análisis de fotos (hace falta para saber qué es) → identificación en ML (gratis) →
   **preguntas** (gratis) → investigación de precios (lo caro).
2. **Preguntas generadas por código, no por IA:**
   - el estado que no se pudo confirmar;
   - los atributos obligatorios reales de la categoría (API de ML);
   - medidas y material para artículos sin marca;
   - foto del código de barras para coleccionables sin código;
   - costo y peso, opcionales.
   - Cada pregunta tiene un nivel: BLOQUEA / MEJORA / PUBLICAR / OPCIONAL.
3. **Bloqueo selectivo:** con una pregunta BLOQUEA sin responder, el producto queda en
   `falta_info` y no se investiga. Las demás se pueden saltear.
4. **`./meli completar`:**
   - pregunta producto por producto, con opciones;
   - propone el valor sugerido por la IA;
   - permite aplicar la misma respuesta a varios productos;
   - escribe el `info.txt`.

   `productos/_PENDIENTES.txt` se regenera en cada corrida como resumen.
5. **Responder no paga IA de nuevo:** la huella del producto depende solo de las fotos. Un cambio en
   `info.txt` recalcula el estado con la política (código), vuelve a identificar (gratis) y, si
   corresponde, recalcula el precio. Si la investigación del mismo producto sigue vigente, se reusa.
6. **Respuestas que sirven dos veces:** las de atributos se guardan con el nombre del atributo de
   ML ("Altura: 55 cm"), para completar la publicación en la Fase 5 sin volver a preguntar.
7. **Confirmación de costo:** antes de investigar se muestra "Investigar N producto(s) ≈ US$ X" y
   se pide confirmación (`--si` para saltearla). Los productos con investigación reutilizable no cuentan.
8. **Autocompletar antes de preguntar (implementado):** nivel 0 con la API de ML (ficha del
   catálogo, publicación ganadora, opciones de `top_values`, confirmación del producto de catálogo)
   y nivel 1 dentro de la misma investigación de precios (atributos con URL verificada y valor
   validado contra la categoría). Un nivel 2 (búsqueda dedicada solo para la ficha) queda descartado
   por costo.
