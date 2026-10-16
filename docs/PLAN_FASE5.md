# Fase 5: plan

Contenido previsto de la Fase 5 (vista previa y aprobación) y notas agregadas por el usuario.

## 1. Vista previa y aprobación (alcance original)

- **Listing Agent:** redacta el título (o el `family_name` si la cuenta usa User Products) y la
  descripción, solo con datos verificados e incluyendo los defectos que exige la política de estado.
- **Vista previa** con fotos, datos, categoría, atributos, precio con su cálculo, comisiones y
  controles, y las opciones [Aprobar y publicar] [Editar] [Rechazar].
- `AUTO_PUBLISH=false` por defecto.

## 2. Nota: fotos desde Google Drive (pedido del 2026-10-16)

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
