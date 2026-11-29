"""Fase 7: detección automática de fotos y carpetas nuevas, novedades y orden desde la web."""

import os
import re
from pathlib import Path
from types import SimpleNamespace

from fastapi.testclient import TestClient

from helpers import make_photo
from meli.db.models import Notification
from meli.ingest.organizer import OrganizePlan, PlannedGroup, plan_from_dict, plan_to_dict
from meli.ingest.scanner import FolderScanner
from meli.orchestrator.detector import Detector, loose_photos
from test_identification import root, sessions  # noqa: F401


def photo(path: Path, seed: int = 1) -> Path:
    make_photo(path, seed=seed)
    os.utime(path, (1, 1))  # ya terminó de copiarse
    return path


def detector(sessions, root, **kwargs):  # noqa: F811
    return Detector(sessions, root, FolderScanner(sessions, root, settle_seconds=10, blur_threshold=30), **kwargs)


def notices(sessions):  # noqa: F811
    with sessions() as s:
        return [(n.kind, n.message) for n in s.query(Notification).order_by(Notification.id)]


def test_detects_new_folders_and_loose_photos_without_repeating(sessions, root):  # noqa: F811
    photo(root / "funko_flash" / "a.jpg")
    photo(root / "suelta.jpg", seed=2)
    report = detector(sessions, root, analysis_cost=lambda: 0.05).run()
    assert report.new == ["funko_flash"] and report.loose == 1 and len(report.pending_analysis) == 1
    kinds = [k for k, _ in notices(sessions)]
    assert kinds == ["sueltas", "nuevo", "analizar"]
    assert "≈ US$ 0.05" in notices(sessions)[2][1]
    detector(sessions, root).run()
    assert len(notices(sessions)) == 3  # la segunda vuelta no repite avisos


def test_files_still_copying_wait(sessions, root):  # noqa: F811
    make_photo(root / "nuevo" / "a.jpg")  # recién copiada: fecha actual
    report = detector(sessions, root).run()
    assert report.new == [] and notices(sessions) == []


def test_auto_analyze_within_budget_or_notice(sessions, root):  # noqa: F811
    photo(root / "a" / "1.jpg")
    queued = []
    report = detector(sessions, root, enqueue_analysis=lambda ids: (queued.extend(ids) or True, "")).run()
    assert queued and report.queued == ["a"]
    assert not any(k == "analizar" for k, _ in notices(sessions))
    photo(root / "b" / "1.jpg", seed=3)
    detector(sessions, root, enqueue_analysis=lambda ids: (False, "Procesamiento automático en pausa: tope.")).run()
    assert ("tope", "Procesamiento automático en pausa: tope.") in notices(sessions)


def test_drive_errors_do_not_stop_local_detection(sessions, root):  # noqa: F811
    photo(root / "a" / "1.jpg")

    def broken():
        raise RuntimeError("El permiso de Google Drive venció")

    report = detector(sessions, root, drive_sync=broken).run()
    assert report.new == ["a"] and notices(sessions)[0] == ("drive", "Google Drive: El permiso de Google Drive venció")


def test_organize_plan_roundtrip_is_path_safe(tmp_path):
    root = tmp_path / "productos"
    a = photo(root / "a.jpg")
    b = photo(root / "b.jpg", seed=2)
    plan = OrganizePlan(root, [PlannedGroup("funko_flash", [a], "Funko", 1, 0.9, "igual")], [(b, "dudosa")])
    data = plan_to_dict(plan, root)
    assert data["groups"][0]["files"] == ["a.jpg"]
    back = plan_from_dict(data, root)
    assert back.groups[0].files == [a] and back.to_review[0][0] == b and back.source == root
    evil = {"groups": [{"folder": "../afuera", "files": ["../../etc/passwd", "a.jpg"], "description": "", "quantity": 1,
                        "confidence": 1, "reasoning": ""}], "to_review": [["../x.jpg", "r"]]}
    hacked = plan_from_dict(evil, root)
    assert hacked.groups == [] and hacked.to_review == []
    (root / "a.jpg").unlink()
    assert plan_from_dict(data, root).groups == []  # la foto ya no está: se saltea


def test_web_notices_and_organize_flow(sessions, root):  # noqa: F811
    from meli.orchestrator.jobs import JobQueue
    from meli.web.app import create_app
    from test_web_panel import FakeWorkflow, settings_for

    a = photo(root / "a.jpg")
    detector(sessions, root).run()
    applied = []

    class FakeOrganizer:
        def apply(self, plan):
            applied.append(plan)
            return [SimpleNamespace()]

    plan = plan_to_dict(OrganizePlan(root, [PlannedGroup("funko", [a], "Funko Flash", 1, 0.9, "")]), root)
    queue = JobQueue(sessions, {"ordenar": lambda pid, params, progress: (["Plan listo."], plan),
                                "detectar": lambda pid, params, progress: ["ok"]})
    services = SimpleNamespace(sessions=sessions, settings=settings_for(root))
    app = create_app(services, login_secret="k", queue_factory=lambda s, w: queue, organizer_factory=lambda s: FakeOrganizer(),
                     workflow_factory=lambda s: FakeWorkflow(), listing_factory=lambda s: SimpleNamespace(origin=""),
                     fee_factory=lambda s: None, catalog_factory=lambda s: None, monitor_factory=lambda s: None)
    with TestClient(app) as web:
        home = web.get("/", params={"k": "k"}).text
        csrf = re.search(r'name="csrf" value="([0-9a-f]+)"', home).group(1)
        assert "Novedades" in home and "Ordenar 1 foto(s) sueltas" in home
        assert web.get("/suelta/a.jpg").status_code == 200 and web.get("/suelta/..%2Finfo.txt").status_code == 404
        confirm = web.post("/tareas/ordenar", data={"csrf": csrf})
        assert "Confirmar y lanzar" in confirm.text  # cuesta IA: pide confirmación
        web.post("/tareas/ordenar", data={"csrf": csrf, "confirm": "1"})
        job_id = queue.run_next()
        page = web.get(f"/ordenar/{job_id}").text
        assert "Funko Flash" in page and "/suelta/a.jpg" in page and "Todavía no se movió nada" in page
        done = web.post(f"/ordenar/{job_id}/aplicar", data={"csrf": csrf})
        assert "1 foto(s) movidas" in done.text and applied[0].groups[0].folder == "funko"
        assert web.post(f"/ordenar/{job_id}/aplicar", data={"csrf": csrf}).status_code == 404  # una sola vez
        web.post("/novedades/visto", data={"csrf": csrf})
        with sessions() as s:
            assert s.query(Notification).filter_by(seen=False).count() == 0
        web.post("/tareas/detectar", data={"csrf": csrf})
        assert queue.run_next() is not None


def test_loose_photos_ignore_folders_and_hidden(tmp_path):
    photo(tmp_path / "x.jpg")
    photo(tmp_path / "carpeta" / "y.jpg")
    (tmp_path / ".oculta.jpg").write_bytes(b"x")
    (tmp_path / "notas.txt").write_text("hola")
    assert [p.name for p in loose_photos(tmp_path)] == ["x.jpg"]


def test_organize_plan_applies_with_a_relative_products_folder(tmp_path, monkeypatch):
    """Con la carpeta configurada como ruta relativa ("productos"), aplicar el plan guardado funciona."""
    from meli.ingest.organizer import PhotoOrganizer

    monkeypatch.chdir(tmp_path)
    root = Path("productos")
    a = photo(root / "a.jpg")
    data = plan_to_dict(OrganizePlan(root, [PlannedGroup("taza", [a], "Taza", 1, 0.9, "")]), root)
    organizer = PhotoOrganizer.__new__(PhotoOrganizer)
    organizer._root = root
    moves = organizer.apply(plan_from_dict(data, root))
    assert len(moves) == 1 and (root / "taza" / "a.jpg").exists()
