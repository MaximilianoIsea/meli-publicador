"""HTML del panel web: sin plantillas, todo texto variable se escapa.

Estética inspirada en Mercado Libre (decisión del 2026-11-28): barra superior amarilla, botones
azules, fondo gris claro, tarjetas blancas con sombra suave y precio grande. Inspirada, no copiada:
sin el logo, el nombre ni la tipografía de Mercado Libre, para que nunca parezca una página
oficial. Mobile first, con modo oscuro según el sistema. Sin scripts en línea (CSP: solo htmx local).
"""

from html import escape

from meli.db.models import Job, JobStatus, Listing, ListingStatus, PriceRecommendation, Product, ProductStatus
from meli.ingest.images import ISSUE_LABELS
from meli.orchestrator.jobs import KIND_LABELS
from meli.orchestrator.listing import LISTING_TYPES
from meli.catalog.matcher import MATCH_LABELS
from meli.monitor.rules import translate_alert
from meli.orchestrator.questions import BLOCKS, ProductQuestions
from meli.orchestrator.workflow import CONDITION_WORDS
from meli.pricing.engine import ars

CSS = """
:root{--yellow:#ffe600;--blue:#3483fa;--blue-d:#2968c8;--blue-soft:#eaf2ff;--blue-ink:#1f4f99;--ring:rgba(52,131,250,.3);
--bg:#ebebeb;--card:#fff;--text:#18181b;--muted:#52525b;--line:#e4e4e7;--input:#d4d4d8;--subtle:#f4f4f5;
--green:#00753a;--green-bg:#e8f7ee;--green-line:#b7e4c7;--orange:#9a3b00;--orange-bg:#fff4e5;--orange-line:#ffd8a8;
--red:#b4232f;--red-bg:#fdecee;--red-line:#f6c1c7;--chip:#f4f4f5;--radius:12px;--radius-sm:8px;
--shadow:0 1px 2px rgba(0,0,0,.05)}
@media (prefers-color-scheme:dark){:root{--bg:#18191b;--card:#232427;--text:#f4f4f5;--muted:#a1a1aa;--line:#34363a;--input:#46484d;
--subtle:#2e3034;--chip:#2e3034;--blue-soft:rgba(52,131,250,.18);--blue-ink:#9cc3fd;--green:#6ee7a8;--green-bg:rgba(0,166,80,.16);
--green-line:rgba(0,166,80,.35);--orange:#ffb37a;--orange-bg:rgba(255,119,51,.16);--orange-line:rgba(255,119,51,.35);
--red:#ff9aa5;--red-bg:rgba(242,61,79,.16);--red-line:rgba(242,61,79,.35);--shadow:none}}
*{box-sizing:border-box}body{margin:0;background:var(--bg);color:var(--text);
font:14px/1.5 Inter,-apple-system,BlinkMacSystemFont,"Segoe UI",Roboto,Helvetica,Arial,sans-serif;-webkit-font-smoothing:antialiased}
a{color:var(--blue-d)}a:hover{color:var(--blue-ink)}
header{background:var(--yellow);border-bottom:1px solid rgba(0,0,0,.08);position:sticky;top:0;z-index:3}
header nav{max-width:1200px;margin:auto;padding:10px 16px;display:flex;gap:4px 6px;flex-wrap:wrap;align-items:center}
header a{color:rgba(0,0,0,.75);text-decoration:none;font-size:14px;font-weight:500;padding:6px 10px;border-radius:6px}
header a:hover{background:rgba(0,0,0,.07);color:#18181b}header a[aria-current=page]{background:rgba(0,0,0,.08);color:#18181b;font-weight:600}
header .brand{font-weight:700;font-size:16px;margin-right:auto;color:#18181b;padding-left:0}
main{max-width:1200px;margin:auto;padding:24px 16px 48px}h1{font-size:26px;font-weight:700;letter-spacing:-.02em;margin:.1em 0 .6em}
h2{font-size:16px;font-weight:600;margin:0 0 .7em}
.card{background:var(--card);border:1px solid var(--line);border-radius:var(--radius);box-shadow:var(--shadow);padding:20px;margin-bottom:16px}
.grid{display:grid;gap:16px}@media(min-width:900px){.two{grid-template-columns:1.4fr 1fr}.cards{grid-template-columns:repeat(3,1fr)}}
@media(min-width:600px) and (max-width:899px){.cards{grid-template-columns:repeat(2,1fr)}}
.pcard{display:flex;flex-direction:column;padding:0;overflow:hidden}.pcard .cover{aspect-ratio:1/1;background:var(--subtle);
display:flex;align-items:center;justify-content:center;border-bottom:1px solid var(--line)}.pcard .cover img{width:100%;height:100%;object-fit:contain}
.pcard .body{padding:14px 16px 16px;display:flex;flex-direction:column;gap:6px;flex:1}.pcard .title{font-weight:500;color:var(--text);text-decoration:none}
.muted{color:var(--muted)}.ok{color:var(--green)}.warn{color:var(--orange)}.bad{color:var(--red)}
.chip{display:inline-block;background:var(--chip);color:var(--text);border:1px solid var(--line);border-radius:999px;padding:1px 10px;
font-size:12px;font-weight:600;margin:2px 4px 2px 0}
.chip.ok{background:var(--green-bg);color:var(--green);border-color:var(--green-line)}
.chip.warn{background:var(--orange-bg);color:var(--orange);border-color:var(--orange-line)}
.chip.bad{background:var(--red-bg);color:var(--red);border-color:var(--red-line)}
.price{font-size:30px;font-weight:600;letter-spacing:-.02em;line-height:1.15;font-variant-numeric:tabular-nums}.price small{font-size:14px;font-weight:400;color:var(--muted)}
.photos{display:flex;gap:10px;overflow-x:auto;scroll-snap-type:x mandatory}.photos img{height:260px;border-radius:var(--radius-sm);
scroll-snap-align:start;background:var(--subtle);border:1px solid var(--line)}
.thumb{width:64px;height:64px;object-fit:cover;border-radius:var(--radius-sm);border:1px solid var(--line)}
.row{display:flex;gap:12px;align-items:center;flex-wrap:wrap}.row>.grow{flex:1;min-width:0}
input,select,textarea{font:inherit;color:inherit;background:var(--card);border:1px solid var(--input);border-radius:var(--radius-sm);
padding:0 12px;height:40px;width:100%;transition:border-color .15s,box-shadow .15s}
textarea{min-height:220px;height:auto;padding:10px 12px;resize:vertical}
input[type=radio],input[type=checkbox]{width:auto;height:auto;accent-color:var(--blue)}
input:focus,select:focus,textarea:focus{outline:none;border-color:var(--blue);box-shadow:0 0 0 3px var(--ring)}
.btn,button{display:inline-flex;align-items:center;justify-content:center;gap:6px;min-height:40px;font:inherit;font-weight:600;
border:1px solid transparent;border-radius:var(--radius-sm);padding:0 16px;background:var(--blue);color:#fff;cursor:pointer;
text-decoration:none;text-align:center;transition:background .15s}.btn:hover,button:hover{background:var(--blue-d);color:#fff}
.btn:focus-visible,button:focus-visible{outline:none;box-shadow:0 0 0 3px var(--ring)}
.secondary{background:var(--card)!important;color:var(--text)!important;border-color:var(--input)!important}
.secondary:hover{background:var(--subtle)!important}
.danger{background:var(--card)!important;color:var(--red)!important;border-color:var(--red-line)!important}
.danger:hover{background:var(--red-bg)!important}
button[disabled]{background:var(--subtle)!important;color:var(--muted)!important;border-color:var(--line)!important;cursor:not-allowed}
form.inline{display:inline}label{display:block;margin:.8em 0 .35em;font-weight:500;font-size:14px}
fieldset.options{border:0;margin:0 0 12px;padding:0;display:grid;gap:10px}fieldset.options legend{font-weight:600;margin-bottom:8px}
label.option{display:flex;gap:12px;align-items:flex-start;margin:0;padding:12px 14px;border:1px solid var(--input);
border-radius:10px;font-weight:400;cursor:pointer}label.option:has(input:checked){border:2px solid var(--blue);background:var(--blue-soft);padding:11px 13px}
label.option input{margin-top:4px}
table{width:100%;border-collapse:collapse}th{color:var(--muted);font-weight:500;font-size:12px}
td,th{padding:10px 8px;border-bottom:1px solid var(--line);text-align:left;vertical-align:top;font-size:14px}tr:last-child td{border-bottom:0}
.wrap{overflow-wrap:anywhere}pre{white-space:pre-wrap;font:inherit;margin:0}
.flash{border-color:var(--blue);background:var(--blue-soft)}
.steps{counter-reset:s;list-style:none;padding:0}.steps li{counter-increment:s;margin:.6em 0;padding-left:2.4em;position:relative}
.steps li::before{content:counter(s);position:absolute;left:0;width:1.7em;height:1.7em;border-radius:50%;background:var(--blue-soft);
color:var(--blue-ink);font-weight:600;text-align:center;font-size:13px;line-height:1.7em}
.q{display:grid;gap:8px;padding:20px 0;border-top:1px solid var(--line)}.q:first-of-type{border-top:0;padding-top:8px}
.q>label{display:flex;align-items:center;flex-wrap:wrap;gap:8px;margin:0}.q>label .chip{margin:0}
.q .hint{margin:-2px 0 2px;font-size:13px;color:var(--muted)}
form .row{align-items:flex-end}.card form>p:last-child{margin-bottom:0}
.notice{background:var(--orange-bg);border-color:var(--orange-line);color:var(--orange);font-weight:500}
/* Cuadrícula de formularios: título, ayuda y campo con el mismo ritmo en todas las páginas */
.form{display:grid;gap:20px}.form+.form{margin-top:20px}
.field{display:grid;gap:8px;min-width:0}.field>label{margin:0;display:flex;align-items:center;flex-wrap:wrap;gap:8px}
.field .hint{margin:-2px 0 0;font-size:13px;color:var(--muted)}
.cols{display:grid;gap:16px;grid-template-columns:repeat(auto-fit,minmax(150px,1fr));align-items:end}
.stats.duo{grid-template-columns:repeat(2,minmax(0,1fr))}
.actions{display:flex;flex-wrap:wrap;gap:12px;align-items:center}.actions form{margin:0}
.stack{display:grid;gap:12px}.stack .btn,.stack button{width:100%}
.section{border-top:1px solid var(--line);padding-top:16px;margin-top:16px}.section>h3{font-size:14px;font-weight:600;margin:0 0 12px}
.chips{display:flex;flex-wrap:wrap;gap:6px}.chips .chip{margin:0}
.stats{display:grid;gap:12px;grid-template-columns:repeat(auto-fit,minmax(84px,1fr));margin:14px 0}
.stat{display:grid;gap:2px}.stat .k{font-size:12px;color:var(--muted)}.stat .v{font-weight:600;font-variant-numeric:tabular-nums}
details>summary{cursor:pointer;font-weight:500;padding:6px 0;list-style-position:inside}details[open]>summary{margin-bottom:12px}
.nowrap{white-space:nowrap}.meta{color:var(--muted);font-size:13px;margin:4px 0 0}
.pgrid>*,.grid>*{min-width:0}
.sr-only{position:absolute;width:1px;height:1px;overflow:hidden;clip:rect(0 0 0 0);white-space:nowrap}
.search{display:grid;grid-template-columns:minmax(0,1fr) auto;gap:12px;align-items:end}
fieldset.options{margin-top:4px}
input[type=file]{position:absolute;width:1px;height:1px;opacity:0;pointer-events:none}
.file{display:flex;flex-wrap:wrap;align-items:center;gap:12px}.file .btn{cursor:pointer}
.file input:focus-visible+.btn{box-shadow:0 0 0 3px var(--ring)}
.viz,.viz-tip{--series-1:#2a78d6;--series-2:#eb6834;--series-3:#1baf7a;--grid:#e1e0d9;--axis:#c3c2b7;--ink-2:#52514e;--ink-3:#898781;
--deemph:#b4b2ab;--surface:var(--card);margin:0 0 14px}
@media (prefers-color-scheme:dark){.viz,.viz-tip{--series-1:#3987e5;--series-2:#d95926;--series-3:#199e70;--grid:#2c2c2a;--axis:#383835;
--ink-2:#c3c2b7;--deemph:#5d5c58}}
.viz svg{width:100%;height:auto;display:block;overflow:visible}.viz .grid{stroke:var(--grid);stroke-width:1}
.viz .axis{stroke:var(--axis);stroke-width:1}.viz .tick{fill:var(--ink-3);font-size:11px;font-variant-numeric:tabular-nums}
.viz .label{fill:var(--ink-2);font-size:12px}.viz .name{fill:var(--text);font-size:13px}
.viz .line{fill:none;stroke-width:2;stroke-linejoin:round;stroke-linecap:round}.viz .line.s1,.spark .line.s1{stroke:var(--series-1)}
.viz .area.s1{fill:var(--series-1);opacity:.1}.viz .dot{stroke:var(--surface);stroke-width:2}
.viz .s1,.spark .s1{fill:var(--series-1)}.viz .s2{fill:var(--series-2)}.viz .s3{fill:var(--series-3)}
.viz .line.s1{fill:none}.spark .line.deemph{fill:none;stroke:var(--deemph);stroke-width:2;stroke-linejoin:round;stroke-linecap:round}
.spark .dot{stroke:var(--card);stroke-width:1.5}.spark{--series-1:#2a78d6;--deemph:#b4b2ab;vertical-align:middle}
@media (prefers-color-scheme:dark){.spark{--series-1:#3987e5;--deemph:#5d5c58}}
.viz .bar:hover,.viz .bar:focus,.viz .hbar:hover,.viz .hbar:focus{opacity:.82;outline:none}
.hbars{display:grid;gap:10px;margin-top:6px}.hrow{display:grid;grid-template-columns:minmax(110px,38%) 1fr;gap:10px;align-items:center;font-size:14px}
.hname{text-align:right;color:var(--text)}.htrack{display:flex;align-items:center;gap:8px;border-left:1px solid var(--axis);min-height:22px}
.hbar{display:block;height:18px;background:var(--series-1);border-radius:0 4px 4px 0;max-width:calc(100% - 40px)}
.hval{font-weight:400;color:var(--ink-2);font-variant-numeric:tabular-nums}.viz .hit{fill:transparent;outline:none}
.viz .crosshair{stroke:var(--axis);stroke-width:1}.viz .reference{stroke:var(--ink-3);stroke-width:1}
.viz .legend{display:flex;gap:14px;flex-wrap:wrap;font-size:13px;color:var(--ink-2);margin:4px 0 6px}
.viz .legend .swatch{display:inline-block;width:10px;height:10px;border-radius:2px;margin-right:6px;vertical-align:-1px}
.swatch.s1{background:var(--series-1)}.swatch.s2{background:var(--series-2)}.swatch.s3{background:var(--series-3)}
.viz-table summary{cursor:pointer;color:var(--blue);font-size:13px;margin-top:6px}.viz-table caption{text-align:left;color:var(--muted)}
.viz-tip{position:fixed;z-index:9;background:var(--card);color:var(--text);border:1px solid var(--line);border-radius:6px;
padding:6px 10px;font-size:13px;box-shadow:0 2px 8px rgba(0,0,0,.15);pointer-events:none;max-width:260px}
.viz-tip-value{font-weight:600}.viz-tip .key{display:inline-block;width:12px;height:2px;margin-right:6px;vertical-align:middle}
.viz-tip .key.s1{background:var(--series-1)}.viz-tip .key.s2{background:var(--series-2)}.viz-tip .key.s3{background:var(--series-3)}
.hero{font-size:52px;font-weight:600;line-height:1.05}.tiles{display:grid;gap:14px;grid-template-columns:repeat(2,1fr)}
@media(min-width:900px){.tiles{grid-template-columns:repeat(5,1fr)}}.tile .value{font-size:26px;font-weight:600}
.delta{font-size:13px}.delta.up{color:var(--green)}.delta.down{color:var(--red)}.filters{display:flex;gap:8px;margin-bottom:14px}
.filters a{padding:7px 14px;border-radius:6px;background:var(--card);color:var(--text);text-decoration:none;box-shadow:var(--shadow);font-size:14px}
.filters a.on{font-weight:700}.filters a.on::before{content:"✓ ";font-weight:700}
.wide-table table{min-width:640px}
@media(max-width:599px){.viz .tick{font-size:20px}.viz .label{font-size:20px}.hero{font-size:44px}}
header nav{flex-wrap:nowrap;overflow-x:auto;white-space:nowrap;scrollbar-width:none}
.pgrid{display:grid;gap:14px;grid-template-areas:"photos" "side" "main"}.pgrid>.photos-a{grid-area:photos}
.pgrid>.side{grid-area:side}.pgrid>.main{grid-area:main}
@media(min-width:900px){.pgrid{grid-template-columns:1.4fr 1fr;grid-template-areas:"photos side" "main side";align-items:start}}
@media(max-width:599px){.pcard{flex-direction:row}.pcard .cover{width:118px;min-width:118px;aspect-ratio:auto}
.pcard .body{padding:10px 12px}.pcard .price{font-size:22px}.photos img{height:210px}}
"""

STATUS = {
    ProductStatus.PENDING_ANALYSIS: ("Fotos sin analizar", "warn"),
    ProductStatus.ANALYZED: ("Analizado", ""),
    ProductStatus.IDENTIFIED: ("Identificado", ""),
    ProductStatus.PRICED: ("Con precio", "ok"),
    ProductStatus.NEEDS_REVIEW: ("Para revisar", "warn"),
    ProductStatus.ANALYSIS_ERROR: ("Error", "bad"),
    ProductStatus.NO_IMAGES: ("Sin fotos válidas", "bad"),
    ProductStatus.DUPLICATE: ("Duplicado", ""),
    ProductStatus.FOLDER_MISSING: ("Carpeta no encontrada", "bad"),
    ProductStatus.MISSING_INFO: ("Falta información", "warn"),
    ProductStatus.DRAFT: ("Borrador listo", "ok"),
    ProductStatus.PUBLISHED: ("Publicado", "ok"),
    ProductStatus.REJECTED: ("Rechazado", ""),
}
STATUS_TEXT = {
    ListingStatus.DRAFT: ("Borrador", ""),
    ListingStatus.PUBLISHING: ("Publicando: verificar", "warn"),
    ListingStatus.PUBLISHED: ("Publicado", "ok"),
    ListingStatus.REJECTED: ("Rechazado", ""),
}
JOB_STATUS = {JobStatus.PENDING: ("En espera", ""), JobStatus.RUNNING: ("Corriendo", "warn"),
              JobStatus.DONE: ("Lista", "ok"), JobStatus.ERROR: ("Error", "bad"), JobStatus.INTERRUPTED: ("Interrumpida", "bad")}


def e(value) -> str:
    return escape("" if value is None else str(value))


def chip(text: str, cls: str = "") -> str:
    return f'<span class="chip {cls}">{e(text)}</span>'


BANNER = ""  # solo en `meli demo`
BANNER_EXTRA = ""  # HTML fijo (no viene del usuario) que acompaña al aviso de la demo, ej. el link para reiniciarla


def layout(title: str, body: str, flash: str = "", nav: bool = True, scripts: tuple[str, ...] = ()) -> str:
    message = (f'<div class="card notice">{e(BANNER)}{BANNER_EXTRA}</div>' if BANNER else "") + (
        f'<div class="card flash">{flash}</div>' if flash else "")
    links = ('<a href="/">Productos</a><a href="/dashboard">Dashboard</a><a href="/agregar">Agregar</a><a href="/borradores">Borradores</a>'
             '<a href="/publicadas">Publicadas</a><a href="/monitoreo">Monitoreo</a><a href="/tareas">Tareas</a><a href="/costos">Costos</a>') if nav else ""
    return f"""<!doctype html><html lang="es"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1"><title>{e(title)} · Publicador</title>
<style>{CSS}</style><script src="/static/htmx.min.js" defer></script><script src="/static/forms.js" defer></script>{"".join(f'<script src="{e(src)}" defer></script>' for src in scripts)}</head><body>
<header><nav><a class="brand" href="/">Publicador</a>{links}</nav></header><main>{message}{body}</main></body></html>"""


def hidden(csrf: str, **extra) -> str:
    fields = "".join(f'<input type="hidden" name="{e(k)}" value="{e(v)}">' for k, v in extra.items())
    return f'<input type="hidden" name="csrf" value="{e(csrf)}">{fields}'


def product_name(product: Product) -> str:
    """Tipo + marca + modelo, sin repetir palabras (ej. "Figura de vinilo Funko The Flash")."""
    words: list[str] = []
    for part in (product.detected_product, product.brand, product.model):
        for word in (part or "").split():
            if word.lower() not in {w.lower() for w in words}:
                words.append(word)
    return " ".join(words) or product.folder_path


def cover_url(product: Product) -> str | None:
    usable = sorted((i for i in product.images if i.usable), key=lambda i: (bool(i.barcode), i.filename))
    return f"/foto/{product.id}/{e(usable[0].filename)}" if usable else None


# --- acceso ------------------------------------------------------------------
def login(has_pin: bool, error: str = "") -> str:
    if not has_pin:
        body = """<div class="card"><h1>Entrar</h1><p>Entrá con el link que imprime <code>./meli serve</code>.</p>
<p class="muted">Para entrar desde el celular sin el link, configurá un PIN en la computadora: <code>./meli web pin</code>.</p></div>"""
    else:
        warn = f'<p class="bad">{e(error)}</p>' if error else ""
        body = f"""<div class="card" style="max-width:420px;margin:8vh auto"><h1>Entrar</h1>{warn}
<form method="post" action="/entrar"><label>PIN</label><input name="pin" inputmode="numeric" autocomplete="current-password" autofocus>
<p><button style="width:100%">Entrar</button></p></form>
<p class="muted">La sesión dura 30 días en este dispositivo.</p></div>"""
    return layout("Entrar", body, nav=False)


# --- productos ---------------------------------------------------------------
def guide() -> str:
    return """<div class="card"><h2>Primeros pasos</h2><ol class="steps">
<li>Cargá fotos: <a href="/agregar">desde el celular</a>, en la carpeta <code>productos/</code> o en tu carpeta de Google Drive.
<strong>Incluí una foto del código de barras</strong>: con él el producto se identifica exacto y el precio sale gratis del catálogo.</li>
<li>Tocá <strong>Procesar fotos nuevas</strong>: se analizan con IA (te muestra el costo antes).</li>
<li>Respondé lo que falte en cada producto (estado, medidas...).</li>
<li>Investigá el precio y prepará la publicación.</li>
<li>Revisala y publicala.</li></ol></div>"""


def notices_box(notices: list, monitor_alerts: int, loose: int, csrf: str) -> str:
    def text(n) -> str:
        return f'<a href="{e(n.link)}">{e(n.message)}</a>' if n.link else e(n.message)

    items = "".join(f'<li>{text(n)} <span class="muted">{e(n.created_at.strftime("%d/%m %H:%M"))}</span></li>'
                    for n in notices)
    monitor = (f'<li><a href="/monitoreo">{monitor_alerts} alerta(s) de tus publicaciones →</a></li>' if monitor_alerts else "")
    organize = (f'<form method="post" action="/tareas/ordenar">{hidden(csrf)}<button>Ordenar {loose} foto(s) sueltas</button></form>'
                if loose else "")
    if not (items or monitor or organize):
        return ""
    seen = (f'<form method="post" action="/novedades/visto">{hidden(csrf)}<button class="secondary">Marcar como vistas</button></form>'
            if items else "")
    return f'<div class="card flash"><h2>Novedades</h2><ul>{items}{monitor}</ul><div class="row">{organize}{seen}</div></div>'


def organize_plan(job_id: int, plan: dict, csrf: str) -> str:
    groups = []
    for g in plan.get("groups", []):
        thumbs = "".join(f'<img class="thumb" src="/suelta/{e(f)}" alt="{e(f)}" loading="lazy">' for f in g["files"])
        target = (f"sumar al producto #{g['existing_product_id']} ({e(g['folder'])})" if g.get("existing_product_id")
                  else f"carpeta nueva {e(g['folder'])}/")
        units = f" · {g['quantity']} unidades" if g["quantity"] > 1 else ""
        groups.append(f'<div class="card"><strong>{target}</strong><div class="muted">{e(g["description"])}{units}</div>'
                      f'<div class="row" style="margin-top:8px">{thumbs}</div></div>')
    review = "".join(f'<li><img class="thumb" src="/suelta/{e(f)}" alt=""> {e(f)}: {e(r)}</li>' for f, r in plan.get("to_review", []))
    review_box = f'<div class="card"><h2>Para que las ubiques vos (van a _revisar/)</h2><ul>{review}</ul></div>' if review else ""
    return f"""<h1>Plan para ordenar las fotos</h1><p class="muted">Todavía no se movió nada.</p>{"".join(groups)}{review_box}
<div class="row"><form method="post" action="/ordenar/{job_id}/aplicar">{hidden(csrf)}<button>Mover las fotos así</button></form>
<a class="btn secondary" href="/">No, dejarlas como están</a></div>"""


def home(cards: list[dict], csrf: str, drive_ready: bool, spend_line: str, notices_html: str = "") -> str:
    actions = f"""{notices_html}<div class="card row"><form method="post" action="/tareas/procesar">{hidden(csrf)}<button>Procesar fotos nuevas</button></form>
<form method="post" action="/tareas/detectar">{hidden(csrf)}<button class="secondary">Buscar novedades</button></form>
{f'<form method="post" action="/tareas/drive">{hidden(csrf)}<button class="secondary">Bajar de Google Drive</button></form>' if drive_ready else ""}
<a class="btn secondary" href="/agregar">Agregar producto</a><span class="muted grow" style="text-align:right">{e(spend_line)}</span></div>"""
    if not cards:
        return "<h1>Productos</h1>" + actions + guide()
    items = []
    for c in cards:
        p: Product = c["product"]
        label, cls = STATUS.get(p.status, (p.status, ""))
        cover = c["cover"]
        img = f'<img src="{cover}" alt="" loading="lazy">' if cover else '<span class="muted">Sin fotos</span>'
        price = f'<div class="price">{e(ars(c["price"]))}</div>' if c.get("price") else ""
        items.append(f"""<div class="card pcard"><a class="cover" href="/producto/{p.id}">{img}</a><div class="body">
{price}<a class="title wrap" href="/producto/{p.id}">{e(product_name(p))}</a>
<div>{chip(label, cls)}{chip("#" + str(p.id))}</div><div class="muted">{e(c["next"])}</div>
<a class="btn {"" if c["primary"] else "secondary"}" href="{e(c["href"])}">{e(c["cta"])}</a></div></div>""")
    return f'<h1>Productos</h1>{actions}<div class="grid cards">{"".join(items)}</div>'


def cap(text) -> str:
    """Mayúscula inicial para lo que se muestra (las opciones guardan su valor original)."""
    text = "" if text is None else str(text)
    return text[:1].upper() + text[1:]


LEVEL_CHIPS = {"BLOQUEA": ("Bloquea", "bad"), "MEJORA": ("Mejora", "warn"), "PUBLICAR": ("Para publicar", ""),
               "OPCIONAL": ("Opcional", "")}


def question_field(q, index: int) -> str:
    name = f"q:{q.key}"
    fid = f"q{index}"
    hint = f'<p class="hint" id="{fid}-h">{e(q.help)}</p>' if q.help else ""
    described = f' aria-describedby="{fid}-h"' if q.help else ""
    text, level = LEVEL_CHIPS.get(q.level, (cap(q.level.lower()), ""))
    head = f'<label for="{fid}">{e(cap(q.label))} {chip(text, level)}</label>'
    if q.kind == "photo":
        return (f'<div class="q">{head}{hint}<input id="{fid}" name="q:código de barras" inputmode="numeric"{described} '
                'placeholder="O escribí los números del código (sin volver a analizar las fotos)"></div>')
    if q.options:
        opts = "".join(f'<option value="{e(o)}" {"selected" if o == q.suggestion else ""}>{e(cap(o))}</option>' for o in q.options)
        other = (f'<input name="o:{e(q.key)}" placeholder="U otro valor (escribilo acá)" aria-label="{e(cap(q.label))}: otro valor">'
                 if q.allow_other else "")
        return (f'<div class="q">{head}{hint}<select id="{fid}" name="{e(name)}"{described}>'
                f'<option value="">Elegí una opción</option>{opts}</select>{other}</div>')
    kind = 'inputmode="decimal"' if q.kind in ("amount",) else ""
    return f'<div class="q">{head}{hint}<input id="{fid}" name="{e(name)}" {kind}{described} value="{e(q.suggestion or "")}"></div>'


def product_page(product: Product, ident, rec: PriceRecommendation | None, listing: Listing | None,
                 questions: ProductQuestions | None, actions: list[tuple[str, str, bool]], csrf: str) -> str:
    label, cls = STATUS.get(product.status, (product.status, ""))
    photos = "".join(f'<img src="/foto/{product.id}/{e(i.filename)}" alt="{e(i.filename)}" loading="lazy">'
                     for i in product.images if i.usable)
    photos = photos or '<p class="muted">Sin fotos válidas.</p>'
    issues = "".join(f"<li>Foto {n}: {e(', '.join(ISSUE_LABELS.get(x, x) for x in i.issues))}</li>"
                     for n, i in enumerate(product.images, 1) if i.issues)
    data = "".join(f"<tr><td>{e(k)}</td><td class=\"wrap\">{e(v)}</td></tr>" for k, v in (
        ("Producto", product.detected_product), ("Marca", product.brand), ("Modelo", product.model),
        ("Estado", product.condition and cap(CONDITION_WORDS.get(product.condition, product.condition))),
        ("Categoría", ident and " > ".join(ident.category_path or [])),
        ("Catálogo", ident and (ident.catalog_product_name if ident.catalog_product_id
                                else MATCH_LABELS.get(ident.match_level, cap(ident.match_level)))),
    ) if v)
    reasons = "".join(f'<li class="warn">{e(r)}</li>' for r in product.review_reasons or [])
    form = ""
    if questions and questions.questions:
        blocking = any(q.level == BLOCKS for q in questions.questions)
        fields = "".join(question_field(q, i) for i, q in enumerate(questions.questions))
        form = f"""<div class="card"><h2>Lo que falta {chip("Bloquea el precio", "bad") if blocking else ""}</h2>
<form method="post" action="/producto/{product.id}/respuestas">{hidden(csrf)}{fields}
<div class="actions" style="margin-top:8px"><button>Guardar respuestas</button>
<span class="meta" style="margin:0">Se guarda en info.txt y se recalcula sin IA.</span></div></form></div>"""
    price = ""
    if rec and rec.recommended_price:
        conf = {"alta": "ok", "media": "warn", "baja": "bad"}.get(rec.confidence or "", "")
        price = (f'<div class="price nowrap">{e(ars(rec.recommended_price))}</div><p class="meta">Precio recomendado</p>'
                 + (f'<div class="chips" style="margin:10px 0">{chip("Precisión " + rec.confidence, conf)}</div>' if rec.confidence else "")
                 + '<div class="stats" style="margin:12px 0 0">' + "".join(
                     _stat(s["label"], ars(s["price"])) for s in (rec.strategies or {}).values()) + "</div>")
    buttons = "".join(
        (f'<a class="btn {"" if primary else "secondary"}" href="{e(target)}">{e(text)}</a>' if target.startswith("/")
         else f'<form method="post" action="/producto/{product.id}/tarea">{hidden(csrf, kind=target)}'
              f'<button class="{"" if primary else "secondary"}">{e(text)}</button></form>')
        for text, target, primary in actions)
    buttons = f'<div class="stack" style="margin-top:16px">{buttons}</div>' if buttons else ""
    listing_box = (f'<p style="margin:16px 0 0"><a href="/publicacion/{listing.id}">Ver la publicación ({e(STATUS_TEXT.get(listing.status, (listing.status,))[0])}) →</a></p>'
                   if listing else "")
    error = f'<div class="card bad">{e(product.last_error)}</div>' if product.last_error else ""
    how = ""
    if rec is not None:
        steps = "".join(f"<li>{e(step)}</li>" for step in rec.steps or [])
        sources = "".join(
            f'<tr><td class="{"ok" if src.used else "muted"}">{"✓" if src.used else "✗"}</td><td class="wrap">'
            + (f'<a href="{e(src.url)}" target="_blank" rel="noreferrer noopener">{e(src.source)}</a>' if src.url else e(src.source))
            + (" " + chip("Tienda oficial de la marca", "ok") if src.brand_store else "")
            + f'<div class="muted">{e(src.product_title or "")}</div>'
            + (f'<div class="muted">Descartado: {e(src.discard_reason)}</div>' if src.discard_reason else "")
            + f'</td><td>{e(src.condition)}</td><td style="font-variant-numeric:tabular-nums">{e(src.currency)} {e(f"{src.original_price:,.0f}".replace(",", "."))}'
            + (f'<div class="muted">{e(ars(src.converted_price_ars))}</div>' if src.currency != "ARS" and src.converted_price_ars else "")
            + "</td></tr>" for src in rec.sources)
        summary = f'<p class="muted">{e(rec.summary)}</p>' if rec.summary else ""
        how = (f'<details class="card"><summary><strong>Cómo se calculó el precio</strong> '
               f'<span class="muted">({len(rec.sources)} fuente(s))</span></summary>{summary}<ul>{steps}</ul>'
               + (f'<div style="overflow-x:auto"><table><tr><th></th><th>Fuente</th><th>Estado</th><th>Precio</th></tr>{sources}</table></div>'
                  if sources else "") + "</details>")
    return f"""<h1 class="wrap">{e(product_name(product))}</h1>
<p>{chip(label, cls)}{chip("#" + str(product.id))}{chip(product.folder_path)}</p>{error}
<div class="pgrid"><div class="photos-a card"><div class="photos">{photos}</div>{f'<ul class="muted">{issues}</ul>' if issues else ""}</div>
<div class="side"><div class="card">{price or '<p class="muted">Todavía sin precio.</p>'}{buttons}{listing_box}</div></div>
<div class="main">{form}{how}<div class="card"><h2>Datos</h2><table>{data}</table>
{f'<p><a href="/producto/{product.id}/categoria">Cambiar la categoría de Mercado Libre</a>{" (elegida por vos)" if product.category_override else ""}</p>' if ident else ""}{f'<ul>{reasons}</ul>' if reasons else ""}</div></div></div>"""


def research_modes(modes: list[tuple[str, str, str, float, bool]]) -> str:
    """Elección del modo de búsqueda: intensa (más precisa) o económica (más barata), con su costo."""
    options = "".join(
        f'<label class="option"><input type="radio" name="modo" value="{e(key)}"{" checked" if checked else ""}>'
        f'<span><strong>{e(label)}</strong> <span class="chip">≈ US$ {cost:.2f}</span><br>'
        f'<span class="muted">{e(desc)}</span></span></label>'
        for key, label, desc, cost, checked in modes)
    return (f'<fieldset class="options"><legend>Búsqueda</legend>{options}</fieldset>'
            '<p class="muted">Con la foto del código de barras, si el producto está en el catálogo, la búsqueda suele ser gratis.</p>')


def confirm_task(product_label: str, task_label: str, estimate: float, budget_message: str, over: bool,
                 action: str, fields: dict, csrf: str, back: str = "/",
                 modes: list[tuple[str, str, str, float, bool]] | None = None) -> str:
    cost = "gratis (reusa lo ya hecho o el precio ganador del catálogo)" if estimate <= 0 else f"≈ US$ {estimate:.2f}"
    warn = f'<p class="warn">Superás el tope diario. {e(budget_message)}</p>' if over else f'<p class="muted">{e(budget_message)}</p>'
    extra = {"confirm": "1", **({"superar": "1"} if over else {}), **fields}
    # Con modos, el costo se ve en cada opción; el total depende de la elegida
    price = research_modes(modes) if modes else f'<div class="price">{e(cost)}</div>'
    return f"""<div class="card" style="max-width:600px"><h1>{e(task_label)}</h1><p>{e(product_label)}</p>
<form method="post" action="{e(action)}">{hidden(csrf, **extra)}{price}{warn}<p><button>{"Superar el tope y lanzar" if over else "Confirmar y lanzar"}</button>
<a class="btn secondary" href="{e(back)}">Cancelar</a></p></form></div>"""


def jobs_rows(jobs: list[Job]) -> str:
    rows = []
    for j in jobs:
        label, cls = JOB_STATUS.get(j.status, (j.status, ""))
        product = f'<a href="/producto/{j.product_id}">#{j.product_id}</a>' if j.product_id else ""
        if j.kind == "ordenar" and j.output:
            product = f'<a href="/ordenar/{j.id}">ver el plan →</a>'
        detail = e(j.progress) if j.status in (JobStatus.PENDING, JobStatus.RUNNING) else (
            e(j.error) if j.error else "<br>".join(e(line) for line in j.result))
        rows.append(f'<tr><td>{e(KIND_LABELS.get(j.kind, j.kind))} {product}</td><td>{chip(label, cls)}</td>'
                    f'<td class="wrap">{detail}</td><td class="muted">{"≈ US$ %.2f" % j.estimate_usd if j.estimate_usd else ""}</td></tr>')
    running = any(j.status in (JobStatus.PENDING, JobStatus.RUNNING) for j in jobs)
    poll = 'hx-get="/parcial/tareas" hx-trigger="every 2s" hx-swap="outerHTML"' if running else ""
    return (f'<div id="jobs" {poll}><table><tr><th>Tarea</th><th>Estado</th><th>Resultado</th><th></th></tr>'
            f'{"".join(rows) or "<tr><td colspan=4 class=muted>No hay tareas.</td></tr>"}</table></div>')


def jobs_page(jobs: list[Job]) -> str:
    return f'<h1>Tareas</h1><div class="card">{jobs_rows(jobs)}</div><p class="muted">Se corren de a una, en orden. Si se corta el servidor, quedan interrumpidas y no se relanzan solas.</p>'


def costs_page(today: float, month: float, total, budget: float) -> str:
    cap = f"de un tope de US$ {budget:.2f}" if budget > 0 else "(sin tope)"
    return f"""<h1>Costos de IA</h1><div class="grid cards"><div class="card"><div class="muted">Hoy</div><div class="price">US$ {today:.2f}</div>
<div class="muted">{e(cap)}</div></div><div class="card"><div class="muted">Este mes</div><div class="price">US$ {month:.2f}</div></div>
<div class="card"><div class="muted">Total</div><div class="price">US$ {total.total:.2f}</div><div class="muted">fotos {total.vision:.2f} ·
precios {total.research:.2f} ({total.searches} búsquedas) · textos {total.listing:.2f}</div></div></div>
<p class="muted">Estimación con precios de lista; la factura real está en console.anthropic.com.</p>"""


def add_product(csrf: str, error: str = "") -> str:
    warn = f'<p class="bad">{e(error)}</p>' if error else ""
    states = "".join(f'<option value="{e(w)}">{e(cap(w))}</option>' for w in CONDITION_WORDS.values())
    return f"""<h1>Agregar producto</h1><div class="card" style="max-width:640px">{warn}
<form method="post" action="/agregar" enctype="multipart/form-data" class="form">{hidden(csrf)}
<div class="field"><label for="nombre">Nombre corto <span class="muted">(opcional)</span></label>
<input id="nombre" name="nombre" placeholder="Ej. Funko Flash 213" maxlength="60"></div>
<div class="field"><span id="fotos-l" style="font-weight:500">Fotos</span>
<p class="hint">Hasta 12, de 10 MB como máximo cada una. <strong>Incluí una foto del código de barras</strong> desde el principio:
con él el producto se identifica exacto y el precio sale gratis del catálogo. Sumar fotos después obliga a volver a analizarlas.</p>
<div class="file"><input id="fotos" type="file" name="fotos" accept="image/*" capture="environment" multiple required aria-labelledby="fotos-l">
<label for="fotos" class="btn secondary" style="margin:0">Elegir fotos</label><span id="fotos-n" class="muted" aria-live="polite">Ninguna foto elegida</span></div></div>
<div class="field"><label for="estado">Estado</label><select id="estado" name="estado"><option value="">Que lo evalúe la IA</option>{states}</select></div>
<div class="actions"><button>Subir fotos</button></div></form></div>"""


# --- publicaciones (vista previa, borradores, catálogo) ----------------------
def drafts(listings: list[tuple[Listing, Product]], csrf: str) -> str:
    if not listings:
        return '<h1>Borradores</h1><div class="card">No hay borradores: prepará una publicación desde un producto con precio.</div>'
    cards, clean = [], 0
    for listing, product in listings:
        ok = not listing.blocking and not listing.warnings
        clean += ok
        cover = cover_url(product)
        img = f'<img class="thumb" src="{cover}" alt="">' if cover else ""
        box = (f'<input type="checkbox" name="ids" value="{listing.id}" style="width:auto">' if ok
               else '<span class="muted" title="tiene pendientes o avisos">—</span>')
        state = (f'<span class="bad">✗ {len(listing.blocking)}</span> ' if listing.blocking else "") + (
            f'<span class="warn">! {len(listing.warnings)}</span>' if listing.warnings else "") or '<span class="ok">✓ lista</span>'
        quality = chip(listing.quality["level"]) if listing.quality else ""
        cards.append(f"""<div class="card row">{box}{img}<div class="grow"><a href="/publicacion/{listing.id}" class="wrap">
{e(listing.name)}</a><div class="price" style="font-size:22px">{e(ars(listing.price) if listing.price else "sin precio")}</div>
<div>#{product.id} · {state} {quality}</div></div></div>""")
    batch = (f"""<div class="card"><div class="search"><div class="field">
<label for="batch-ok">Publicar las marcadas: escribí <code>publicar</code> para confirmar</label>
<input id="batch-ok" name="confirm" autocomplete="off"></div><button>Publicar</button></div>
<p class="meta" style="margin-top:12px">Solo se pueden marcar las que no tienen pendientes ni avisos.</p></div>""" if clean else "")
    return f"""<h1>Borradores</h1><form method="post" action="/borradores/aprobar">{hidden(csrf)}
{''.join(cards)}{batch}</form>"""


def _cause(message: str, names: dict[str, str]) -> str:
    """Avisos de Mercado Libre guardados antes de traducirlos: se muestran en castellano."""
    from meli.listing.causes import explain_cause

    prefix = "Mercado Libre: "
    return explain_cause(message[len(prefix):], names) if message.startswith(prefix) else message


def fee_rows(rows: list[dict]) -> str:
    return "<tr><th>Tipo</th><th>Comisión</th><th>Recibís</th></tr>" + "".join(
        f'<tr><td>{e(r["label"])}</td><td class="nowrap">{e(r["fee"])}</td><td class="nowrap"><strong>{e(r["net"])}</strong></td></tr>'
        for r in rows)


ATTRIBUTE_NAMES = {"SELLER_SKU": "SKU", "GTIN": "Código de barras", "EMPTY_GTIN_REASON": "Motivo sin código de barras",
                   "ITEM_CONDITION": "Condición del ítem"}


def preview(listing: Listing, product: Product, rec: PriceRecommendation | None, csrf: str,
            allowed_conditions: list[str], catalog_link: bool) -> str:
    text, cls = STATUS_TEXT.get(listing.status, (listing.status, ""))
    ident = product.identifications[-1] if product.identifications else None
    photos = "".join(f'<img src="/foto/{product.id}/{e(i.filename)}" alt="{e(i.filename)}" loading="lazy">'
                     for i in product.images if i.usable)
    editable = listing.status == ListingStatus.DRAFT

    def form(action: str, inner: str) -> str:
        return f'<form method="post" action="/publicacion/{listing.id}/{action}">{hidden(csrf)}{inner}</form>'

    options = "".join(
        f'<label class="option"><input type="radio" name="name" value="{e(n)}" '
        f'{"checked" if n == listing.name else ""}><span>{e(n)} <span class="muted nowrap">({len(n)} caracteres)</span></span></label>'
        for n in dict.fromkeys([listing.name, *listing.name_options])
    )
    name_box = form("editar", f"""<div class="form"><fieldset class="options"><legend class="sr-only">Nombre</legend>{options}</fieldset>
<div class="field"><label for="name-custom">U otro nombre</label><input id="name-custom" name="name_custom" maxlength="120"></div>
<div class="actions"><button class="secondary">Usar este nombre</button></div></div>""") if editable else f"<p>{e(listing.name)}</p>"

    rec_stats = ('<p class="meta" style="margin-top:12px">Precios recomendados</p><div class="stats" style="margin:6px 0 12px">'
                 + "".join(_stat(s["label"], ars(s["price"])) for s in (rec.strategies or {}).values()) + "</div>") if rec else ""
    conf_cls = {"alta": "ok", "media": "warn", "baja": "bad"}.get(rec.confidence if rec else "", "")
    confidence = f'<p>{chip("Precisión " + rec.confidence, conf_cls)}</p>' if rec and rec.confidence else ""
    types = "".join(f'<option value="{k}" {"selected" if k == listing.listing_type_id else ""}>{v}</option>' for k, v in LISTING_TYPES.items())
    fees = fee_rows([{"label": LISTING_TYPES[t] + (" (cuotas sin interés)" if t == "gold_pro" else ""),
                      "fee": ars(f["fee"]) + ("" if f["exact"] else " aprox."), "net": ars(f["net"])}
                     for t, f in (listing.fees or {}).items()])
    price_box = (form("editar", f"""<div class="form"><div class="cols">
<div class="field"><label for="price">Precio (pesos)</label><input id="price" name="price" inputmode="numeric" value="{round(listing.price or 0)}"
hx-get="/parcial/comisiones/{listing.id}" hx-trigger="input changed delay:400ms" hx-target="#fees" hx-include="this"></div>
<div class="field"><label for="quantity">Cantidad</label><input id="quantity" name="quantity" inputmode="numeric" value="{listing.quantity}"></div></div>
<div class="field"><label for="ltype">Tipo de publicación</label><select id="ltype" name="listing_type_id">{types}</select></div>
<div class="actions"><button class="secondary">Guardar y recalcular</button></div></div>""") if editable else "")

    origin = {a_id: a for a_id, a in (ident.attributes if ident else {}).items()}
    attrs = "".join(
        f'<tr><td>{e(origin.get(a["id"], {}).get("name") or ATTRIBUTE_NAMES.get(a["id"], a["id"]))}</td>'
        f'<td class="wrap">{e(origin.get(a["id"], {}).get("value") or a.get("value_name") or a.get("value_id"))}</td>'
        f'<td class="muted wrap">{e(origin.get(a["id"], {}).get("source", "publicación"))}'
        + (f' · <a href="{e(origin[a["id"]]["url"])}" rel="noreferrer noopener" target="_blank">fuente</a>' if origin.get(a["id"], {}).get("url") else "")
        + "</td></tr>" for a in listing.payload.get("attributes", [])
    )
    description = (form("editar", f'<div class="form"><textarea name="description" aria-label="Descripción">{e(listing.description)}</textarea>'
                        '<div class="actions"><button class="secondary">Guardar descripción</button></div></div>')
                   if editable else f"<pre>{e(listing.description)}</pre>")

    fixes = []
    if editable and any("no admite el estado" in b or "Falta el estado" in b for b in listing.blocking):
        buttons = "".join(f'<button name="condition" value="{c}" class="secondary">Publicar como {e(CONDITION_WORDS[c])}</button>'
                          for c in allowed_conditions)
        fixes.append(f'<form method="post" action="/producto/{product.id}/estado" class="actions section">{hidden(csrf)}{buttons}</form>')
    if editable and any("código de barras" in b for b in listing.blocking):
        fixes.append(f"""<form method="post" action="/producto/{product.id}/codigo" class="form section">{hidden(csrf)}
<div class="field"><label for="code">Código de barras (o el motivo si es usado y no tiene)</label><input id="code" name="code" inputmode="numeric"></div>
<div class="actions"><button class="secondary">Guardar</button></div></form>""")
    if catalog_link:
        fixes.append(f'<p><a href="/producto/{product.id}/catalogo">Elegir el producto del catálogo, viendo las fotos →</a></p>')
    names = {a_id: a.get("name", a_id) for a_id, a in origin.items()}
    controls = "".join(f'<li class="bad">✗ {e(_cause(b, names))}</li>' for b in listing.blocking) + "".join(
        f'<li class="warn">! {e(_cause(w, names))}</li>' for w in listing.warnings)
    if not listing.blocking:
        controls += '<li class="ok">✓ Mercado Libre validó la publicación (las fotos se validan al subirlas).</li>'
    quality = ""
    if listing.quality:
        todo = "".join(f"<li>{e(t)}</li>" for t in listing.quality["todo"])
        quality = f'<div class="card"><h2>Calidad estimada: {e(listing.quality["level"])} ({listing.quality["score"]}/100)</h2><ul>{todo}</ul></div>'

    actions = ""
    if editable:
        actions = f"""<div class="section">{form("aprobar", f'''<div class="form"><div class="field"><label for="confirm">Para publicar escribí <code>publicar</code></label>
<input id="confirm" name="confirm" autocomplete="off"></div>
{'<p class="warn" style="margin:0">Hay avisos: revisalos antes de aprobar.</p>' if listing.warnings else ""}
<div class="stack"><button {"disabled" if listing.blocking else ""}>Aprobar y publicar</button></div></div>''')}
{form("rechazar", '<div class="stack" style="margin-top:12px"><button class="danger">Rechazar</button></div>')}</div>"""
    published = (f'<div class="card"><strong class="ok">Publicada</strong> {e(listing.item_id)} '
                 f'<a href="{e(listing.permalink)}" target="_blank" rel="noreferrer noopener">ver en Mercado Libre</a></div>'
                 if listing.item_id else "")
    error = f'<div class="card bad">Último error: {e(listing.last_error)}</div>' if listing.last_error else ""
    if listing.status == ListingStatus.PUBLISHING or (listing.status == ListingStatus.PUBLISHED and not listing.description_uploaded):
        what = ("Se cortó mientras se publicaba: verificá en Mercado Libre por SKU (nunca crea otra)."
                if listing.status == ListingStatus.PUBLISHING else "La descripción no se cargó: reintentala.")
        error += (f'<div class="card warn">{e(what)}<form method="post" action="/publicacion/{listing.id}/retomar">'
                  f'{hidden(csrf)}<p><button>{"Verificar y retomar" if listing.status == ListingStatus.PUBLISHING else "Reintentar la descripción"}'
                  f"</button></p></form></div>")
    big_price = f'<div class="price">{e(ars(listing.price) if listing.price else "sin precio")}</div>'

    return f"""<p>{chip(text, cls)}{chip("#" + str(product.id) + " " + product.folder_path)}
{chip(" > ".join(ident.category_path)) if ident and ident.category_path else ""}</p>{published}{error}
<div class="grid two"><div>
<div class="card"><div class="photos">{photos}</div><p class="muted">La primera es la portada. Se suben sin metadatos (sin ubicación GPS).</p></div>
<div class="card"><h2>Descripción</h2>{description}</div>
<div class="card"><h2>Atributos y de dónde salió cada dato</h2><table>{attrs}</table></div>
</div><div>
<div class="card"><h1 class="wrap" style="font-size:20px">{e(listing.name)}</h1>{big_price}
{rec_stats}{confidence}<table id="fees">{fees}</table>{actions}</div>
<div class="card"><h2>Controles</h2><ul>{controls}</ul>{''.join(fixes)}</div>
<div class="card"><h2>Nombre</h2>{name_box}</div>
<div class="card"><h2>Precio y tipo</h2>{price_box}</div>
{quality}
</div></div>"""


def catalog_choice(product: Product, candidates: list[dict], csrf: str) -> str:
    cards = []
    for c in candidates:
        pics = "".join(f'<img src="{e(u)}" alt="" loading="lazy" referrerpolicy="no-referrer">' for u in c["pictures"][:4])
        attrs = "".join(chip(f"{n}: {v}") for n, v in c["attributes"][:8])
        cards.append(f"""<div class="card"><strong class="wrap">{e(c["name"])}</strong> <span class="muted">{e(c["product_id"])}</span>
<div class="photos">{pics}</div><p>{attrs}</p>
<form method="post" action="/producto/{product.id}/catalogo">{hidden(csrf)}<button name="product_id" value="{e(c["product_id"])}">Es este</button></form></div>""")
    yours = "".join(f'<img class="thumb" src="/foto/{product.id}/{e(i.filename)}" alt="">' for i in product.images if i.usable)
    return f"""<h1>¿Cuál es tu producto?</h1><div class="card"><p>Tus fotos:</p><div class="row">{yours}</div></div>
{''.join(cards) or '<div class="card">No hay candidatos del catálogo.</div>'}
<form method="post" action="/producto/{product.id}/catalogo">{hidden(csrf)}<button name="product_id" value="ninguno" class="secondary">Ninguno de estos</button></form>"""


def reflow_result(steps: list[str], product_id: int, listing_id: int | None, csrf: str, research_cost: float | None,
                  texts: bool = False) -> str:
    items = "".join(f"<li>{e(s)}</li>" for s in steps)
    research = (f"""<form method="post" action="/producto/{product_id}/recalcular">{hidden(csrf)}
<button name="investigar" value="1">Investigar el precio de nuevo (≈ US$ {research_cost:.2f})</button></form>"""
                if research_cost is not None else "")
    redo = (f'<form method="post" action="/producto/{product_id}/tarea">{hidden(csrf, kind="preparar")}'
            '<p><button>Redactar de nuevo</button></p></form>' if texts else "")
    back = (f'<p><a href="/publicacion/{listing_id}">Volver a la publicación →</a></p>' if listing_id
            else f'<p><a href="/producto/{product_id}">Volver al producto →</a></p>')
    return f'<h1>Listo</h1><div class="card"><ul>{items}</ul>{research}{redo}{back}</div>'


# --- Fase 6: monitoreo -----------------------------------------------------------
SEVERITY_CLASS = {"urgente": "bad", "aviso": "warn", "info": ""}


def _item_state(snap) -> str:
    """Estado de la publicación en castellano: "Pausada · sin stock"."""
    from meli.monitor.rules import SUB_STATUS_TEXT

    text = cap(STATUS_ITEM.get(snap.status, snap.status))
    reasons = [SUB_STATUS_TEXT.get(s, s) for s in snap.sub_status or []]
    return text + (" · " + ", ".join(reasons) if reasons else "")


def _stat(label: str, value) -> str:
    return f'<div class="stat"><span class="k">{e(label)}</span><span class="v">{e(value)}</span></div>'


def monitor_page(rows: list[dict], alerts: list[tuple], proposals: list[tuple], csrf: str, auto: bool) -> str:
    """rows: {item, snap}; alerts: (alert, title); proposals: (proposal, item)."""
    head = f"""<h1>Monitoreo</h1><div class="card"><div class="actions">
<form method="post" action="/monitoreo/revisar">{hidden(csrf)}<button>Revisar ahora</button></form>
<form method="post" action="/monitoreo/revisar">{hidden(csrf, adoptar="1")}<button class="secondary">Sumar mis otras publicaciones</button></form></div>
<p class="meta" style="margin-top:12px">Revisión gratis (solo lectura), también automática mientras corre <code>meli serve</code>. Ajuste automático de precios:
{"activado, solo dentro de tus límites" if auto else "desactivado: todo cambio de precio espera tu aprobación"}.</p></div>"""
    props = ""
    if proposals:
        items = []
        for p, item in proposals:
            outside = "" if p.within_limits else '<p class="warn">Queda fuera de tus límites: para aplicarla escribí <code>aplicar</code>.</p>'
            confirm = (f'<div class="field" style="max-width:220px"><label for="ap{p.id}">Escribí aplicar para confirmar</label>'
                       f'<input id="ap{p.id}" name="confirm" autocomplete="off"></div>'
                       if not p.within_limits else '<input type="hidden" name="confirm" value="aplicar">')
            items.append(f"""<div class="card"><strong class="wrap">{e(item.title)}</strong>
<div class="price" style="font-size:24px;margin-top:6px">{e(ars(p.current_price))} → {e(ars(p.proposed_price))}</div>
<p class="meta">{e(p.reason)} · Límites: {e(ars(item.price_floor) if item.price_floor else "sin mínimo")} a
{e(ars(item.price_ceiling) if item.price_ceiling else "sin máximo")}</p>{outside}
<div class="actions" style="margin-top:16px;align-items:flex-end">
<form method="post" action="/monitoreo/propuesta/{p.id}/aplicar" class="actions" style="align-items:flex-end">{hidden(csrf)}{confirm}
<button>Aplicar en Mercado Libre</button></form>
<form method="post" action="/monitoreo/propuesta/{p.id}/rechazar">{hidden(csrf)}<button class="secondary">Rechazar</button></form></div></div>""")
        props = "<h2>Propuestas de precio</h2>" + "".join(items)
    alert_rows = "".join(
        f'<li class="{SEVERITY_CLASS.get(a.severity, "")}"><strong>{e(title)}</strong>: {e(translate_alert(a.message))} '
        f'<span class="muted nowrap">{e(a.created_at.strftime("%d/%m %H:%M"))}</span></li>' for a, title in alerts)
    alert_box = (f"""<div class="card"><h2>Alertas nuevas</h2><ul class="stack" style="padding-left:20px;gap:6px">{alert_rows}</ul>
<form method="post" action="/monitoreo/visto" style="margin-top:16px">{hidden(csrf)}<button class="secondary">Marcar como vistas</button></form></div>"""
                 if alerts else "")
    cards = []
    for r in rows:
        it, snap = r["item"], r["snap"]
        if snap is None:
            stats = '<p class="muted">Sin revisar todavía.</p>'
        else:
            state = "" if snap.status == "active" and not snap.sub_status else (
                f'<div class="chips" style="margin-top:8px">{chip(_item_state(snap), "bad" if snap.status != "active" else "warn")}</div>')
            notes = "".join(f'<p class="meta">{x}</p>' for x in (
                f"Referencia de Mercado Libre: {e(ars(snap.reference_price))}" if snap.reference_price else "",
                f"Precio para ganar: {e(ars(snap.price_to_win))}" if snap.price_to_win else "",
                '<span class="warn">Con promoción activa</span>' if snap.regular_price else "",
                '<span class="warn">Con automatización de precios de Mercado Libre</span>' if snap.automation else "") if x)
            questions = (f'<p><a href="/monitoreo/{e(it.item_id)}/preguntas">{snap.unanswered_questions} pregunta(s) sin responder →</a></p>'
                         if snap.unanswered_questions else "")
            quality = (f"{snap.quality_score} ({snap.quality_level})" if snap.quality_score is not None and snap.quality_level
                       else (snap.quality_score if snap.quality_score is not None else "Sin dato"))
            stats = f"""<div class="price" style="font-size:26px;margin-top:10px">{e(ars(snap.price) if snap.price else "-")}</div>{state}{notes}
<div class="stats duo">{_stat("Stock", snap.available_quantity or 0)}{_stat("Vendidos", snap.sold_quantity or 0)}
{_stat("Visitas 30 días", snap.visits_30d if snap.visits_30d is not None else "-")}{_stat("Calidad", quality)}</div>{questions}"""
        link = f'<a href="{e(it.permalink)}" target="_blank" rel="noreferrer noopener">Ver en Mercado Libre</a>' if it.permalink else ""
        origin = "Publicada por el sistema" if it.listing_id else "Creada a mano (adoptada)"
        iid = e(it.item_id)
        cards.append(f"""<div class="card"><strong class="wrap">{e(it.title)}</strong>
<p class="meta">{iid} · {origin}{" · " + link if link else ""}</p>{stats}
<details class="section"><summary>Límites de precio y stock</summary>
<form method="post" action="/monitoreo/{iid}/limites" class="form">{hidden(csrf)}
<div class="cols"><div class="field"><label for="min-{iid}">Precio mínimo</label>
<input id="min-{iid}" name="minimo" inputmode="numeric" value="{round(it.price_floor) if it.price_floor else ''}" placeholder="Sin mínimo"></div>
<div class="field"><label for="max-{iid}">Precio máximo</label>
<input id="max-{iid}" name="maximo" inputmode="numeric" value="{round(it.price_ceiling) if it.price_ceiling else ''}" placeholder="Sin máximo"></div></div>
<div class="actions"><button class="secondary">Guardar límites</button></div></form>
<form method="post" action="/monitoreo/{iid}/stock" class="form section">{hidden(csrf)}
<div class="cols"><div class="field"><label for="qty-{iid}">Unidades a sumar</label>
<input id="qty-{iid}" name="cantidad" inputmode="numeric" placeholder="Ej. 2"></div>
<div class="field"><label for="ok-{iid}">Escribí sumar para confirmar</label>
<input id="ok-{iid}" name="confirm" autocomplete="off"></div></div>
<div class="actions"><button class="secondary">Sumar stock</button></div></form>
</details></div>""")
    body = "".join(cards) or '<div class="card">No hay publicaciones en el monitoreo todavía.</div>'
    return head + alert_box + props + '<h2>Publicaciones</h2><div class="grid cards">' + body + "</div>"


def questions_page(title: str, item_id: str, questions: list[dict], csrf: str, drafts: dict | None = None,
                   cost: float = 0.0, error: str = "", texts: dict | None = None) -> str:
    drafts, texts = drafts or {}, texts or {}
    cards = []
    for q in questions:
        qid = int(q["id"])
        draft = drafts.get(qid)
        value = texts.get(qid) or (draft.draft if draft else "")
        notes = "".join(f'<li class="warn">{e(w)}</li>' for w in (draft.warnings if draft else []))
        hint = (f'<p class="muted">Sugerida por la IA con los datos de la publicación: revisala antes de enviarla.</p>'
                f'{f"<ul>{notes}</ul>" if notes else ""}' if draft else "")
        suggest = (f'<form method="post" action="/monitoreo/preguntas/{qid}/sugerir">{hidden(csrf, item=item_id)}'
                   f'<button class="secondary">{"Sugerir otra" if draft else "Sugerir respuesta con IA"} (≈ US$ {cost:.2f})</button></form>')
        cards.append(f"""<div class="card"><p><strong>Pregunta:</strong> {e(q.get("text"))}</p>{hint}
<form id="r{qid}" method="post" action="/monitoreo/preguntas/{qid}/responder" class="form">{hidden(csrf, item=item_id)}
<div class="field"><label for="ans{qid}">Tu respuesta</label>
<textarea id="ans{qid}" name="text" style="min-height:110px" maxlength="2000" required>{e(value)}</textarea></div></form>
<div class="actions" style="margin-top:16px"><button form="r{qid}">Enviar respuesta</button>{suggest}</div></div>""")
    warn = f'<div class="card bad">{e(error)}</div>' if error else ""
    return (f'<h1 class="wrap">Preguntas · {e(title)}</h1>{warn}'
            + ("".join(cards) or '<div class="card">No hay preguntas sin responder.</div>'))


# --- Fase 10: dashboard ----------------------------------------------------------
def _delta(current: float, previous: float, good_up: bool = True, money: bool = False, pct: bool = False) -> str:
    if not previous and not current:
        return '<div class="delta muted">sin datos del período anterior</div>'
    if not previous:
        return '<div class="delta muted">nuevo en este período</div>'
    change = (current - previous) / previous * 100
    if abs(change) < 0.5:
        return '<div class="delta muted">= igual que el período anterior</div>'
    up = change > 0
    cls = "up" if up == good_up else "down"
    arrow = "▲" if up else "▼"
    return f'<div class="delta {cls}">{arrow} {abs(change):.0f} % vs el período anterior</div>'


def _tile(label: str, value: str, delta: str = "", extra: str = "") -> str:
    return f'<div class="card tile"><div class="muted">{e(label)}</div><div class="value">{e(value)}</div>{delta}{extra}</div>'


STATUS_ITEM = {"active": "activa", "paused": "pausada", "under_review": "en revisión", "closed": "cerrada",
               "inactive": "inactiva", "sin revisar": "sin revisar"}


def dashboard(d, charts) -> str:
    from meli.orchestrator.dashboard import RANGES, SPEND_KINDS

    filters = "".join(f'<a href="/dashboard?dias={n}" class="{"on" if n == d.days else ""}">{n} días</a>' for n in RANGES)
    conv = f"{d.current.conversion:.1f} %" if d.current.conversion is not None else "-"
    tiles = "".join([
        _tile("Publicaciones activas", str(d.active)),
        _tile("Unidades vendidas", str(d.current.sold), _delta(d.current.sold, d.previous.sold)),
        _tile("Visitas", f"{d.current.visits:,}".replace(",", "."), _delta(d.current.visits, d.previous.visits)),
        _tile("Conversión", conv, '<div class="delta muted">ventas cada 100 visitas</div>'),
        _tile("Gasto de IA", f"US$ {d.current.spend:.2f}", _delta(d.current.spend, d.previous.spend, good_up=False)),
    ])
    hero = f"""<div class="card"><div class="muted">Ventas estimadas en los últimos {d.days} días</div>
<div class="hero">{e(ars(d.current.revenue))}</div>{_delta(d.current.revenue, d.previous.revenue)}
<p class="muted">Unidades vendidas por el precio de cada revisión del monitor. El detalle exacto de cada venta está en Mercado Libre.</p></div>"""
    rows = "".join(
        f"""<tr><td class="wrap">{f'<a href="{e(r.permalink)}" target="_blank" rel="noreferrer noopener">{e(r.title)}</a>' if r.permalink else e(r.title)}
<div class="muted">{e(STATUS_ITEM.get(r.status, r.status))}</div></td><td style="font-variant-numeric:tabular-nums">{e(ars(r.price) if r.price else "-")}</td>
<td style="font-variant-numeric:tabular-nums">{e(ars(r.reference) if r.reference else "-")}</td>
<td>{charts.sparkline(r.daily, f"Visitas por día de {r.title}")} <span style="font-variant-numeric:tabular-nums">{r.visits}</span></td>
<td style="font-variant-numeric:tabular-nums">{r.sold_period} <span class="muted">({r.sold_total} en total)</span></td>
<td style="font-variant-numeric:tabular-nums">{f"{r.conversion:.1f} %" if r.conversion is not None else "-"}</td>
<td style="font-variant-numeric:tabular-nums">{e(r.quality if r.quality is not None else "-")}{f' <span class="muted">(estimada {r.quality_estimate})</span>' if r.quality_estimate is not None else ""}</td></tr>"""
        for r in d.items)
    table = (f"""<div class="card wide-table" style="overflow-x:auto"><h2>Publicaciones</h2><table><tr><th>Publicación</th><th>Precio</th>
<th>Referencia del mercado</th><th>Visitas</th><th>Vendidas</th><th>Conversión</th><th>Calidad</th></tr>{rows}</table></div>"""
             if d.items else '<div class="card">Todavía no hay publicaciones en el monitoreo: <a href="/monitoreo">sumalas</a>.</div>')
    visits = charts.line_chart("Visitas por día", "Todas tus publicaciones monitoreadas", d.dates, d.visits_series, "visitas",
                               lambda v: f"{v:,.0f}".replace(",", "."))
    spend = charts.stacked_columns(
        "Gasto de IA por día", "En dólares, estimado con precios de lista", d.dates,
        [(label, d.spend_series[kind]) for kind, label in SPEND_KINDS],
        lambda v: f"US$ {v:.2f}", reference=d.budget or None, reference_label=f"tope diario US$ {d.budget:.2f}",
        tick_fmt=lambda v: f"{v:g}")
    stages = charts.hbars("Productos por etapa", "Dónde está cada producto del flujo", d.stages)
    return (f'<h1>Dashboard</h1><nav class="filters" aria-label="Período">{filters}</nav>{hero}'
            f'<div class="tiles">{tiles}</div><div style="height:14px"></div>'
            f'<div class="grid two"><div>{visits}{spend}</div><div>{stages}</div></div>{table}')


def category_page(product: Product, current: list[str], options: list[dict], query: str, csrf: str) -> str:
    """Elegir la categoría de Mercado Libre: las sugeridas para el producto o las de una búsqueda."""
    rows = "".join(
        f'<label class="option"><input type="radio" name="category_id" value="{e(o["id"])}"{" checked" if i == 0 else ""}>'
        f'<span><strong>{e(o["name"])}</strong> <span class="chip">{e(o["id"])}</span><br>'
        f'<span class="muted">{e(" > ".join(o["path"]))}</span></span></label>'
        for i, o in enumerate(options))
    choose = (f'<form method="post" action="/producto/{product.id}/categoria">{hidden(csrf)}'
              f'<fieldset class="options"><legend>{"Resultados" if query else "Sugeridas por Mercado Libre"}</legend>{rows}</fieldset>'
              '<div class="actions" style="margin-top:16px"><button>Usar esta categoría</button></div></form>') if options else \
        '<p class="muted">No hay categorías para mostrar: probá buscando con otras palabras.</p>'
    back_to_suggested = (f'<form method="post" action="/producto/{product.id}/categoria">{hidden(csrf, category_id="")}'
                         '<button class="secondary">Volver a la sugerida por Mercado Libre</button></form>'.replace(
                             "<form ", '<form style="margin-top:12px" ', 1)
                         if product.category_override else "")
    return f"""<div class="card" style="max-width:720px"><h1>Categoría</h1><p>#{product.id} {e(product_name(product))}</p>
<p>Actual: <strong>{e(" > ".join(current) or "sin categoría")}</strong>{" (elegida por vos)" if product.category_override else ""}</p>
<form method="get" action="/producto/{product.id}/categoria" class="search section"><div class="field">
<label for="q">Buscar categoría</label><input id="q" name="q" value="{e(query)}" placeholder="Ej. mesa de luz"></div>
<button class="secondary">Buscar</button></form>
<div class="section">{choose}</div>{back_to_suggested}
<p class="muted">Cambiarla es gratis: se vuelve a identificar en Mercado Libre y el precio se recalcula con la investigación que ya tenés
(cambian la comisión y los datos que pide la categoría).</p>
<p><a href="/producto/{product.id}">← Volver al producto</a></p></div>"""
