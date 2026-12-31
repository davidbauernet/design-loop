"""Embedded styles and browser controls for offline research packets."""

STYLE = """
:root{color-scheme:light;--ink:#172824;--muted:#4d655c;--line:#cddbd4;
--paper:#fffdf8;--bg:#f3f6ef;--forest:#174837;--lime:#caed92;--surface:#e7eee7;
font:16px/1.55 system-ui,sans-serif}
*{box-sizing:border-box}body{margin:0;background:var(--bg);color:var(--ink)}
a{color:var(--forest);text-underline-offset:.2em}a:hover{text-decoration-thickness:2px}
:focus-visible{outline:3px solid #ad632e;outline-offset:3px}
[hidden]{display:none!important}.sr,.skip:not(:focus){position:absolute;width:1px;height:1px;overflow:hidden;clip-path:inset(50%)}
.skip:focus{position:fixed;z-index:9;left:12px;top:12px;background:white;padding:10px}
.top{display:flex;align-items:center;justify-content:space-between;gap:16px;background:#102d23;color:white;padding:10px clamp(16px,5vw,72px);min-height:62px}
.brand{font:700 34px/1 Georgia,serif;letter-spacing:-.065em}.brand span{color:var(--lime)}
nav{display:flex;gap:clamp(12px,3vw,36px);font-weight:650}nav a{color:#e4f2e8;text-decoration:none}nav a:hover{text-decoration:underline}
.private{color:#cee1d3;font-size:.8rem;white-space:nowrap}
main{width:min(1360px,100% - 48px);margin:auto}
.hero{display:flex;align-items:end;justify-content:space-between;gap:24px;padding:52px 0 25px;margin:0}
.eyebrow{font-size:.73rem;letter-spacing:.12em;font-weight:780;text-transform:uppercase;color:var(--forest);margin:0 0 7px}
h1,h2,h3,h4,p{overflow-wrap:anywhere}h1,h2{font-family:Georgia,serif;font-weight:500;line-height:1.04;letter-spacing:-.035em}
h1{font-size:clamp(2.6rem,5vw,5rem);margin:0}.hero p:last-child{color:var(--muted);margin:12px 0 0}
.build{background:var(--surface);border:1px solid var(--line);border-radius:13px;padding:12px 16px;flex:none;min-width:170px}
.build span,.build code{display:block}.build span{font-size:.76rem;color:var(--muted)}.build code{font-size:.95rem}
.metrics{display:grid;grid-template-columns:repeat(4,minmax(0,1fr));gap:12px}
.kpi{background:var(--paper);border:1px solid var(--line);border-radius:14px;padding:17px 20px;min-height:115px}
.kpi p{margin:0;color:var(--muted);font-size:.83rem;font-weight:650}
.kpi strong{font-size:clamp(1.25rem,3vw,2.2rem);font-weight:650;letter-spacing:-.05em;display:block;margin:.1em 0}
small{color:var(--muted);font-size:.81rem}.kpi small,td small{display:block}
section{margin:46px 0 58px;scroll-margin:16px}
.section-head{display:flex;align-items:end;justify-content:space-between;gap:20px;margin-bottom:16px;padding:0 0 14px;border-bottom:1px solid var(--line)}
.section-head span{font-size:.87rem;color:var(--muted);white-space:nowrap}
h2{font-size:clamp(2rem,4vw,3.35rem);margin:0}h3{margin:24px 0 10px;font-size:1.17rem;line-height:1.35}h4{margin:14px 0 6px}
.board-shell{border-radius:15px;overflow:hidden;background:#152c25;color:#eff7ef;box-shadow:0 9px 35px #102d2321}
.board-tools,.board-foot{display:flex;align-items:center;justify-content:space-between;flex-wrap:wrap;gap:8px;padding:10px 13px;background:#19362b}
.board-tools select{min-width:0;max-width:100%;text-overflow:ellipsis}
button,select{font:inherit;font-size:.84rem;min-height:34px;cursor:pointer}
.board-tools button,.board-foot button,.board-tools select{background:#214438;color:#f5faf6;border:1px solid #477263;border-radius:7px;padding:5px 10px}
.board-tools button[aria-pressed=true]{background:#caed92;color:#172824;border-color:#caed92}
button:disabled{opacity:.55;cursor:default}.segments{display:flex;align-items:center;gap:4px}
#zoom-level{min-width:3.5rem;text-align:center;font:500 .78rem/1 system-ui;color:#cce4d6}
.viewport{height:clamp(390px,52vw,620px);overflow:clip;position:relative;touch-action:none;cursor:grab;
background-color:#142a23;background-image:radial-gradient(#427063 1px,transparent 1px);background-size:20px 20px}
.viewport.dragging{cursor:grabbing}.world{position:absolute;left:0;top:0;transform-origin:0 0}
.artboard{position:absolute;background:#dbe7db;color:var(--ink);outline:1px solid #557065}
.artboard.selected{outline:4px solid var(--lime)}.artboard img{display:block;pointer-events:none;background:white}
.artboard img:not([src]){visibility:hidden}.image-missing{position:absolute;inset:40% 0 auto;text-align:center;font-size:45px;display:none}
.artboard.missing .image-missing{display:block}
.tour-card{display:flex;flex-direction:column;background:var(--paper);padding:30px;cursor:auto}
.tour-card.note{background:#fff1ca}.tour-card.metric{background:var(--lime)}
.tour-card h3{font:30px/1.08 Georgia,serif;margin:7px 0 20px;overflow-wrap:anywhere}
.tour-card .copy{white-space:pre-line;overflow:auto;overflow-wrap:anywhere;font-size:19px}
.tour-card.metric .copy{font:74px/1.1 Georgia,serif;letter-spacing:-.06em}
.tour-card img{min-height:0;height:100%;width:100%;object-fit:contain;background:none}
.presenting .artboard:not(.selected){visibility:hidden}.presenting #fit-all{display:none}
.artboard-name{position:absolute;white-space:nowrap;color:#edf7e8;font-weight:700;bottom:100%;margin-bottom:15px;text-decoration:none;
font-size:clamp(19px,calc(13px / var(--scale,1)),150px);background:#19362b;border-radius:7px;padding:.12em .4em}
.pin{position:absolute;z-index:1;translate:-50% -50%;border:2px solid white;border-radius:50%;background:#95352b;color:white;text-decoration:none;
width:28px;height:28px;display:grid;place-items:center;font-size:13px;font-weight:740;box-shadow:0 3px 8px #16241c66;transform:scale(calc(1 / var(--scale,1)))}
.pin.comment{background:#345885}.pins-off .pin{display:none}
.board-foot{color:#d1e2d5;font-size:.85rem}.board-foot>div{display:flex;align-items:center;gap:6px}.board-foot a{color:#dbf7b8}
#frame-description{margin-left:5px}
.board-shell.presenting{position:fixed;inset:0;z-index:5;display:grid;grid-template-rows:auto minmax(0,1fr) auto;border-radius:0}
.presenting .viewport{height:auto}body.presenting{overflow:hidden}
.filters{display:flex;flex-wrap:wrap;gap:12px;align-items:end;margin:0 0 14px}
.filters label{display:grid;grid-template-columns:minmax(0,1fr);min-width:0;gap:4px;font-size:.78rem;color:var(--muted);font-weight:650;max-width:min(100%,340px)}
.filters select{min-width:0;color:var(--ink);border:1px solid var(--line);background:var(--paper);border-radius:7px;padding:4px 9px;max-width:100%;text-overflow:ellipsis}
#filter-count{font-size:.82rem;color:var(--muted);padding-bottom:8px;margin-left:auto}
.finding-grid{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:14px;align-items:start}
.finding,.thread{background:var(--paper);border:1px solid var(--line);border-radius:13px;padding:20px;overflow-wrap:anywhere;scroll-margin:20px}
.finding:target,.thread:target{outline:2px solid #ad632e}.finding header,.thread header{display:flex;align-items:center;flex-wrap:wrap;gap:8px;font-size:.83rem}
.finding header>strong{margin-left:auto}.finding h3{margin-top:.25em;font-size:1.28rem}.finding p,.thread p{margin:.6em 0}
.goal{font-size:.83rem;color:var(--muted)}.tag{display:inline-block;padding:2px 9px;border-radius:99px;background:#e3ebe2;color:#173e2f;font-size:.79rem;font-weight:700}
.tag.high,.tag.critical,.tag.fail{background:#f9ded8;color:#7d251b}.tag.medium,.tag.unavailable{background:#fbebcb;color:#6c4c11}
.tag.pass{background:#e0f0d2;color:#174837}.thread{margin-top:12px;padding:13px;background:#f4f7f0}.message+.message,.decision{border-top:1px solid var(--line);margin-top:10px;padding-top:6px}
.comment-text{white-space:pre-wrap}.decision{background:#e9f1e7;padding:9px;border-radius:8px}.links{font-size:.87rem}
details{margin:9px 0;background:#eef3eb;border-radius:7px;padding:7px 10px;overflow-wrap:anywhere}summary{cursor:pointer;font-weight:650}
.evidence img,.evidence video{display:block;max-width:100%;max-height:320px;border-radius:6px;border:1px solid var(--line);margin:9px 0;background:white}
dl{margin:.5rem 0}dt{font-weight:650}dd{margin:0 0 .4rem}.note,.unavailable{color:var(--muted)}
.table{overflow:auto;background:var(--paper);border:1px solid var(--line);border-radius:13px;margin:12px 0}
table{width:100%;border-collapse:collapse;font-size:.86rem}th,td{text-align:left;padding:10px 12px;vertical-align:top;border-bottom:1px solid var(--line)}
th{background:var(--surface);font-weight:700;white-space:nowrap}tbody tr:last-child td{border-bottom:0}
footer{background:#102d23;color:#d4eadb;padding:22px max(24px,5vw);font-size:.88rem}
@media(max-width:750px){main{width:calc(100% - 28px)}.private{display:none}.hero{align-items:start;flex-direction:column;padding-top:36px}.metrics{grid-template-columns:repeat(2,minmax(0,1fr))}.finding-grid{grid-template-columns:minmax(0,1fr)}.viewport{height:450px}.section-head span{white-space:normal}}
"""

SCRIPT = """
(() => {
  const byId = (id) => document.getElementById(id);
  const all = (selector) => [...document.querySelectorAll(selector)];
  const viewport = byId("viewport");
  const shell = byId("board-shell");
  const world = byId("world");
  const select = byId("frame-select");
  const present = byId("present");
  const fullImage = byId("full-image");
  const frames = all(".artboard").map((node) => ({
    node, image: node.querySelector("img"), x: Number(node.dataset.x), y: Number(node.dataset.y),
    w: Number(node.dataset.w), h: Number(node.dataset.h),
  }));
  const findings = all("[data-finding]");
  const filters = ["severity", "device", "status", "goal"].map(byId).filter(Boolean);
  const pins = all("[data-pin]");
  const viewed = new Set();
  let view = { scale: 1, x: 0, y: 0 };
  let layer = "tested";
  let selected = 0;
  let saved = null;
  const steps = Number(shell.dataset.steps) || frames.length;
  const count = () => saved ? steps : frames.length;
  let drag = null;

  function applyFilters() {
    if (!filters.length) return;
    let visible = 0;
    for (const finding of findings) {
      const { severity, devices, status, goal } = finding.dataset;
      const levels = { severity, device: devices, status, goal };
      const matches = filters.every(({ id, value }) => !value || (
        id === "goal" ? levels[id] === value
          : levels[id].split(" ").includes(value.toLowerCase())
      ));
      finding.hidden = !matches;
      if (matches) visible++;
    }
    for (const pin of pins) pin.hidden = Boolean(byId(pin.dataset.pin)?.hidden);
    byId("filter-count").textContent = visible + " of " + findings.length + " findings";
  }
  filters.forEach((filter) => filter.addEventListener("change", applyFilters));
  applyFilters();
  if (!frames.length) return;

  function draw() {
    const { scale, x, y } = view;
    world.style.transform = "translate(" + x + "px, " + y + "px) scale(" + scale + ")";
    world.style.setProperty("--scale", scale);
    byId("zoom-level").value = Math.round(scale * 100) + "%";
  }
  function load(frame) {
    if (frame.node.classList.contains("tour-card")) return;
    const url = frame.node.dataset[layer];
    frame.node.classList.toggle("missing", !url);
    if (url && frame.image.getAttribute("src") !== url) frame.image.src = url;
    if (!url) frame.image.removeAttribute("src");
  }
  const frameByNode = new Map(frames.map((frame) => [frame.node, frame]));
  const observer = new IntersectionObserver((entries) => {
    for (const entry of entries) {
      if (!entry.isIntersecting) continue;
      const frame = frameByNode.get(entry.target);
      viewed.add(frame);
      load(frame);
      observer.unobserve(entry.target);
    }
  }, { root: viewport, rootMargin: "100px" });
  frames.forEach((frame) => {
    observer.observe(frame.node);
    frame.image?.addEventListener("error", () => frame.node.classList.add("missing"));
  });

  function fit(items) {
    const x = Math.min(...items.map((frame) => frame.x));
    const y = Math.min(...items.map((frame) => frame.y));
    const width = Math.max(...items.map((frame) => frame.x + frame.w)) - x;
    const height = Math.max(...items.map((frame) => frame.y + frame.h)) - y;
    const w = viewport.clientWidth;
    const h = viewport.clientHeight;
    const scale = Math.max(.025, Math.min((w - 56) / width, (h - 68) / height, 1));
    view = { scale, x: (w - width * scale) / 2 - x * scale, y: (h - height * scale) / 2 - y * scale };
    draw();
  }
  function updateSelected() {
    const frame = frames[selected];
    frames.forEach((item, index) => item.node.classList.toggle("selected", index === selected));
    select.value = frame.node.id;
    byId("frame-prev").disabled = selected === 0;
    byId("frame-next").disabled = selected === count() - 1;
    byId("frame-description").textContent = frame.node.dataset.title + " · " + (selected + 1) + " / " + count();
    const url = frame.node.dataset[layer];
    fullImage.hidden = !url;
    if (url) fullImage.href = url;
    else fullImage.removeAttribute("href");
  }
  function selectFrame(index) {
    selected = Math.max(0, Math.min(index, count() - 1));
    updateSelected();
    fit([frames[selected]]);
  }
  function zoom(factor, x = viewport.clientWidth / 2, y = viewport.clientHeight / 2) {
    const scale = Math.max(.025, Math.min(2, view.scale * factor));
    const ratio = scale / view.scale;
    view = { scale, x: x - (x - view.x) * ratio, y: y - (y - view.y) * ratio };
    draw();
  }
  function togglePresent() {
    if (saved) {
      view = saved.view;
      selected = saved.selected;
      if (saved.layer !== layer) {
        layer = saved.layer;
        layers.forEach((button) => button.setAttribute("aria-pressed", String(button.dataset.layer === layer)));
        viewed.forEach(load);
      }
      shell.classList.toggle("pins-off", saved.pinsOff);
      byId("pin-toggle").setAttribute("aria-pressed", String(!saved.pinsOff));
      for (const option of select.options) option.hidden = false;
      saved = null;
      shell.classList.remove("presenting");
      document.body.classList.remove("presenting");
      present.textContent = "Present";
      present.setAttribute("aria-pressed", "false");
      updateSelected();
      draw();
    } else {
      saved = { view, selected, layer, pinsOff: shell.classList.contains("pins-off") };
      for (const option of select.options) option.hidden = option.index >= steps;
      shell.classList.add("presenting");
      document.body.classList.add("presenting");
      present.textContent = "Exit presentation";
      present.setAttribute("aria-pressed", "true");
      selectFrame(shell.hasAttribute("data-tour") ? 0 : selected);
      viewport.focus({preventScroll:true});
    }
  }
  function followHash() {
    const node = byId(location.hash.slice(1));
    const index = frames.findIndex((frame) => frame.node === node);
    if (saved && node && (!shell.contains(node) || index >= count())) togglePresent();
    if (index >= 0) {
      byId("board").scrollIntoView();
      selectFrame(index);
    } else if (node?.closest("[data-finding]")?.hidden) {
      filters.forEach((filter) => { filter.value = ""; });
      applyFilters();
    }
    return index >= 0;
  }
  select.addEventListener("change", () => selectFrame(select.selectedIndex));
  byId("frame-prev").addEventListener("click", () => selectFrame(selected - 1));
  byId("frame-next").addEventListener("click", () => selectFrame(selected + 1));
  byId("zoom-in").addEventListener("click", () => zoom(1.25));
  byId("zoom-out").addEventListener("click", () => zoom(.8));
  byId("fit-frame").addEventListener("click", () => fit([frames[selected]]));
  byId("fit-all").addEventListener("click", () => fit(frames));
  byId("pin-toggle").addEventListener("click", (event) => {
    const hidden = shell.classList.toggle("pins-off");
    event.currentTarget.setAttribute("aria-pressed", String(!hidden));
  });
  present.addEventListener("click", togglePresent);
  const layers = all("[data-layer]");
  layers.forEach((button) => button.addEventListener("click", () => {
    layer = button.dataset.layer;
    layers.forEach((choice) => choice.setAttribute("aria-pressed", String(choice === button)));
    viewed.forEach(load);
    updateSelected();
  }));

  viewport.addEventListener("wheel", (event) => {
    if (!event.ctrlKey && !event.metaKey) return;
    event.preventDefault();
    const box = viewport.getBoundingClientRect();
    zoom(Math.exp(-event.deltaY * .002), event.clientX - box.left, event.clientY - box.top);
  }, { passive: false });
  viewport.addEventListener("pointerdown", (event) => {
    if (event.button !== 0 || event.target.closest("a,.copy")) return;
    viewport.setPointerCapture(event.pointerId);
    drag = { x: event.clientX - view.x, y: event.clientY - view.y };
    viewport.classList.add("dragging");
  });
  viewport.addEventListener("pointermove", (event) => {
    if (!drag || !viewport.hasPointerCapture(event.pointerId)) return;
    view.x = event.clientX - drag.x;
    view.y = event.clientY - drag.y;
    draw();
  });
  viewport.addEventListener("lostpointercapture", () => {
    drag = null;
    viewport.classList.remove("dragging");
  });
  document.addEventListener("keydown", (event) => {
    if (saved && event.key === "Escape") return togglePresent();
    if (event.target !== viewport && (!saved || event.target.matches("select,a"))) return;
    const delta = { ArrowLeft: [60, 0], ArrowRight: [-60, 0], ArrowUp: [0, 60], ArrowDown: [0, -60] }[event.key];
    if (delta) {
      event.preventDefault();
      if (saved && delta[0]) return selectFrame(selected + (delta[0] < 0 ? 1 : -1));
      view.x += delta[0]; view.y += delta[1]; draw();
    } else if (["+", "=", "-"].includes(event.key)) {
      event.preventDefault();
      zoom(event.key === "-" ? .8 : 1.25);
    }
  });
  window.addEventListener("hashchange", followHash);
  updateSelected();
  if (!followHash()) fit(frames.slice(0, 2));
})();
"""
