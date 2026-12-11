"""Arma la carpeta de la demo (data/demo/) y la app web con las APIs simuladas.

Nunca toca la configuración real: settings propios (sin .env), base y fotos dentro de data/demo/,
una cuenta de Mercado Libre simulada ya vinculada y Claude simulado.
"""

import os
import random
import shutil
from datetime import UTC, datetime, timedelta
from pathlib import Path

import httpx
from PIL import Image, ImageDraw, ImageFont

from meli import services as services_module
from meli.config import Settings
from meli.demo import fake_claude
from meli.demo.fake_meli import FUNKO_GTIN, USER_ID, FakeMarket
from meli.meli_api.crypto import TokenCipher
from meli.meli_api.oauth import TokenSet

DEMO_DIR = Path("data/demo")
BANNER = ("DEMO: Mercado Libre y Claude están simulados. Nada se publica de verdad y no se gasta nada; "
          "los costos que ves son de ejemplo.")


def _photo(path: Path, title: str, subtitle: str, color: tuple[int, int, int]) -> None:
    # Bloques al azar distintos en cada foto: el detector de fotos parecidas no las confunde entre sí
    rng = random.Random(path.as_posix())
    img = Image.new("RGB", (1400, 1400), color)
    draw = ImageDraw.Draw(img)
    for _ in range(26):
        x, y, w, h = rng.randint(0, 1300), rng.randint(0, 1300), rng.randint(60, 420), rng.randint(60, 420)
        shade = rng.choice((-50, -25, 30, 60))
        draw.rectangle([x, y, x + w, y + h], fill=tuple(max(0, min(255, c + shade)) for c in color))
    top = rng.randint(200, 760)
    big, small = ImageFont.load_default(size=110), ImageFont.load_default(size=56)
    draw.rounded_rectangle([140, top, 1260, top + 460], radius=40, fill=(255, 255, 255))
    draw.text((700, top + 170), title, font=big, fill=(30, 30, 30), anchor="mm")
    draw.text((700, top + 320), subtitle, font=small, fill=(90, 90, 90), anchor="mm")
    path.parent.mkdir(parents=True, exist_ok=True)
    img.save(path, quality=90)


def _barcode_photo(path: Path) -> None:
    import zxingcpp

    code = zxingcpp.write_barcode_to_image(zxingcpp.create_barcode(FUNKO_GTIN, zxingcpp.BarcodeFormat.EAN13), scale=6)
    code = code if isinstance(code, Image.Image) else Image.fromarray(code)
    img = Image.new("RGB", (1400, 1400), (250, 250, 245))
    img.paste(code.convert("RGB"), ((1400 - code.width) // 2, (1400 - code.height) // 2))
    img.save(path, quality=95)


def seed(root: Path) -> None:
    """Fotos de ejemplo: tres productos en carpetas y dos fotos sueltas para el orden automático."""
    _photo(root / "funko_batman_01" / "frente.jpg", "FUNKO POP", "Batman #01 · DC (demo)", (40, 60, 120))
    _barcode_photo(root / "funko_batman_01" / "codigo.jpg")
    (root / "funko_batman_01" / "info.txt").write_text("notas: demo-funko\n", encoding="utf-8")
    _photo(root / "auriculares_sony" / "frente.jpg", "SONY", "WH-1000XM5 · negro (demo)", (25, 25, 30))
    _photo(root / "auriculares_sony" / "costado.jpg", "SONY", "vincha con una marca leve", (45, 45, 50))
    (root / "auriculares_sony" / "info.txt").write_text("estado: usado\nnotas: demo-sony\n", encoding="utf-8")
    _photo(root / "mesa_de_luz_pino" / "frente.jpg", "MESA DE LUZ", "pino con un cajon (demo)", (150, 110, 70))
    (root / "mesa_de_luz_pino" / "info.txt").write_text("notas: demo-mesa\n", encoding="utf-8")
    _photo(root / "taza_1.jpg", "TAZA", "ceramica artesanal (demo)", (170, 60, 60))
    _photo(root / "taza_2.jpg", "TAZA", "otra vista (demo)", (150, 55, 55))
    old = datetime.now().timestamp() - 3600  # ya terminaron de copiarse
    for f in root.rglob("*"):
        if f.is_file():
            os.utime(f, (old, old))


PUBLIC_BANNER = ("DEMO PÚBLICA: Mercado Libre y Claude están simulados con datos de ejemplo. Nada se publica de verdad "
                 "y no se gasta nada. Es compartida: otras personas pueden estar probándola a la vez. PIN: 123456.")
RESET_LINK = ' <a href="/demo/reiniciar">Reiniciar la demo</a>'


def build(reset: bool = False, base: Path = DEMO_DIR, public: bool = False):
    """Devuelve (app, link secreto, settings, mercado simulado) de la demo, lista para uvicorn.

    public=True (deploy en la nube): siempre arranca de cero y avisa que la demo es compartida.
    Solo arma servicios simulados: no lee .env ni tiene credenciales reales, así que no hay forma de
    llegar a una cuenta de Mercado Libre ni de gastar en Claude.
    """
    from meli.db.session import init_db
    from meli.meli_api.tokens import TokenStore
    from meli.services import build_services
    from meli.web import pages
    from meli.web.app import create_app
    from meli.web.auth import PanelAuth

    if (reset or public) and base.exists():
        shutil.rmtree(base)
    first_time = not base.exists()
    base.mkdir(parents=True, exist_ok=True)
    key_file = base / "clave.txt"
    if not key_file.exists():
        key_file.write_text(TokenCipher.generate_key())
    settings = Settings(
        _env_file=None, meli_client_id="demo", meli_client_secret="demo", meli_redirect_uri="https://demo.invalid/callback",
        token_encryption_key=key_file.read_text().strip(), anthropic_api_key="demo",
        database_url=f"sqlite:///{base}/demo.db", products_dir=base / "productos",
        token_lock_path=base / "tokens.lock", drive_manifest_path=base / "drive.json",
        http_max_retries=0, monitor_interval_minutes=0, detect_interval_minutes=0,
    )
    if first_time:
        seed(settings.products_dir)
    market = FakeMarket()
    services_module.ANTHROPIC_CLIENT_OVERRIDE = fake_claude.client
    services = build_services(settings, http=httpx.Client(transport=httpx.MockTransport(market.handler)))
    init_db(services.engine)
    def demo_user() -> None:
        TokenStore(services.sessions, TokenCipher(settings.token_encryption_key.get_secret_value())).save(TokenSet(
            access_token="APP_USR-demo", refresh_token="TG-demo", expires_at=datetime.now(UTC) + timedelta(days=3650),
            user_id=USER_ID, scope="offline_access read write"))
        PanelAuth(services.sessions).set_pin("123456")

    if services.tokens.current() is None:
        demo_user()
    else:
        PanelAuth(services.sessions).set_pin("123456")

    def reset_demo() -> str | None:
        """Todo al principio: base vacía, fotos de ejemplo y Mercado Libre simulado sin publicaciones nuevas."""
        from sqlalchemy import select

        from meli.db.models import Base, Job, JobStatus

        with services.sessions() as session:
            busy = session.scalars(select(Job).where(Job.status.in_([JobStatus.RUNNING, JobStatus.PENDING]))).first()
        if busy is not None:
            return "Hay una tarea corriendo: esperá a que termine (mirala en Tareas) y volvé a intentar."
        # Se conservan las sesiones del panel y el PIN: quien la reinicia sigue adentro
        keep = {"web_sessions", "web_settings"}
        Base.metadata.drop_all(services.engine, tables=[t for t in Base.metadata.sorted_tables if t.name not in keep])
        init_db(services.engine)
        shutil.rmtree(settings.products_dir, ignore_errors=True)
        seed(settings.products_dir)
        market.__init__()
        demo_user()
        return None

    pages.BANNER = PUBLIC_BANNER if public else BANNER
    pages.BANNER_EXTRA = RESET_LINK
    secret = "demo"
    app = create_app(services, login_secret=secret, start_worker=True, demo_reset=reset_demo)
    return app, secret, settings, market
