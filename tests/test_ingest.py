import os

import pytest
from sqlalchemy import select

from helpers import make_photo
from meli.db.models import Product, ProductStatus
from meli.db.session import init_db, make_engine, make_session_factory
from meli.ingest.images import (
    ISSUE_BLURRY,
    ISSUE_DUPLICATE,
    ISSUE_LOW_RES,
    ISSUE_TOO_SMALL,
    ISSUE_UNREADABLE,
    inspect_image,
    prepare_for_vision,
)
from meli.ingest.notes import NotesError, parse_notes
from meli.ingest.scanner import FolderScanner

BLUR_THRESHOLD = 30.0


# --- calidad de imagen -----------------------------------------------------
def test_sharp_photo_has_no_issues(tmp_path):
    report = inspect_image(make_photo(tmp_path / "a.jpg"), BLUR_THRESHOLD)
    assert report.issues == []
    assert report.usable
    assert (report.width, report.height) == (1600, 1200)


def test_blurry_photo_is_flagged_but_usable(tmp_path):
    report = inspect_image(make_photo(tmp_path / "a.jpg", blur=12), BLUR_THRESHOLD)
    assert ISSUE_BLURRY in report.issues
    assert report.usable


def test_photo_under_500px_is_not_usable(tmp_path):
    report = inspect_image(make_photo(tmp_path / "a.jpg", size=(800, 400)), BLUR_THRESHOLD)
    assert ISSUE_TOO_SMALL in report.issues
    assert not report.usable


def test_photo_under_1200px_is_usable_with_warning(tmp_path):
    report = inspect_image(make_photo(tmp_path / "a.jpg", size=(1000, 900)), BLUR_THRESHOLD)
    assert report.issues == [ISSUE_LOW_RES]
    assert report.usable


def test_corrupt_file_is_not_usable(tmp_path):
    path = tmp_path / "roto.jpg"
    path.write_bytes(b"esto no es una imagen")
    report = inspect_image(path, BLUR_THRESHOLD)
    assert report.issues == [ISSUE_UNREADABLE]
    assert not report.usable


def test_prepare_for_vision_resizes_and_converts_to_jpeg(tmp_path):
    prepared = prepare_for_vision(make_photo(tmp_path / "a.png", size=(4000, 3000)))
    assert prepared.media_type == "image/jpeg"
    import base64
    import io

    from PIL import Image

    with Image.open(io.BytesIO(base64.b64decode(prepared.data_b64))) as img:
        assert max(img.size) == 1568


# --- info.txt -------------------------------------------------------------
def test_parse_notes_recognizes_condition_and_quantity():
    notes = parse_notes("Estado: Usado\ncantidad: 2\nNotas: rayón chico en la tapa\n# comentario")
    assert notes["condition"] == "used"
    assert notes["quantity"] == 2
    assert notes["extra"] == {"Notas": "rayón chico en la tapa"}


@pytest.mark.parametrize("value,expected", [("nuevo", "new"), ("REACONDICIONADO", "refurbished"), ("sellado", "new"), ("Caja Abierta", "open_box")])
def test_parse_notes_condition_aliases(value, expected):
    assert parse_notes(f"estado: {value}")["condition"] == expected


def test_parse_notes_rejects_unknown_condition():
    with pytest.raises(NotesError, match="nuevo, caja abierta, usado o reacondicionado"):
        parse_notes("estado: casi nuevo")


def test_parse_notes_rejects_invalid_quantity():
    with pytest.raises(NotesError):
        parse_notes("cantidad: dos")


# --- escáner --------------------------------------------------------------
class Clock:
    def __init__(self):
        self.now = 2_000_000_000.0

    def __call__(self):
        return self.now


@pytest.fixture
def root(tmp_path):
    return tmp_path / "productos"


@pytest.fixture
def sessions(tmp_path):
    engine = make_engine(f"sqlite:///{tmp_path}/scan.db")
    init_db(engine)
    return make_session_factory(engine)


@pytest.fixture
def clock():
    return Clock()


@pytest.fixture
def scanner(sessions, root, clock):
    return FolderScanner(sessions, root, settle_seconds=10, blur_threshold=BLUR_THRESHOLD, clock=clock)


def photo(root, folder, name, seed=1, clock=None, **kwargs):
    path = make_photo(root / folder / name, seed=seed, **kwargs)
    old = (clock.now if clock else 2_000_000_000.0) - 60  # ya terminó de copiarse
    os.utime(path, (old, old))
    return path


def products(sessions):
    with sessions() as session:
        return {p.folder_path: p for p in session.scalars(select(Product))}


def test_new_folder_is_registered_as_pending(scanner, sessions, root, clock):
    photo(root, "auriculares", "frente.jpg", clock=clock)
    photo(root, "auriculares", "dorso.jpg", seed=2, clock=clock)

    summary = scanner.scan()

    assert summary.new == ["auriculares"]
    product = products(sessions)["auriculares"]
    assert product.status == ProductStatus.PENDING_ANALYSIS


def test_unchanged_folder_is_not_processed_twice(scanner, root, clock):
    photo(root, "auriculares", "frente.jpg", clock=clock)
    scanner.scan()
    summary = scanner.scan()
    assert summary.new == [] and summary.changed == []
    assert summary.unchanged == ["auriculares"]


def test_added_photo_sends_product_back_to_analysis(scanner, sessions, root, clock):
    photo(root, "auriculares", "frente.jpg", clock=clock)
    scanner.scan()
    with sessions.begin() as session:
        session.scalars(select(Product)).one().status = ProductStatus.ANALYZED

    photo(root, "auriculares", "detalle.jpg", seed=3, clock=clock)
    summary = scanner.scan()

    assert summary.changed == ["auriculares"]
    product = products(sessions)["auriculares"]
    assert product.status == ProductStatus.PENDING_ANALYSIS
    with sessions() as session:
        assert len(session.scalars(select(Product)).one().images) == 2


def test_files_still_being_copied_are_skipped(scanner, sessions, root, clock):
    make_photo(root / "auriculares" / "frente.jpg")  # mtime = ahora
    clock.now = os.path.getmtime(root / "auriculares" / "frente.jpg") + 2
    summary = scanner.scan()
    assert summary.settling == ["auriculares"]
    assert products(sessions) == {}


def test_identical_folder_is_marked_duplicate(scanner, sessions, root, clock):
    photo(root, "auriculares", "frente.jpg", clock=clock)
    scanner.scan()
    photo(root, "auriculares_copia", "frente.jpg", clock=clock)

    summary = scanner.scan()

    assert summary.duplicates == [("auriculares_copia", "auriculares")]
    assert products(sessions)["auriculares_copia"].status == ProductStatus.DUPLICATE


def test_renamed_folder_keeps_the_same_product(scanner, sessions, root, clock):
    photo(root, "producto_001", "frente.jpg", clock=clock)
    scanner.scan()
    with sessions.begin() as session:
        session.scalars(select(Product)).one().status = ProductStatus.ANALYZED
    (root / "producto_001").rename(root / "auriculares_sony")

    summary = scanner.scan()

    assert summary.moved == [("producto_001", "auriculares_sony")]
    found = products(sessions)
    assert list(found) == ["auriculares_sony"]
    assert found["auriculares_sony"].status == ProductStatus.ANALYZED  # no se re-analiza


def test_deleted_folder_is_reported(scanner, sessions, root, clock):
    photo(root, "auriculares", "frente.jpg", clock=clock)
    scanner.scan()
    for f in (root / "auriculares").iterdir():
        f.unlink()
    (root / "auriculares").rmdir()

    summary = scanner.scan()

    assert summary.missing == ["auriculares"]
    assert products(sessions)["auriculares"].status == ProductStatus.FOLDER_MISSING


def test_folder_without_valid_photos(scanner, sessions, root, clock):
    photo(root, "chico", "mini.jpg", size=(300, 300), clock=clock)
    scanner.scan()
    assert products(sessions)["chico"].status == ProductStatus.NO_IMAGES


def test_repeated_photo_inside_folder_is_flagged(scanner, sessions, root, clock):
    photo(root, "auriculares", "a.jpg", clock=clock)
    photo(root, "auriculares", "b.jpg", clock=clock)  # misma imagen
    scanner.scan()
    with sessions() as session:
        images = session.scalars(select(Product)).one().images
        assert images[1].issues == [ISSUE_DUPLICATE]
        assert not images[1].usable


def test_hidden_and_underscore_folders_and_non_images_are_ignored(scanner, sessions, root, clock):
    photo(root, "_archivados", "a.jpg", clock=clock)
    photo(root, ".oculta", "a.jpg", clock=clock)
    photo(root, "auriculares", "a.jpg", clock=clock)
    (root / "auriculares" / "factura.pdf").write_bytes(b"%PDF")
    os.utime(root / "auriculares" / "factura.pdf", (clock.now - 60, clock.now - 60))
    scanner.scan()
    found = products(sessions)
    assert list(found) == ["auriculares"]
    with sessions() as session:
        assert [i.filename for i in session.scalars(select(Product)).one().images] == ["a.jpg"]


def test_notes_are_stored_and_editing_them_does_not_reanalyze_photos(scanner, sessions, root, clock):
    photo(root, "auriculares", "a.jpg", clock=clock)
    notes = root / "auriculares" / "info.txt"
    notes.write_text("estado: usado\n")
    os.utime(notes, (clock.now - 60, clock.now - 60))
    scanner.scan()
    assert products(sessions)["auriculares"].seller_notes["condition"] == "used"

    with sessions.begin() as session:
        session.scalars(select(Product)).one().status = ProductStatus.ANALYZED
    notes.write_text("estado: nuevo\n")
    os.utime(notes, (clock.now - 30, clock.now - 30))
    summary = scanner.scan()

    assert summary.notes_updated == ["auriculares"] and summary.changed == []
    product = products(sessions)["auriculares"]
    assert product.seller_notes["condition"] == "new"
    assert product.status == ProductStatus.ANALYZED  # sin volver a pagar el análisis de fotos


def test_invalid_notes_put_product_in_error_with_clear_message(scanner, sessions, root, clock):
    photo(root, "auriculares", "a.jpg", clock=clock)
    notes = root / "auriculares" / "info.txt"
    notes.write_text("estado: impecable\n")
    os.utime(notes, (clock.now - 60, clock.now - 60))
    summary = scanner.scan()
    product = products(sessions)["auriculares"]
    assert product.status == ProductStatus.ANALYSIS_ERROR
    assert "impecable" in product.last_error
    assert summary.errors[0][0] == "auriculares"
