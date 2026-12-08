# Interfaz del panel web

El panel (`./meli serve`) es HTML generado en el servidor con [htmx](https://htmx.org/): sin
compilación ni Node. El estilo toma la **estructura de [shadcn/ui](https://ui.shadcn.com/)** (tarjetas
con borde fino, inputs con anillo de foco, etiquetas redondeadas, botones primario / secundario /
peligro) con los **colores inspirados en Mercado Libre**: barra amarilla `#ffe600`, azul `#3483fa` y
fondo gris `#ebebeb`. Todo el CSS está en `src/meli/web/pages.py` (`CSS`), con modo oscuro automático.

Las capturas salen de la demo (`./meli demo`: Mercado Libre y Claude simulados, sin datos reales).
Para regenerarlas: `.venv/bin/python scripts/capturas_ui.py` (necesita el extra `e2e`).

## Capturas

### Productos
![Productos](capturas/01-productos.png)

### Confirmación de costo antes de gastar en IA
![Confirmar costo](capturas/02-confirmar-costo.png)

### Completar los datos que faltan (sin IA)
![Completar datos](capturas/03-completar-datos.png)

### Investigar precio: búsqueda intensa o económica
![Modo de búsqueda](capturas/04-modo-de-busqueda.png)

### Producto: precio, cálculo y fuentes
![Producto](capturas/05-producto.png)

### Vista previa de la publicación (se publica solo al escribir "publicar")
![Vista previa](capturas/06-vista-previa.png)

### Monitoreo de publicaciones
![Monitoreo](capturas/07-monitoreo.png)

### Dashboard
![Dashboard](capturas/08-dashboard.png)

### Celular y modo oscuro
<p>
<img src="capturas/09-celular.png" alt="Panel en el celular" width="300">
<img src="capturas/10-dashboard-oscuro.png" alt="Dashboard en modo oscuro" width="520">
</p>

## Diseño

`diseno/` tiene el boceto con el que se definió el estilo (formato del lienzo de diseño de Claude):

- `Main.dc.html`: vista previa de una publicación (pestañas, tipo Clásica / Premium, comisión en
  vivo, "Aprobar y publicar" habilitado solo al escribir "publicar").
- `Componentes.dc.html`: componentes que todavía no están en el panel: tabla de productos con
  buscador y filtros, diálogo de confirmación de costo y aviso emergente.
- `canvas.json`: la disposición de las dos pantallas en el lienzo.

Los archivos necesitan el visor del lienzo para verse interactivos; en GitHub se leen como código.
Lo que ya está implementado se ve en las capturas de arriba.
