"""Recorrido COMPLETO de la demo en un navegador real: de las fotos sueltas al dashboard. Solo con E2E=1.

Usa `meli demo` (Mercado Libre y Claude simulados) en una carpeta temporal: corre todo el código real
del proyecto desde la web, como lo usaría una persona, y falla ante cualquier error 500 o de consola.
"""

import os
import re
import socket
import threading
import time

import pytest

pytestmark = [pytest.mark.e2e,
              pytest.mark.skipif(os.environ.get("E2E") != "1", reason="recorrido en navegador: correlo con E2E=1")]


@pytest.fixture
def demo_url(tmp_path):
    import uvicorn

    from meli import services
    from meli.demo.setup import build

    app, _, _, _ = build(reset=True, base=tmp_path / "demo")
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning"))
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    while not server.started:
        time.sleep(0.05)
    yield f"http://127.0.0.1:{port}"
    server.should_exit = True
    thread.join(timeout=10)
    services.ANTHROPIC_CLIENT_OVERRIDE = None


def wait_jobs(page, base: str, timeout: int = 40) -> None:
    for _ in range(timeout * 2):
        page.goto(f"{base}/tareas")
        html = page.content()
        if "Corriendo" not in html and "En espera" not in html:
            return
        time.sleep(0.5)
    raise AssertionError("las tareas no terminaron")


def confirm(page) -> None:
    page.get_by_role("button", name=re.compile("Confirmar y lanzar|Superar el tope")).click()


def launch_from_card(page, base: str, card_button: str) -> bool:
    page.goto(base)
    link = page.get_by_role("link", name=card_button)
    if not link.count():
        return False
    link.first.click()
    page.get_by_role("button", name=card_button).first.click()
    if page.get_by_role("button", name=re.compile("Confirmar y lanzar|Superar")).count():
        confirm(page)
    wait_jobs(page, base)
    return True


def test_full_demo_flow_from_loose_photos_to_dashboard(demo_url):
    from playwright.sync_api import expect, sync_playwright

    base, errors = demo_url, []
    with sync_playwright() as p:
        browser = p.chromium.launch()
        page = browser.new_context(viewport={"width": 1280, "height": 900}).new_page()
        page.on("console", lambda m: errors.append(m.text) if m.type == "error" else None)
        page.on("response", lambda r: errors.append(f"{r.status} {r.url}") if r.status >= 500 else None)

        # 1. Detección: novedades de fotos sueltas y carpetas nuevas
        page.goto(f"{base}/?k=demo")
        page.get_by_role("button", name="Buscar novedades").click()
        wait_jobs(page, base)
        page.goto(base)
        expect(page.get_by_role("heading", name="Novedades")).to_be_visible()

        # 2. Ordenar fotos sueltas: costo, plan con miniaturas, aplicar
        page.get_by_role("button", name=re.compile("Ordenar 2 foto")).click()
        confirm(page)
        wait_jobs(page, base)
        page.get_by_role("link", name="ver el plan →").first.click()
        expect(page.get_by_text("Todavía no se movió nada")).to_be_visible()
        page.get_by_role("button", name="Mover las fotos así").click()
        expect(page.get_by_text("foto(s) movidas")).to_be_visible()

        # 3. Analizar todo lo nuevo
        page.goto(base)
        page.get_by_role("button", name="Procesar fotos nuevas").click()
        confirm(page)
        wait_jobs(page, base)

        # 4. Completar datos sin IA (mesa de luz: estado y medidas)
        page.goto(base)
        page.get_by_role("link", name="Completar datos").first.click()
        page.locator('select[name="q:estado"]').select_option("usado")
        height = page.locator('[name="q:Altura"]')
        if height.count():
            if height.first.evaluate("e => e.tagName") == "SELECT":
                page.locator('input[name="o:Altura"]').fill("55 cm")
            else:
                height.first.fill("55 cm")
        if page.locator('select[name="q:Material"]').count():
            page.locator('select[name="q:Material"]').select_option("Pino")
        if page.locator('input[name="q:material"]').count():
            page.locator('input[name="q:material"]').fill("pino")
        page.get_by_role("button", name="Guardar respuestas").click()
        expect(page.get_by_role("heading", name="Listo")).to_be_visible()

        # 5. Investigar precios y preparar publicaciones
        while launch_from_card(page, base, "Investigar precio"):
            pass
        while launch_from_card(page, base, "Preparar publicación"):
            pass

        # 6. Vista previa: comisión en vivo y publicar escribiendo "publicar"
        page.goto(f"{base}/borradores")
        page.locator('a[href^="/publicacion/"]').first.click()
        expect(page.locator("#fees")).to_contain_text("Clásica")
        page.locator('input[name="price"]').fill("455000")
        expect(page.locator("#fees")).to_contain_text("$ 70.525")  # 15,5 % de 455.000, recalculado al escribir
        page.locator('form[action$="/aprobar"] input[name="confirm"]').fill("publicar")
        page.get_by_role("button", name="Aprobar y publicar").click()
        expect(page.get_by_role("heading", name="Publicado")).to_be_visible()
        page.goto(f"{base}/borradores")
        for href in page.locator('a[href^="/publicacion/"]').evaluate_all("els => els.map(e => e.getAttribute('href'))"):
            page.goto(base + href)
            if not page.get_by_role("button", name="Aprobar y publicar").is_disabled():
                page.locator('form[action$="/aprobar"] input[name="confirm"]').fill("publicar")
                page.get_by_role("button", name="Aprobar y publicar").click()

        # 7. Monitoreo: sumar la publicación hecha a mano, revisar, aplicar la propuesta de precio
        page.goto(f"{base}/monitoreo")
        page.get_by_role("button", name="Sumar mis otras publicaciones").click()
        wait_jobs(page, base)
        page.goto(f"{base}/monitoreo")
        page.get_by_role("button", name="Revisar ahora").click()
        wait_jobs(page, base)
        page.goto(f"{base}/monitoreo")
        expect(page.get_by_text("publicada por el sistema").first).to_be_visible()
        expect(page.get_by_text("creada a mano (adoptada)")).to_have_count(1)
        page.get_by_role("button", name="Aplicar en Mercado Libre").first.click()
        expect(page.get_by_role("heading", name=re.compile("Precio cambiado"))).to_be_visible()

        # 8. Pregunta de un comprador: sugerencia de la IA y envío
        page.goto(f"{base}/monitoreo")
        page.get_by_role("link", name=re.compile(r"pregunta\(s\) sin responder")).first.click()
        page.get_by_role("button", name=re.compile("Sugerir respuesta con IA")).first.click()
        expect(page.locator("textarea[name=text]").first).to_contain_text("Mercado Envíos")
        page.get_by_role("button", name="Enviar respuesta").first.click()

        # 9. Dashboard y costos
        page.goto(f"{base}/dashboard?dias=30")
        expect(page.get_by_text("Ventas estimadas en los últimos 30 días")).to_be_visible()
        expect(page.locator(".hrow", has_text="Publicado").locator(".hval")).not_to_have_text("0")
        page.goto(f"{base}/costos")
        browser.close()

    assert errors == []
