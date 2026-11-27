# Plan: la web como forma principal de uso

Nota pedida el 2026-11-27, **para revisar entre los dos antes de implementar**. Primero van los
pedidos del usuario; después, las notas propias, con las preguntas a decidir.

## 1. Pedidos

1. **Todas las funciones desde la web, no solo la vista previa.**
   - Hoy se corren desde la web: revisar, editar, aprobar, rechazar, arreglos con un clic y
     elegir el producto del catálogo.
   - Falta todo lo anterior a eso: procesar (ordenar, escanear, analizar, identificar), responder
     las preguntas (`completar`), investigar precios, preparar, sincronizar Drive y ver los costos.
   - En la terminal no cambia nada: los dos usan los mismos servicios.
2. **Publicaciones y productos con sus fotos y los campos por llenar.**
   - Cada producto se ve como una tarjeta con su portada y su estado. Muestra lo que falta como un
     formulario: los mismos niveles BLOQUEA / MEJORA / PUBLICAR / OPCIONAL, con opciones, el valor
     sugerido por la IA y respuestas en lote (por ejemplo, el mismo estado para varios productos).
   - Al guardar, se escribe en `info.txt` y se recalcula sin IA, como hoy en los arreglos con un
     clic.
3. **Si hace falta una búsqueda, se hace desde la web.**
   - Al completar lo que bloqueaba, la tarjeta ofrece "Investigar precio (≈ US$ X)".
   - Se mantiene la regla actual: nada pago corre sin una confirmación explícita con el costo
     estimado. El botón es esa confirmación.
4. **Recomendar fotos del código de barras** para no pagar una búsqueda grande.
   - En la carga de fotos, en las preguntas y en el README (este último ya agregado).
   - Con el código, el producto se identifica exacto en el catálogo. El precio ganador de
     Mercado Libre llega gratis por la API y la investigación web puede ser mucho más corta o
     no hacer falta (ver la nota 2 de la sección 2).
5. **Estética inspirada en Mercado Libre**, para que resulte familiar:
   - barra superior amarilla, botones primarios azules, fondo gris claro y tarjetas blancas con
     sombra suave;
   - precio grande, chips de estado y la estructura de una página de producto (galería a la
     izquierda; precio y acción a la derecha).

## 2. Notas propias (a revisar juntos)

1. **Tareas largas en segundo plano.**
   - Analizar fotos o investigar precios tarda de segundos a minutos, y una página web no puede
     quedarse esperando.
   - Propuesta: una cola de tareas simple en la base (tabla `jobs`: tipo, producto, estado,
     progreso, costo real) y un solo worker en el mismo proceso de `meli serve`.
   - La página consulta el avance cada pocos segundos. Si se corta, la tarea se retoma o se marca
     con error, nunca se repite paga sin avisar.
   - **A decidir:** ¿un worker dentro de `serve` alcanza, o lo querés separado (`meli worker`)?
2. **Leer el código de barras localmente, gratis, antes de la IA.**
   - Una librería de lectura de códigos (por ejemplo, zxing-cpp) en la foto da el GTIN sin
     costo. Con él se busca en el catálogo (`/products/search` por identificador) antes del
     análisis de visión.
   - Si hay coincidencia exacta con precio ganador, la investigación web puede saltearse o
     limitarse a 1 o 2 búsquedas.
   - Es la mayor palanca de ahorro. Va junto con el pedido 4: así la recomendación de
     fotografiar el código se convierte en un beneficio inmediato.
   - **A decidir:** ¿agregamos la dependencia? Pesa unos MB y funciona en macOS y Linux.
3. **Tope de gasto.**
   - Con botones en la web es más fácil gastar sin darse cuenta. Propuesta: `AI_DAILY_BUDGET_USD`
     (por ejemplo, US$ 3).
   - Al llegar al tope, todo lo pago pide una confirmación extra. La web muestra el gasto del día
     y del mes (hoy lo da `./meli costs`).
4. **Subir fotos desde el celular directamente.**
   - Además de Drive, un botón "Agregar producto" con `<input type="file" capture>` abre la
     cámara, sube las fotos y crea la carpeta.
   - Para el celular puede ser más simple que Drive, y no tiene el vencimiento de 7 días.
   - Hay que validar el tipo y el tamaño (10 MB por foto, como Mercado Libre) y nunca usar el
     nombre del archivo subido como ruta.
5. **Inspirada, no copiada.**
   - Colores y estructura parecidos sí. El logo, el nombre y la tipografía propia de Mercado
     Libre no: es una herramienta del vendedor, no puede parecer una página oficial de Mercado
     Libre.
   - Propuesta: nombre propio de la app, tipografía del sistema y la paleta en variables CSS, para
     ajustarla fácil. El modo oscuro se mantiene.
6. **Acceso desde el celular.**
   - Hoy el link secreto deja una cookie de 12 horas. Para usarlo seguido desde el teléfono
     conviene un PIN corto o una cookie más larga que se pueda revocar desde la terminal
     (`meli serve --revocar`).
   - El servidor expuesto por un túnel HTTPS tiene que limitar los intentos de entrada.
   - **A decidir:** ¿PIN, cookie más larga, o los dos?
7. **Componentes con un poco de JavaScript.**
   - Hoy las páginas se arman en el servidor, sin librerías. Para formularios que se actualizan
     solos (avance de tareas, comisión en vivo, preguntas en lote) propongo htmx, una librería
     chica, sin armado de frontend: el código queda en Python.
   - La alternativa es una app de frontend completa (React o similar), más pesada de mantener.
   - **A decidir:** htmx o frontend completo.
8. **Estados vacíos y guía.**
   - La primera vez, la web muestra los pasos: conectar la cuenta, cargar fotos, responder,
     investigar, revisar y publicar.
   - Cada tarjeta dice el próximo paso concreto ("Falta el estado", "Listo para investigar",
     "Listo para publicar").
9. **Pruebas de la interfaz.**
   - Además de los tests con `TestClient`, algunas pruebas de punta a punta en un navegador
     (Playwright) para el recorrido completo en tamaño celular. Las corre el CI solo en la rama
     principal, para no hacerlo lento.
10. **Lo que queda solo en la terminal:**
    - `setup` y la vinculación inicial de cuentas, que manejan secretos;
    - `keygen`;
    - todo lo que borra datos.

## 3. Orden propuesto

1. Cola de tareas y tope de gasto (lo necesitan todas las acciones pagas).
2. Lectura local del código de barras (ahorro inmediato).
3. Tarjetas de productos con fotos y preguntas como formularios; acciones de procesar,
   investigar y preparar.
4. Estética inspirada en Mercado Libre y guía de primeros pasos.
5. Subir fotos desde el celular y el acceso con PIN.
6. Pruebas en el navegador.

Esto se puede hacer antes de la Fase 6 o entre medio. Lo decidimos al revisar esta nota.
