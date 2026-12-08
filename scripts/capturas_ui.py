"""Capturas del panel web para docs/ui/, con la demo (Mercado Libre y Claude simulados, sin datos reales ni costo).

Uso:  .venv/bin/python scripts/capturas_ui.py
Requiere el extra e2e (Playwright + Chromium): pip install -e '.[e2e]' && playwright install chromium
"""

import re
import socket
import sys
import tempfile
import threading
import time
from pathlib import Path

import uvicorn
from playwright.sync_api import sync_playwright

from meli import services
from meli.demo.setup import build

OUT = Path(__file__).resolve().parent.parent / "docs" / "ui" / "capturas"


def wait_jobs(page, base: str) -> None:
    for _ in range(80):
        page.goto(f"{base}/tareas")
        if "Corriendo" not in page.content() and "En espera" not in page.content():
            return
        time.sleep(0.5)
    raise RuntimeError("las tareas no terminaron")


def confirm(page) -> None:
    page.get_by_role("button", name=re.compile("Confirmar y lanzar|Superar el tope")).click()


def shot(page, name: str, full: bool = True) -> None:
    page.wait_for_load_state("networkidle")
    page.screenshot(path=str(OUT / f"{name}.png"), full_page=full)
    print("  ", name)


def main() -> None:
    OUT.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory() as tmp:
        app, _, _, _ = build(reset=True, base=Path(tmp) / "demo")
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            port = sock.getsockname()[1]
        server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning"))
        threading.Thread(target=server.run, daemon=True).start()
        while not server.started:
            time.sleep(0.05)
        base = f"http://127.0.0.1:{port}"
        try:
            with sync_playwright() as p:
                browser = p.chromium.launch()
                ctx = browser.new_context(viewport={"width": 1280, "height": 860}, color_scheme="light")
                page = ctx.new_page()
                page.goto(f"{base}/?k=demo")
                page.get_by_role("button", name="Buscar novedades").click()
                wait_jobs(page, base)
                page.goto(base)
                page.get_by_role("button", name=re.compile("Ordenar 2 foto")).click()
                confirm(page)
                wait_jobs(page, base)
                page.get_by_role("link", name="ver el plan →").first.click()
                page.get_by_role("button", name="Mover las fotos así").click()
                page.goto(base)
                page.get_by_role("button", name="Procesar fotos nuevas").click()
                shot(page, "02-confirmar-costo", full=False)
                confirm(page)
                wait_jobs(page, base)
                page.goto(base)
                shot(page, "01-productos")

                # Completar datos de la mesa de luz
                page.get_by_role("link", name="Completar datos").first.click()
                shot(page, "03-completar-datos")
                page.locator('select[name="q:estado"]').select_option("usado")
                for name, value in (("q:Altura", "55 cm"), ("q:material", "pino")):
                    field = page.locator(f'[name="{name}"]')
                    if field.count() and field.first.evaluate("e => e.tagName") != "SELECT":
                        field.first.fill(value)
                if page.locator('select[name="q:Altura"]').count():
                    page.locator('input[name="o:Altura"]').fill("55 cm")
                if page.locator('select[name="q:Material"]').count():
                    page.locator('select[name="q:Material"]').select_option("Pino")
                page.get_by_role("button", name="Guardar respuestas").click()

                # Investigar: elección del modo de búsqueda
                page.goto(base)
                page.get_by_role("link", name="Investigar precio").first.click()
                page.get_by_role("button", name="Investigar precio").first.click()
                shot(page, "04-modo-de-busqueda", full=False)
                confirm(page)
                wait_jobs(page, base)
                while True:
                    page.goto(base)
                    link = page.get_by_role("link", name="Investigar precio")
                    if not link.count():
                        break
                    link.first.click()
                    page.get_by_role("button", name="Investigar precio").first.click()
                    confirm(page)
                    wait_jobs(page, base)
                page.goto(base)
                page.locator('a[href^="/producto/"]').first.click()
                shot(page, "05-producto")
                while True:
                    page.goto(base)
                    link = page.get_by_role("link", name="Preparar publicación")
                    if not link.count():
                        break
                    link.first.click()
                    page.get_by_role("button", name="Preparar publicación").first.click()
                    if page.get_by_role("button", name=re.compile("Confirmar y lanzar")).count():
                        confirm(page)
                    wait_jobs(page, base)

                page.goto(f"{base}/borradores")
                page.locator('a[href^="/publicacion/"]').first.click()
                shot(page, "06-vista-previa")
                page.locator('form[action$="/aprobar"] input[name="confirm"]').fill("publicar")
                page.get_by_role("button", name="Aprobar y publicar").click()

                page.goto(f"{base}/monitoreo")
                page.get_by_role("button", name="Sumar mis otras publicaciones").click()
                wait_jobs(page, base)
                page.goto(f"{base}/monitoreo")
                page.get_by_role("button", name="Revisar ahora").click()
                wait_jobs(page, base)
                page.goto(f"{base}/monitoreo")
                shot(page, "07-monitoreo")
                page.goto(f"{base}/dashboard?dias=30")
                shot(page, "08-dashboard")

                mobile = browser.new_context(viewport={"width": 390, "height": 844}, device_scale_factor=2,
                                             color_scheme="light", is_mobile=True)
                mobile.add_cookies(ctx.cookies())
                m = mobile.new_page()
                m.goto(base)
                shot(m, "09-celular", full=False)
                dark = browser.new_context(viewport={"width": 1280, "height": 860}, color_scheme="dark")
                dark.add_cookies(ctx.cookies())
                d = dark.new_page()
                d.goto(f"{base}/dashboard?dias=30")
                shot(d, "10-dashboard-oscuro", full=False)
                browser.close()
        finally:
            server.should_exit = True
            services.ANTHROPIC_CLIENT_OVERRIDE = None


if __name__ == "__main__":
    sys.exit(main())
