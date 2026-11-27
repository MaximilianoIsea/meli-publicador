"""HTML de la web (Fase 5): sin dependencias de plantillas, todo texto variable se escapa.

Mobile first: una columna en el celular, dos en pantallas anchas. Claro y oscuro según el sistema.
"""

from html import escape

from meli.db.models import Listing, ListingStatus, PriceRecommendation, Product
from meli.orchestrator.listing import LISTING_TYPES
from meli.orchestrator.workflow import CONDITION_WORDS
from meli.pricing.engine import ars

CSS = """
:root{--bg:#f6f7f9;--card:#fff;--text:#1d2330;--muted:#5d6676;--line:#dfe3ea;--accent:#2d5be3;
--ok:#1f8a4c;--warn:#a86200;--bad:#c62f2f;--chip:#eef1f6}
@media (prefers-color-scheme:dark){:root{--bg:#12151b;--card:#1b2029;--text:#e7eaf0;--muted:#9aa3b2;
--line:#2c3340;--accent:#7b9bff;--ok:#4cc386;--warn:#f0a63a;--bad:#ff6b6b;--chip:#252c38}}
*{box-sizing:border-box}body{margin:0;background:var(--bg);color:var(--text);
font:16px/1.5 system-ui,-apple-system,Segoe UI,Roboto,sans-serif}
header{position:sticky;top:0;background:var(--card);border-bottom:1px solid var(--line);z-index:2}
header nav{max-width:1100px;margin:auto;padding:10px 16px;display:flex;gap:16px;flex-wrap:wrap;align-items:center}
header a{color:var(--text);text-decoration:none;font-weight:600}header .brand{margin-right:auto}
main{max-width:1100px;margin:auto;padding:16px}
h1{font-size:1.35rem;margin:.2em 0 .6em}h2{font-size:1.05rem;margin:1.2em 0 .5em}
.card{background:var(--card);border:1px solid var(--line);border-radius:12px;padding:14px;margin-bottom:12px}
.grid{display:grid;gap:12px}@media(min-width:860px){.two{grid-template-columns:1.1fr 1fr}}
.muted{color:var(--muted)}.ok{color:var(--ok)}.warn{color:var(--warn)}.bad{color:var(--bad)}
.chip{display:inline-block;background:var(--chip);border-radius:999px;padding:1px 10px;font-size:.85rem;margin:2px 4px 2px 0}
.photos{display:flex;gap:8px;overflow-x:auto;scroll-snap-type:x mandatory}
.photos img{height:220px;border-radius:10px;scroll-snap-align:start;border:1px solid var(--line)}
.thumb{width:72px;height:72px;object-fit:cover;border-radius:8px;border:1px solid var(--line)}
.row{display:flex;gap:12px;align-items:center}.row>.grow{flex:1;min-width:0}
input,select,textarea{font:inherit;color:inherit;background:var(--bg);border:1px solid var(--line);
border-radius:8px;padding:8px 10px;width:100%}textarea{min-height:220px}
button{font:inherit;border:0;border-radius:8px;padding:10px 14px;background:var(--accent);color:#fff;cursor:pointer}
button.secondary{background:var(--chip);color:var(--text)}button.danger{background:var(--bad)}
form.inline{display:inline}label{display:block;margin:.5em 0 .2em;font-weight:600}
table{width:100%;border-collapse:collapse}td,th{padding:6px 4px;border-bottom:1px solid var(--line);text-align:left;vertical-align:top}
.wrap{overflow-wrap:anywhere}pre{white-space:pre-wrap;font:inherit;margin:0}
.flash{border-left:4px solid var(--accent)}
"""

STATUS_TEXT = {
    ListingStatus.DRAFT: ("Borrador", "muted"),
    ListingStatus.PUBLISHING: ("Publicando: verificar", "warn"),
    ListingStatus.PUBLISHED: ("Publicado", "ok"),
    ListingStatus.REJECTED: ("Rechazado", "muted"),
}


def e(value) -> str:
    return escape("" if value is None else str(value))


def layout(title: str, body: str, flash: str = "") -> str:
    message = f'<div class="card flash">{flash}</div>' if flash else ""
    return f"""<!doctype html><html lang="es"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1"><title>{e(title)} · Meli Publicador</title>
<style>{CSS}</style></head><body><header><nav><a class="brand" href="/">Meli Publicador</a>
<a href="/borradores">Borradores</a><a href="/publicadas">Publicadas</a></nav></header>
<main>{message}{body}</main></body></html>"""


def hidden(csrf: str) -> str:
    return f'<input type="hidden" name="csrf" value="{e(csrf)}">'


def home(products: list[Product], counts: dict[str, int]) -> str:
    rows = "".join(
        f'<tr><td>#{p.id}</td><td class="wrap">{e(p.detected_product or p.folder_path)}<div class="muted">{e(p.folder_path)}</div></td>'
        f'<td>{e(p.status.replace("_", " "))}</td></tr>' for p in products
    )
    chips = "".join(f'<span class="chip">{e(k)}: {v}</span>' for k, v in counts.items())
    return f"""<h1>Productos</h1><div class="card">{chips}</div>
<div class="card"><table><tr><th></th><th>Producto</th><th>Estado</th></tr>{rows}</table></div>
<p class="muted">Para cargar o responder preguntas seguí usando la terminal: <code>./meli process</code> y <code>./meli completar</code>.</p>"""


def drafts(listings: list[tuple[Listing, Product]], csrf: str) -> str:
    if not listings:
        return '<h1>Borradores</h1><div class="card">No hay borradores. Primero: <code>./meli preparar</code></div>'
    cards, clean = [], 0
    for listing, product in listings:
        ok = not listing.blocking and not listing.warnings
        clean += ok
        cover = product.images[0].filename if product.images else None
        img = f'<img class="thumb" src="/foto/{product.id}/{e(cover)}" alt="">' if cover else ""
        box = (f'<input type="checkbox" name="ids" value="{listing.id}" style="width:auto">' if ok
               else '<span class="muted" title="tiene pendientes o avisos">—</span>')
        state = (f'<span class="bad">✗ {len(listing.blocking)}</span> ' if listing.blocking else "") + (
            f'<span class="warn">! {len(listing.warnings)}</span>' if listing.warnings else "") or '<span class="ok">✓ lista</span>'
        quality = f'<span class="chip">{e(listing.quality["level"])}</span>' if listing.quality else ""
        cards.append(f"""<div class="card row">{box}{img}<div class="grow"><a href="/publicacion/{listing.id}">
<strong class="wrap">{e(listing.name)}</strong></a><div class="muted">#{product.id} · {e(ars(listing.price) if listing.price else "sin precio")}
 · {state} {quality}</div></div></div>""")
    batch = (f"""<div class="card"><label>Publicar las marcadas: escribí <code>publicar</code> para confirmar</label>
<div class="row"><input name="confirm" autocomplete="off" class="grow"><button>Publicar</button></div>
<p class="muted">Solo se pueden marcar las que no tienen pendientes ni avisos.</p></div>""" if clean else "")
    return f"""<h1>Borradores</h1><form method="post" action="/borradores/aprobar">{hidden(csrf)}
{''.join(cards)}{batch}</form>"""


def preview(listing: Listing, product: Product, rec: PriceRecommendation | None, csrf: str,
            allowed_conditions: list[str], catalog_link: bool) -> str:
    text, cls = STATUS_TEXT.get(listing.status, (listing.status, "muted"))
    ident = product.identifications[-1] if product.identifications else None
    photos = "".join(f'<img src="/foto/{product.id}/{e(i.filename)}" alt="{e(i.filename)}" loading="lazy">'
                     for i in product.images if i.usable)
    editable = listing.status == ListingStatus.DRAFT
    form = (lambda action, inner: f'<form method="post" action="/publicacion/{listing.id}/{action}">{hidden(csrf)}{inner}</form>')

    options = "".join(
        f'<label style="font-weight:400"><input type="radio" name="name" value="{e(n)}" style="width:auto" '
        f'{"checked" if n == listing.name else ""}> {e(n)} <span class="muted">({len(n)})</span></label>'
        for n in dict.fromkeys([listing.name, *listing.name_options])
    )
    name_box = form("editar", f"""{options}<label>U otro nombre</label><input name="name_custom" maxlength="120">
<button class="secondary">Usar este nombre</button>""") if editable else f"<p>{e(listing.name)}</p>"

    strategies = " · ".join(f"{e(s['label'])} {e(ars(s['price']))}" for s in (rec.strategies or {}).values()) if rec else ""
    confidence = f'<p>Precisión: <strong class="{ {"alta": "ok", "media": "warn", "baja": "bad"}[rec.confidence] }">{e(rec.confidence)}</strong></p>' if rec and rec.confidence else ""
    types = "".join(f'<option value="{k}" {"selected" if k == listing.listing_type_id else ""}>{v}</option>' for k, v in LISTING_TYPES.items())
    fees = "".join(
        f'<tr><td>{e(LISTING_TYPES[t])}{" (cuotas sin interés)" if t == "gold_pro" else ""}</td><td>{e(ars(f["fee"]))}'
        f'{"" if f["exact"] else " aprox."}</td><td><strong>{e(ars(f["net"]))}</strong></td></tr>'
        for t, f in (listing.fees or {}).items()
    )
    price_box = (form("editar", f"""<label>Precio (pesos)</label><input name="price" inputmode="numeric" value="{round(listing.price or 0)}" id="price">
<label>Cantidad</label><input name="quantity" inputmode="numeric" value="{listing.quantity}">
<label>Tipo de publicación</label><select name="listing_type_id">{types}</select>
<p><button class="secondary">Guardar y recalcular</button></p>""") if editable else f"<p>{e(ars(listing.price))}</p>")

    origin = {a_id: a for a_id, a in (ident.attributes if ident else {}).items()}
    attrs = "".join(
        f'<tr><td>{e(origin.get(a["id"], {}).get("name", a["id"]))}</td><td class="wrap">{e(a.get("value_name") or a.get("value_id"))}</td>'
        f'<td class="muted wrap">{e(origin.get(a["id"], {}).get("source", "publicación"))}'
        + (f' · <a href="{e(origin[a["id"]]["url"])}" rel="noreferrer noopener" target="_blank">fuente</a>' if origin.get(a["id"], {}).get("url") else "")
        + "</td></tr>" for a in listing.payload.get("attributes", [])
    )
    description = (form("editar", f'<textarea name="description">{e(listing.description)}</textarea>'
                        '<p><button class="secondary">Guardar descripción</button></p>')
                   if editable else f"<pre>{e(listing.description)}</pre>")

    fixes = []
    if editable and any("no admite el estado" in b or "Falta el estado" in b for b in listing.blocking):
        buttons = "".join(f'<button name="condition" value="{c}" class="secondary">Publicar como {e(CONDITION_WORDS[c])}</button> '
                          for c in allowed_conditions)
        fixes.append(f'<form method="post" action="/producto/{product.id}/estado">{hidden(csrf)}{buttons}</form>')
    if editable and any("código de barras" in b for b in listing.blocking):
        fixes.append(f"""<form method="post" action="/producto/{product.id}/codigo">{hidden(csrf)}
<label>Código de barras (o el motivo si es usado y no tiene)</label><div class="row"><input name="code" class="grow" inputmode="numeric">
<button class="secondary">Guardar</button></div></form>""")
    if catalog_link:
        fixes.append(f'<p><a href="/producto/{product.id}/catalogo">Elegir el producto del catálogo, viendo las fotos →</a></p>')
    controls = "".join(f'<li class="bad">✗ {e(b)}</li>' for b in listing.blocking) + "".join(
        f'<li class="warn">! {e(w)}</li>' for w in listing.warnings)
    if not listing.blocking:
        controls += '<li class="ok">✓ Mercado Libre validó la publicación (las fotos se validan al subirlas).</li>'
    quality = ""
    if listing.quality:
        todo = "".join(f"<li>{e(t)}</li>" for t in listing.quality["todo"])
        quality = f'<div class="card"><h2>Calidad estimada: {e(listing.quality["level"])} ({listing.quality["score"]}/100)</h2><ul>{todo}</ul></div>'

    actions = ""
    if editable:
        actions = f"""<div class="card">{form("aprobar", f'''<label>Para publicar escribí <code>publicar</code></label>
<div class="row"><input name="confirm" autocomplete="off" class="grow"><button {"disabled" if listing.blocking else ""}>Aprobar y publicar</button></div>
{'<p class="warn">Hay avisos: revisalos antes de aprobar.</p>' if listing.warnings else ""}''')}
{form("rechazar", '<p><button class="danger">Rechazar</button></p>')}</div>"""
    published = (f'<div class="card"><strong class="ok">Publicada</strong> {e(listing.item_id)} '
                 f'<a href="{e(listing.permalink)}" target="_blank" rel="noreferrer noopener">ver en Mercado Libre</a></div>'
                 if listing.item_id else "")
    error = f'<div class="card bad">Último error: {e(listing.last_error)}</div>' if listing.last_error else ""

    return f"""<h1 class="wrap">{e(listing.name)}</h1><p><span class="chip {cls}">{e(text)}</span>
<span class="chip">#{product.id} {e(product.folder_path)}</span>
{f'<span class="chip">{e(" > ".join(ident.category_path))}</span>' if ident else ""}</p>{published}{error}
<div class="card"><div class="photos">{photos}</div><p class="muted">La primera es la portada. Se suben sin metadatos (sin ubicación GPS).</p></div>
<div class="grid two"><div>
<div class="card"><h2>Nombre</h2>{name_box}</div>
<div class="card"><h2>Descripción</h2>{description}</div>
<div class="card"><h2>Atributos y de dónde salió cada dato</h2><table>{attrs}</table></div>
</div><div>
<div class="card"><h2>Controles</h2><ul>{controls}</ul>{''.join(fixes)}</div>
{actions}
<div class="card"><h2>Precio</h2><p class="muted">Recomendados: {strategies}</p>{confidence}{price_box}
<table id="fees"><tr><th>Tipo</th><th>Comisión</th><th>Recibís</th></tr>{fees}</table></div>
{quality}
</div></div>
<script>
const p=document.getElementById('price');if(p){{let t;p.addEventListener('input',()=>{{clearTimeout(t);t=setTimeout(async()=>{{
const r=await fetch('/api/comisiones/{listing.id}?price='+encodeURIComponent(p.value.replace(/\\D/g,'')));if(!r.ok)return;
const rows=await r.json();document.getElementById('fees').innerHTML='<tr><th>Tipo</th><th>Comisión</th><th>Recibís</th></tr>'+
rows.map(x=>`<tr><td>${{x.label}}</td><td>${{x.fee}}</td><td><strong>${{x.net}}</strong></td></tr>`).join('');}},400);}});}}
</script>"""


def catalog_choice(product: Product, candidates: list[dict], csrf: str) -> str:
    cards = []
    for c in candidates:
        pics = "".join(f'<img src="{e(u)}" alt="" loading="lazy" referrerpolicy="no-referrer">' for u in c["pictures"][:4])
        attrs = "".join(f'<span class="chip">{e(n)}: {e(v)}</span>' for n, v in c["attributes"][:8])
        cards.append(f"""<div class="card"><strong class="wrap">{e(c["name"])}</strong> <span class="muted">{e(c["product_id"])}</span>
<div class="photos">{pics}</div><p>{attrs}</p>
<form method="post" action="/producto/{product.id}/catalogo">{hidden(csrf)}<button name="product_id" value="{e(c["product_id"])}">Es este</button></form></div>""")
    yours = "".join(f'<img class="thumb" src="/foto/{product.id}/{e(i.filename)}" alt="">' for i in product.images if i.usable)
    return f"""<h1>¿Cuál es tu producto?</h1><div class="card"><p>Tus fotos:</p><div class="row">{yours}</div></div>
{''.join(cards) or '<div class="card">No hay candidatos del catálogo.</div>'}
<form method="post" action="/producto/{product.id}/catalogo">{hidden(csrf)}<button name="product_id" value="ninguno" class="secondary">Ninguno de estos</button></form>"""


def reflow_result(steps: list[str], product_id: int, listing_id: int | None, csrf: str, research_cost: float | None) -> str:
    items = "".join(f"<li>{e(s)}</li>" for s in steps)
    research = (f"""<form method="post" action="/producto/{product_id}/recalcular">{hidden(csrf)}
<button name="investigar" value="1">Investigar el precio de nuevo (≈ US$ {research_cost:.2f})</button></form>"""
                if research_cost is not None else "")
    back = f'<p><a href="/publicacion/{listing_id}">Volver a la publicación →</a></p>' if listing_id else ""
    return f'<h1>Listo</h1><div class="card"><ul>{items}</ul>{research}{back}</div>'
