# Meli Publicador

Publicación automatizada en Mercado Libre Argentina a partir de fotos en carpetas.
Análisis de viabilidad y arquitectura: [docs/VIABILIDAD_Y_ARQUITECTURA.md](docs/VIABILIDAD_Y_ARQUITECTURA.md).

## Estado

| Fase | Estado |
|---|---|
| 1. OAuth con Mercado Libre + asistente de configuración | ✅ |
| 2. Lectura de carpetas y análisis de imágenes | pendiente |
| 3. Identificación de producto | pendiente |
| 4. Investigación de specs y precios | pendiente |
| 5. Preview de publicación | pendiente |
| 6. Publicación por API | pendiente |
| 7. Detección automática de carpetas nuevas | pendiente |
| 8-9. Monitoreo y actualización | pendiente |
| 10. Dashboard | pendiente |

## Inicio rápido

1. Creá una aplicación en <https://developers.mercadolibre.com.ar/devcenter>
   con permisos de **lectura, escritura y `offline_access`**, y un **redirect URI**
   HTTPS fijo (puede ser una página tuya aunque no exista: solo vas a copiar la
   URL a la que te redirige).
2. Instalá y configurá todo con un solo comando:
   ```bash
   ./instalar.sh
   ```
   El asistente te pide el App ID, la Secret Key y el redirect URI, genera la
   clave de cifrado y vincula tu cuenta (tiene que ser la **administradora**,
   no un colaborador). Al final muestra si tu cuenta publica con el modelo
   **User Products** o con el modelo legacy.

Para volver a configurar en cualquier momento: `./meli setup`.

## Comandos

Todos se ejecutan como `./meli <comando>`.

| Comando | Qué hace |
|---|---|
| `meli setup` | Asistente de configuración (credenciales + vinculación) |
| `meli auth login` | Vincula la cuenta (flujo manual: pegás la URL de redirección) |
| `meli auth status` | Muestra el usuario vinculado y el vencimiento del token |
| `meli auth refresh` | Fuerza la renovación del token |
| `meli auth logout` | Borra los tokens locales |
| `meli whoami` | `GET /users/me` |
| `meli create-test-user` | Crea un usuario de test (ML no tiene sandbox) |
| `meli serve` | App web: `/auth/login`, `/auth/callback`, `/auth/status` |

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
.venv/bin/pytest
```

## Recrear el proyecto

[docs/PROMPT_GENERICO.md](docs/PROMPT_GENERICO.md) tiene un prompt listo para pegar en un agente de IA y reconstruir este sistema desde cero.
