"""Inspection-only controls shared with the research review board."""

from .workspace_report_assets import SCRIPT
from .workspace_report_assets import STYLE as BOARD_STYLE

STYLE = (
    BOARD_STYLE
    + """
.viewport{user-select:none}#pin-toggle{display:none}.launch{margin:16px 0;display:grid;gap:6px;justify-items:start}
code{overflow-wrap:anywhere}.pairs{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:2px}
.pairs .world{isolation:isolate;pointer-events:none}.pairs img{display:block}
.pairs img+img{position:absolute;inset:0;mix-blend-mode:difference}
.pairs .viewport span{position:absolute;top:44%;text-align:center;width:100%}
.finding-grid{margin-top:16px}main{padding-bottom:48px}
@media(max-width:640px){.pairs{grid-template-columns:1fr}.pairs .viewport{height:38vh}}
"""
)

GALLERY = (
    SCRIPT
    + """
(() => {
  const box = document.querySelector(".launch");
  if (!box) return;
  const launch = box.querySelector("button");
  const command = box.querySelector("code");
  const status = box.querySelector("output");
  const selected = () => document.getElementById("frame-select").value.slice(6);
  const commandFor = (id) => "design-loop archive play " + box.dataset.iteration + " --frame " + id + " --interactive";
  const hosted = typeof window.playArchive === "function";
  if (hosted) {
    launch.hidden = false;
    document.getElementById("instructions").textContent = "Double-click a frame to play it. Each launch resets the account.";
    // The broker serves only this view and the allowlisted stills.
    document.querySelectorAll(".finding a").forEach((link) => link.replaceWith(link.textContent));
    document.getElementById("full-image").target = "_blank";
  }
  async function play(id) {
    if (!hosted) {
      command.textContent = commandFor(id);
      command.scrollIntoView({block: "nearest"});
      return;
    }
    if (launch.disabled) return;
    launch.disabled = true;
    status.textContent = "Opening isolated playback…";
    try {
      status.textContent = await window.playArchive(id) ? "Playback closed." : "Playback unavailable.";
    } catch {
      status.textContent = "Playback failed. Check the bundle and browser runtime.";
    } finally { launch.disabled = false; }
  }
  launch.onclick = () => play(selected());
  document.getElementById("viewport").addEventListener("dblclick", (event) => {
    const art = document.elementFromPoint(event.clientX, event.clientY)?.closest(".artboard");
    if (art) play(art.id.slice(6));
  });
  if (!hosted) {
    const refresh = () => { command.textContent = commandFor(selected()); };
    new MutationObserver(refresh).observe(document.getElementById("frame-description"), {childList: true});
    refresh();
  }
})();
"""
)

COMPARE = """
(() => {
  const byId = (id) => document.getElementById(id);
  const select = byId("pair");
  const panes = [...document.querySelectorAll(".viewport")];
  const diff = byId("diff");
  if (!select.options.length) return;
  let scale, x, y, drag;
  function draw() {
    for (const pane of panes) pane.firstElementChild.style.transform = "translate(" + x + "px," + y + "px) scale(" + scale + ")";
    byId("zoom-level").textContent = Math.round(scale * 100) + "%";
  }
  function fit() {
    const {width, height} = select.selectedOptions[0].dataset;
    const {clientWidth: w, clientHeight: h} = panes[0];
    scale = Math.min((w - 24) / width, (h - 24) / height, 1);
    x = (w - width * scale) / 2;
    y = (h - height * scale) / 2;
    draw();
  }
  function zoom(factor, cx = panes[0].clientWidth / 2, cy = panes[0].clientHeight / 2) {
    const next = Math.max(.05, Math.min(4, scale * factor));
    x = cx - (cx - x) * next / scale;
    y = cy - (cy - y) * next / scale;
    scale = next;
    draw();
  }
  const overlay = new Image();
  overlay.alt = "Pixel difference. Black pixels are unchanged.";
  panes[1].firstElementChild.append(overlay);
  diff.onclick = () => {
    overlay.hidden = !overlay.hidden;
    byId("diff-note").hidden = overlay.hidden;
    diff.setAttribute("aria-pressed", String(!overlay.hidden));
  };
  function load() {
    const {left, right} = select.selectedOptions[0].dataset;
    byId("diff-note").hidden = overlay.hidden = true;
    overlay.removeAttribute("src");
    diff.setAttribute("aria-pressed", "false");
    diff.disabled = !left || !right;
    if (!diff.disabled) overlay.src = left;
    panes.forEach((pane, i) => {
      const img = pane.querySelector("img");
      const anchor = pane.previousElementSibling.querySelector("a");
      const src = i ? right : left;
      pane.querySelector("span").hidden = !!src;
      anchor.hidden = !src;
      if (src) img.src = anchor.href = src;
      else {
        img.removeAttribute("src");
        anchor.removeAttribute("href");
      }
      img.hidden = !src;
    });
    fit();
  }
  for (const pane of panes) {
    pane.onpointerdown = (e) => {
      pane.setPointerCapture(e.pointerId);
      drag = {x: e.clientX - x, y: e.clientY - y};
    };
    pane.onpointermove = (e) => {
      if (!drag || !pane.hasPointerCapture(e.pointerId)) return;
      x = e.clientX - drag.x;
      y = e.clientY - drag.y;
      draw();
    };
    pane.onlostpointercapture = () => { drag = null; };
    pane.onwheel = (e) => {
      if (!e.ctrlKey && !e.metaKey) return;
      e.preventDefault();
      const rect = pane.getBoundingClientRect();
      zoom(Math.exp(-e.deltaY * .002), e.clientX - rect.left, e.clientY - rect.top);
    };
  }
  byId("fit").onclick = fit;
  byId("in").onclick = () => zoom(1.25);
  byId("out").onclick = () => zoom(.8);
  select.onchange = load;
  window.addEventListener("resize", fit);
  load();
})();
"""
