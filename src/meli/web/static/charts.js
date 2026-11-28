// Tooltips y línea vertical de los gráficos del dashboard. Sin innerHTML: el texto entra con textContent.
(() => {
  const tip = document.createElement("div");
  tip.className = "viz-tip";
  tip.hidden = true;
  document.body.appendChild(tip);

  function crosshair(el, x) {
    const svg = el.ownerSVGElement;
    const line = svg && svg.querySelector(".crosshair");
    if (!line) return;
    if (x === null) { line.style.display = "none"; return; }
    line.setAttribute("x1", x); line.setAttribute("x2", x); line.style.display = "";
  }

  function show(el, x, y) {
    const lines = (el.dataset.tip || "").split("\n");
    const keys = (el.dataset.keys || "").split(",");
    tip.replaceChildren();
    lines.forEach((text, i) => {
      const row = document.createElement("div");
      if (i === 0) row.className = "viz-tip-value";
      if (keys[i]) {
        const key = document.createElement("i");
        key.className = "key s" + keys[i];
        row.appendChild(key);
      }
      row.appendChild(document.createTextNode(text));
      tip.appendChild(row);
    });
    tip.hidden = false;
    const left = Math.min(x + 14, window.innerWidth - tip.offsetWidth - 8);
    tip.style.left = Math.max(8, left) + "px";
    tip.style.top = (y + 14) + "px";
    if (el.dataset.x) crosshair(el, el.dataset.x);
  }

  function hide(el) { tip.hidden = true; crosshair(el, null); }

  const target = (e) => e.target.closest && e.target.closest("[data-tip]");
  document.addEventListener("pointermove", (e) => { const el = target(e); if (el) show(el, e.clientX, e.clientY); });
  document.addEventListener("pointerout", (e) => { const el = target(e); if (el) hide(el); });
  document.addEventListener("focusin", (e) => {
    const el = target(e);
    if (el) { const r = el.getBoundingClientRect(); show(el, r.left + r.width / 2, r.top); }
  });
  document.addEventListener("focusout", (e) => { const el = target(e); if (el) hide(el); });
})();
