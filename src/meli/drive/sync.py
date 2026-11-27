"""Sincroniza una carpeta de Google Drive con la carpeta local de productos (solo lectura).

Drive API v3 (documentación oficial consultada el 2026-11-27):
- files.list con q="'<carpeta>' in parents and trashed = false", paginado con nextPageToken y
  supportsAllDrives / includeItemsFromAllDrives para unidades compartidas;
- files.get con alt=media para bajar el contenido (los documentos nativos de Google no se bajan así
  y no tienen md5Checksum: se ignoran).

Reglas:
- Misma estructura que la carpeta local: subcarpeta = producto, fotos sueltas en la raíz, info.txt.
- Solo se baja lo nuevo o modificado. Un manifiesto (id de Drive -> md5) recuerda lo ya bajado, así
  una foto que el orden automático movió localmente no se vuelve a bajar.
- Un archivo que cambió hace menos de DRIVE_SETTLE_SECONDS (o vacío) se baja en la próxima vez.
- El info.txt local que respondiste con ./meli completar no se pisa salvo que cambie en Drive.
- Nunca se escribe ni se borra nada en Drive.
"""

import json
import logging
import os
import re
import time
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path

import httpx

from meli.drive.auth import DriveAuth, DriveAuthError
from meli.ingest.images import IMAGE_EXTENSIONS
from meli.ingest.notes import NOTES_FILENAME

log = logging.getLogger(__name__)

FILES_URL = "https://www.googleapis.com/drive/v3/files"
FOLDER = "application/vnd.google-apps.folder"
_FOLDER_LINK = re.compile(r"/folders/([A-Za-z0-9_-]{10,})")
_ID = re.compile(r"^[A-Za-z0-9_-]{10,}$")


def folder_id_from(link_or_id: str) -> str | None:
    """Acepta el link de la carpeta (https://drive.google.com/drive/folders/<id>?...) o el id."""
    text = link_or_id.strip()
    match = _FOLDER_LINK.search(text)
    if match:
        return match.group(1)
    return text if _ID.match(text) else None


def safe_name(name: str) -> str | None:
    """Nombre de archivo o carpeta seguro en disco: sin barras ni rutas relativas."""
    name = name.replace("/", "_").replace("\\", "_").strip()
    if not name or name in (".", "..") or name.startswith("."):
        return None
    return name


@dataclass
class SyncSummary:
    downloaded: list[str] = field(default_factory=list)
    unchanged: int = 0
    waiting: list[str] = field(default_factory=list)  # se están subiendo
    ignored: list[str] = field(default_factory=list)  # no son fotos ni info.txt


class DriveSync:
    def __init__(self, http: httpx.Client, auth: DriveAuth, folder_id: str, dest: Path, manifest_path: Path, *,
                 settle_seconds: float, clock: Callable[[], float] = time.time):
        self._http = http
        self._auth = auth
        self._folder_id = folder_id
        self._dest = dest
        self._manifest_path = manifest_path
        self._settle = settle_seconds
        self._clock = clock

    def sync(self) -> SyncSummary:
        if not self._folder_id:
            raise DriveAuthError("Falta la carpeta de Drive: ./meli drive connect")
        summary = SyncSummary()
        manifest = self._load_manifest()
        root = self._dest.resolve()
        for rel_parts, item in self._walk(self._folder_id, ()):
            rel = "/".join(rel_parts)
            name = rel_parts[-1]
            if item["mimeType"].startswith("application/vnd.google-apps") or "md5Checksum" not in item:
                summary.ignored.append(rel)
                continue
            if name != NOTES_FILENAME and Path(name).suffix.lower() not in IMAGE_EXTENSIONS:
                summary.ignored.append(rel)
                continue
            known = manifest.get(item["id"])
            if known and known["md5"] == item["md5Checksum"]:
                summary.unchanged += 1
                continue
            modified = datetime.fromisoformat(item["modifiedTime"].replace("Z", "+00:00")).timestamp()
            if int(item.get("size") or 0) == 0 or self._clock() - modified < self._settle:
                summary.waiting.append(rel)
                continue
            target = (root / Path(*rel_parts)).resolve()
            if root not in target.parents:
                summary.ignored.append(rel)  # nunca fuera de la carpeta de productos
                continue
            self._download(item["id"], target, modified)
            manifest[item["id"]] = {"path": rel, "md5": item["md5Checksum"]}
            self._save_manifest(manifest)  # de a uno: si se corta, no se vuelve a bajar lo hecho
            summary.downloaded.append(rel)
        log.info("drive_sync_done", extra={"downloaded": len(summary.downloaded), "waiting": len(summary.waiting)})
        return summary

    def _walk(self, folder_id: str, prefix: tuple[str, ...]) -> Iterator[tuple[tuple[str, ...], dict]]:
        for item in self._list(folder_id):
            name = safe_name(item["name"])
            if name is None:
                continue
            if item["mimeType"] == FOLDER:
                # Mismas convenciones que la carpeta local: "_" y "." se ignoran (archivo, pendientes)
                if not name.startswith("_") and len(prefix) < 2:
                    yield from self._walk(item["id"], prefix + (name,))
                continue
            yield prefix + (name,), item

    def _list(self, folder_id: str) -> Iterator[dict]:
        token = None
        while True:
            params = {
                "q": f"'{folder_id}' in parents and trashed = false",
                "fields": "nextPageToken,files(id,name,mimeType,md5Checksum,modifiedTime,size)",
                "supportsAllDrives": "true", "includeItemsFromAllDrives": "true", "pageSize": "1000",
            }
            if token:
                params["pageToken"] = token
            body = self._get(FILES_URL, params).json()
            yield from body.get("files", [])
            token = body.get("nextPageToken")
            if not token:
                return

    def _download(self, file_id: str, target: Path, modified: float) -> None:
        resp = self._get(f"{FILES_URL}/{file_id}", {"alt": "media", "supportsAllDrives": "true"})
        target.parent.mkdir(parents=True, exist_ok=True)
        tmp = target.with_name(f".{target.name}.descargando")
        tmp.write_bytes(resp.content)
        os.utime(tmp, (modified, modified))  # la fecha de Drive: el escáner no lo toma como "copiando"
        tmp.replace(target)

    def _get(self, url: str, params: dict) -> httpx.Response:
        for attempt in range(2):
            try:
                resp = self._http.get(url, params=params,
                                      headers={"Authorization": f"Bearer {self._auth.access_token()}"})
            except httpx.HTTPError as exc:
                raise DriveAuthError(f"No hay conexión con Google Drive ({type(exc).__name__}).") from exc
            if resp.status_code == 401 and attempt == 0:
                self._auth._access = None  # token vencido: se renueva una vez
                continue
            if resp.status_code == 404:
                raise DriveAuthError("No se encontró la carpeta de Drive o no tenés acceso: revisá el link (./meli drive connect).")
            if resp.status_code != 200:
                raise DriveAuthError(f"Google Drive respondió {resp.status_code}. Probá de nuevo más tarde.")
            return resp
        raise DriveAuthError("Google Drive rechazó el acceso. " + "Volvé a conectar: ./meli drive connect")

    def _load_manifest(self) -> dict:
        try:
            return json.loads(self._manifest_path.read_text())
        except (FileNotFoundError, ValueError):
            return {}

    def _save_manifest(self, manifest: dict) -> None:
        self._manifest_path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self._manifest_path.with_suffix(".tmp")
        tmp.write_text(json.dumps(manifest, indent=1))
        tmp.replace(self._manifest_path)
