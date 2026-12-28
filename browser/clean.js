// Runs in every page and frame of FocusFilter's own browser. How a page looks here, on this
// computer only:
//  - clean view: nothing but the video, on a dark background
//  - remove: click anything to take it off the page; remembered per site in localStorage
(() => {
  if (window.__ffClean) return;
  Object.defineProperty(window, "__ffClean", { value: true });
  const isTop = window === window.top;
  const read = (k, d) => { try { return JSON.parse(localStorage.getItem(k)) || d; } catch (e) { return d; } };
  const write = (k, v) => { try { v === null ? localStorage.removeItem(k) : localStorage.setItem(k, JSON.stringify(v)); } catch (e) { } };
  const sheet = new CSSStyleSheet();             // not subject to the page's own rules on styles
  document.adoptedStyleSheets = [...document.adoptedStyleSheets, sheet];

  const CLEAN = `
    html.__ff_on, html.__ff_on body { background: #101114 !important; overflow: hidden !important; }
    html.__ff_on .__ff_path { transform: none !important; translate: none !important; scale: none !important; filter: none !important;
      backdrop-filter: none !important; perspective: none !important; contain: none !important; container-type: normal !important;
      will-change: auto !important; clip-path: none !important; mask: none !important; overflow: visible !important;
      opacity: 1 !important; visibility: visible !important; content-visibility: visible !important; }
    html.__ff_on .__ff_path::before, html.__ff_on .__ff_path::after { display: none !important; }
    html.__ff_on .__ff_path > :not(.__ff_path):not(.__ff_target):not([popover]):not(.__ff_ui) { display: none !important; }
    html.__ff_on .__ff_target { position: fixed !important; inset: 0 !important; width: 100vw !important; height: 100vh !important;
      max-width: none !important; max-height: none !important; min-width: 0 !important; margin: 0 !important; padding: 0 !important;
      border: 0 !important; border-radius: 0 !important; transform: none !important; z-index: 2147483000 !important;
      background: #000 !important; visibility: visible !important; opacity: 1 !important; }
    html.__ff_on video.__ff_target, html.__ff_on .__ff_target video { object-fit: contain !important; max-width: none !important; max-height: none !important; }
    html.__ff_on .__ff_target video { width: 100% !important; height: 100% !important; }`;

  // ---- what was removed
  let gone = read("__ff_hide", []);              // {s: selector, p: only on this path or null}
  function style() {
    const own = gone.filter((g) => g.p === null || g.p === location.pathname).map((g) => g.s + "{display:none!important}");
    sheet.replaceSync(CLEAN);
    for (const rule of own) try { sheet.insertRule(rule, sheet.cssRules.length); } catch (e) { }
  }
  style();

  // ---- clean view
  let on = false, target = null;
  const seen = new Map();                        // element with a video in it -> {area, time}
  const area = (e) => { const r = e.getBoundingClientRect(); return r.width * r.height; };

  function player(v) {                           // the video with its own buttons around it
    let e = v;
    const limit = area(v) * 1.15;
    while (e.parentElement && e.parentElement !== document.body && e.parentElement !== document.documentElement
           && area(e.parentElement) <= limit) e = e.parentElement;
    return e;
  }
  function find() {
    if (on && target && target.isConnected && (target.tagName === "IFRAME" || target.matches("video") || target.querySelector("video"))) return target;
    let best = null, most = 40000;
    for (const v of document.querySelectorAll("video")) if (area(v) > most) { most = area(v); best = v; }
    if (best) best = player(best);
    for (const [e, x] of seen) {
      if (!e.isConnected || performance.now() - x.time > 4000) seen.delete(e);
      else if (Math.min(x.area, area(e)) > most) { most = x.area; best = e; }
    }
    return best;
  }
  function wipe() {
    document.querySelectorAll(".__ff_path,.__ff_target").forEach((e) => e.classList.remove("__ff_path", "__ff_target"));
    document.documentElement.classList.remove("__ff_on");
    target = null;
  }
  function apply(e) {
    if (e === target) return;
    wipe();
    target = e;
    e.classList.add("__ff_target");
    for (let p = e.parentElement; p; p = p.parentElement) p.classList.add("__ff_path");
    document.documentElement.classList.add("__ff_on");
    dispatchEvent(new Event("resize"));
  }
  function tick() {
    if (!document.documentElement) return;
    const e = find();
    if (e && !isTop) parent.postMessage({ __ffVideo: Math.round(area(e)) }, "*");
    if (on && e) apply(e);
    else if (target) wipe();
    if (isTop) say(on && !!e);
  }
  let said = null;
  function say(x) {
    if (x === said || !window.chrome || !window.chrome.webview) return;
    said = x;
    window.chrome.webview.postMessage(JSON.stringify({ view: x ? "clean" : "page" }));
  }
  function set(x) {
    on = x;
    if (isTop) { write("__ff_clean", x ? 1 : null); down({ look: "view", on: x }); }
    tick();
  }

  // ---- removing things by clicking them
  let picking = false, mark = null, pill = null, under = null;
  const trail = [];                              // top page: which frame removed something, in order

  function selector(e) {
    const plain = (x) => x && /^[A-Za-z][\w-]*$/.test(x) && !/\d{3}/.test(x);
    const one = (s) => { try { return document.querySelectorAll(s).length === 1; } catch (x) { return false; } };
    if (plain(e.id) && one("#" + e.id)) return { s: "#" + e.id, p: null };
    const c = [...e.classList].filter((x) => plain(x) && !x.startsWith("__ff")).slice(0, 3);
    const s = e.localName + c.map((x) => "." + x).join("");
    if (c.length && one(s)) return { s, p: null };
    const steps = [];
    for (let x = e; x && x !== document.documentElement; x = x.parentElement) {
      if (x !== e && plain(x.id) && one("#" + x.id)) { steps.unshift("#" + x.id); return { s: steps.join(">"), p: null }; }
      let n = 1;
      for (let y = x; (y = y.previousElementSibling);) if (y.localName === x.localName) n++;
      steps.unshift(x === document.body ? "body" : `${x.localName}:nth-of-type(${n})`);
    }
    return { s: steps.join(">"), p: location.pathname };   // only by position: not on other pages
  }
  const ui = (tag, css) => {
    const e = document.createElement(tag);
    e.className = "__ff_ui";
    Object.assign(e.style, css);
    return e;
  };
  function pick(x) {
    if (picking === x) return;
    picking = x;
    if (x && !mark) {
      mark = ui("div", { position: "fixed", zIndex: 2147483646, pointerEvents: "none", background: "rgba(232,88,72,.28)", outline: "2px solid #e85848", borderRadius: "3px" });
      document.documentElement.append(mark);
    } else if (!x && mark) { mark.remove(); mark = under = null; }
    if (isTop) { bar(x); down({ look: "pick", on: x }); }
  }
  function bar(x) {
    if (!x) { if (pill) pill.remove(); pill = null; return; }
    pill = ui("div", { position: "fixed", zIndex: 2147483647, left: "50%", bottom: "24px", transform: "translateX(-50%)", display: "flex", gap: "10px",
      alignItems: "center", padding: "10px 12px 10px 18px", background: "#1b1d22", color: "#eee", font: "15px Segoe UI, sans-serif", borderRadius: "24px", boxShadow: "0 6px 30px rgba(0,0,0,.5)" });
    pill.append("Click anything to remove it");
    for (const [name, what] of [["Undo", undo], ["Bring all back", all], ["Done", () => pick(false)]]) {
      const b = document.createElement("button");
      b.textContent = name;
      Object.assign(b.style, { font: "inherit", color: "#fff", background: name === "Done" ? "#3b6fe0" : "#343841", border: "0", borderRadius: "16px", padding: "6px 14px", cursor: "pointer" });
      b.onclick = what;
      pill.append(b);
    }
    document.documentElement.append(pill);
  }
  function undoHere() { gone.pop(); write("__ff_hide", gone.length ? gone : null); style(); }
  function undo() {
    const w = trail.pop();
    if (!w || w === window) { if (gone.length) undoHere(); } else w.postMessage({ __ffDown: { look: "undo" } }, "*");
  }
  function all() { gone = []; write("__ff_hide", null); style(); if (isTop) { trail.length = 0; down({ look: "all" }); } }
  const ours = (e) => e.target instanceof Element && e.target.closest(".__ff_ui");
  addEventListener("mousemove", (e) => {
    if (!picking || ours(e) || !(e.target instanceof Element)) return;
    under = e.target;
    const r = under.getBoundingClientRect();
    Object.assign(mark.style, { left: r.left + "px", top: r.top + "px", width: r.width + "px", height: r.height + "px" });
  }, true);
  for (const n of ["pointerdown", "mousedown", "pointerup", "mouseup", "click", "auxclick"])
    addEventListener(n, (e) => {
      if (!picking || ours(e)) return;
      e.preventDefault();
      e.stopImmediatePropagation();
      if (n !== "click" || !(e.target instanceof Element)) return;
      const x = e.target, big = innerWidth * innerHeight * 0.8;
      if (x === document.body || x === document.documentElement || x.matches("video") || seen.has(x) || x.querySelector("video") || [...seen.keys()].some((f) => x.contains(f)) || (area(x) > big && x.children.length > 3)) return;
      gone.push(selector(x));
      write("__ff_hide", gone);
      style();
      window.top.postMessage({ __ffGone: 1 }, "*");
    }, true);
  addEventListener("keydown", (e) => { if (picking && e.key === "Escape") { e.stopImmediatePropagation(); isTop ? pick(false) : window.top.postMessage({ __ffDone: 1 }, "*"); } }, true);

  // ---- messages: program -> top page -> frames
  function down(m) { for (let i = 0; i < window.length; i++) window[i].postMessage({ __ffDown: m }, "*"); }
  function told(m) {
    if (m.look === "view") set(!!m.on);
    else if (m.look === "pick") pick(!!m.on);
    else if (m.look === "undo") undoHere();
    else if (m.look === "all") all();
    if (!isTop && m.look !== "undo") down(m);
  }
  addEventListener("message", (e) => {
    const d = e.data;
    if (!d || typeof d !== "object") return;
    if (d.__ffDown && d.__ffDown.look && !isTop && e.source === parent || d.__ffDown && d.__ffDown.look === "undo" && e.source === window.top) told(d.__ffDown);
    else if (d.__ffVideo > 40000) {
      for (const f of document.querySelectorAll("iframe")) if (f.contentWindow === e.source) {
        if (!seen.has(f) && on) e.source.postMessage({ __ffDown: { look: "view", on: true } }, "*");
        seen.set(f, { area: d.__ffVideo, time: performance.now() });
      }
    } else if (d.__ffGone && isTop) trail.push(e.source);
    else if (d.__ffDone && isTop) pick(false);
  });
  if (isTop && window.chrome && window.chrome.webview)
    window.chrome.webview.addEventListener("message", (e) => {
      const m = e.data;
      if (m.look === "toggle") set(!on);
      else if (m.look === "remove") { if (!picking && on) set(false); pick(!picking); }
    });

  if (isTop && read("__ff_clean", 0)) on = true;
  setInterval(tick, 700);
  document.addEventListener("DOMContentLoaded", tick);
})();
