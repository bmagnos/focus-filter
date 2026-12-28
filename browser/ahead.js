// Runs in every page and frame of FocusFilter's own browser, before the page's scripts.
//
// Streams reach a player in small pieces some seconds before they are shown. Each piece is
// also given to a second, hidden and silent player ("scout") that runs a few seconds
// further ahead. What the scout shows now is what the viewer sees a moment later.
// If the player keeps too little in store, it is slowed down slightly until it has enough.
//
// Copy-protected video is left alone: nothing is copied or read there.
(() => {
  if (window.__ffAhead) return;
  Object.defineProperty(window, "__ffAhead", { value: true });
  const WANT = 5;          // seconds the scout should be ahead
  const KEEP = 20;         // seconds the scout keeps behind itself
  const sources = new Map();   // page's MediaSource -> scout
  let locked = false;

  class Scout {
    constructor(ms) {
      this.ms = ms;
      this.buffers = new Map();
      this.video = document.createElement("video");
      this.video.muted = true;
      this.own = new Native();
      this.own.__ff = true;
      this.video.src = URL.createObjectURL(this.own);
      this.url = null;
      this.why = "";
      this.shot = null; this.last = 0;
      const frame = (n, info) => {           // the picture and its exact time in the stream
        if (this.why) return;
        if (n - this.last > 105 && !locked) {
          this.last = n;
          try {
            pen.drawImage(this.video, 0, 0, 320, 180);
            this.shot = { at: +info.mediaTime.toFixed(3), picture: canvas.toDataURL("image/jpeg", 0.85).slice(23) };
          } catch (e) { this.why = "picture not readable"; }
        }
        this.video.requestVideoFrameCallback(frame);
      };
      this.video.requestVideoFrameCallback(frame);
      this.own.addEventListener("sourceopen", () => this.buffers.forEach((b) => b.open()));
    }
    // The sound of the scout, one second at a time, 16 kHz. It goes nowhere else: the scout
    // is not connected to the speakers. Browsers allow this once the viewer has clicked.
    listen() {
      if (this.ear || this.why || locked) return;
      if (!this.ctx) try { this.ctx = new AudioContext({ sampleRate: 16000 }); } catch (e) { this.ear = true; return; }
      if (this.ctx.state !== "running") {        // attaching it now would hold up the video
        if (!navigator.userActivation || navigator.userActivation.hasBeenActive) this.ctx.resume().catch(() => {});
        return;
      }
      const from = this.ctx.createMediaElementSource(this.video), tap = this.ctx.createScriptProcessor(1024, 2, 1);
      this.video.muted = false;                  // a muted player hands over silence
      let part = new Int16Array(16000), n = 0;
      this.video.addEventListener("seeking", () => { n = 0; });
      tap.onaudioprocess = (e) => {
        if (this.why || locked || this.video.paused || this.video.seeking) { n = 0; return; }
        const b = e.inputBuffer, l = b.getChannelData(0), r = b.numberOfChannels > 1 ? b.getChannelData(1) : l;
        for (let i = 0; i < l.length; i++) {
          part[n++] = Math.max(-1, Math.min(1, (l[i] + r[i]) / 2)) * 32767;
          if (n < part.length) continue;
          let s = "";
          const raw = new Uint8Array(part.buffer);
          for (let k = 0; k < raw.length; k += 8000) s += String.fromCharCode.apply(null, raw.subarray(k, k + 8000));
          this.said = { heard: +(this.video.currentTime - (l.length - i) / 16000).toFixed(3), sound: btoa(s) };
          n = 0;
          if (player) tell({ s: id, now: +player.currentTime.toFixed(3), ...this.said });
        }
      };
      from.connect(tap);
      tap.connect(this.ctx.destination);         // it only runs when connected; its output stays silent
      this.ear = tap;
    }
    stop(why) {
      this.why = why;
      if (this.ctx) this.ctx.close().catch(() => {});
      this.buffers.forEach((b) => (b.queue = []));
      this.video.removeAttribute("src");
      this.video.load();
    }
  }

  class Copy {               // of one SourceBuffer
    constructor(scout, type) {
      this.scout = scout; this.type = type; this.queue = []; this.sb = null;
      if (scout.own.readyState === "open") this.open();
    }
    open() {
      if (this.sb || locked) return;
      try {
        this.sb = scoutAdd.call(this.scout.own, this.type);
        this.sb.addEventListener("updateend", () => this.next());
        this.next();
      } catch (e) { this.scout.why = String(e); }
    }
    push(job) {
      if (locked || this.scout.why) return;
      this.queue.push(job);
      if (this.queue.length > 400) { this.scout.stop("fell behind"); return; }
      this.next();
    }
    next() {
      const sb = this.sb;
      if (!sb || sb.updating || !this.queue.length) return;
      const job = this.queue[0];
      try {
        job(sb);
        this.queue.shift();
        if (!sb.updating) this.next();
      } catch (e) {
        if (e.name === "QuotaExceededError") {
          const end = this.scout.video.currentTime - 2;
          if (end > 0) { remove.call(sb, 0, end); return; }
        }
        this.queue.shift();
        this.next();
      }
    }
  }

  const Native = window.MediaSource;
  if (!Native) return;
  const P = Native.prototype, B = window.SourceBuffer.prototype;
  const scoutAdd = P.addSourceBuffer, append = B.appendBuffer, remove = B.remove, abort = B.abort,
        change = B.changeType, makeUrl = URL.createObjectURL;
  const prop = (n) => Object.getOwnPropertyDescriptor(B, n);
  const offset = prop("timestampOffset"), mode = prop("mode");

  P.addSourceBuffer = function (type) {
    const sb = scoutAdd.call(this, type);
    if (!this.__ff && !locked) {
      let s = sources.get(this);
      if (!s) sources.set(this, (s = new Scout(this)));
      sb.__ffCopy = new Copy(s, type);
      s.buffers.set(sb, sb.__ffCopy);
    }
    return sb;
  };
  B.appendBuffer = function (data) {
    const c = this.__ffCopy;
    if (c && !locked && !c.scout.why) {
      const bytes = data instanceof ArrayBuffer ? data.slice(0)
        : data.buffer.slice(data.byteOffset, data.byteOffset + data.byteLength);
      const at = offset.get.call(this), how = mode.get.call(this);
      c.push((sb) => {
        if (mode.get.call(sb) !== how) mode.set.call(sb, how);
        if (offset.get.call(sb) !== at) offset.set.call(sb, at);
        append.call(sb, bytes);
      });
    }
    return append.apply(this, arguments);
  };
  B.changeType = function (type) {
    if (this.__ffCopy) this.__ffCopy.push((sb) => change.call(sb, type));
    return change.apply(this, arguments);
  };
  B.abort = function () {
    if (this.__ffCopy) this.__ffCopy.push((sb) => abort.call(sb));
    return abort.apply(this, arguments);
  };
  URL.createObjectURL = function (o) {
    const u = makeUrl.apply(this, arguments);
    if (sources.has(o)) sources.get(o).url = u;
    else if (o instanceof Native && !o.__ff) urls.set(o, u);
    return u;
  };
  const urls = new Map();
  document.addEventListener("encrypted", lock, true);
  function lock() {
    locked = true;
    sources.forEach((s) => s.stop("copy-protected"));
  }

  const canvas = document.createElement("canvas");
  canvas.width = 320; canvas.height = 180;
  const pen = canvas.getContext("2d", { willReadFrequently: true });
  const ahead = (v) => {
    for (let i = 0; i < v.buffered.length; i++)
      if (v.buffered.start(i) <= v.currentTime + 0.3 && v.buffered.end(i) > v.currentTime)
        return v.buffered.end(i) - v.currentTime;
    return 0;
  };
  let slowed = null;

  // ---- covering the video. The program answers with cuts: from this time on it is an ad,
  // or not. They are applied to the very frame, by the time of the frame on screen.
  const id = Math.random().toString(36).slice(2);
  let cuts = [], covered = false, cover = null, shown = null, next = null, player = null, mouseY = -1;

  function at(t) {
    let ad = false;
    for (const c of cuts) if (c.t <= t + 0.001) ad = c.ad;
    return ad;
  }
  function build() {
    cover = document.createElement("div");
    cover.popover = "manual";
    Object.assign(cover.style, { position: "fixed", inset: "auto", margin: "0", padding: "0", border: "0", background: "#000",
      color: "#ddd", overflow: "hidden", pointerEvents: "none", fontFamily: "Segoe UI, sans-serif", textAlign: "center",
      maxWidth: "none", maxHeight: "none", boxSizing: "border-box" });
    const c = document.createElement("canvas"), t = document.createElement("div"), n = document.createElement("div");
    cover.append(c, t, n);
    cover.parts = { c, t, n };
    document.documentElement.append(cover);
  }
  function place() {
    const full = document.fullscreenElement;
    const r = full ? { left: 0, top: 0, width: innerWidth, height: innerHeight } : player.getBoundingClientRect();
    const strip = Math.max(40, r.height * 0.12), low = mouseY > r.top + r.height - strip && mouseY < r.top + r.height;
    const key = [r.left, r.top, r.width, r.height, low, shown].join();
    if (cover.key === key) return;
    cover.key = key;
    const big = r.height > 500, { c, t, n } = cover.parts;
    Object.assign(cover.style, { left: r.left + "px", top: r.top + "px", width: r.width + "px", height: r.height + "px",
      clipPath: low ? `inset(0 0 ${strip}px 0)` : "none" });       // the player's own buttons
    Object.assign(t.style, { font: `600 ${big ? 22 : 15}px Segoe UI, sans-serif`, margin: "6px 5% 2px" });
    Object.assign(n.style, { font: `${big ? 17 : 12}px Segoe UI, sans-serif`, margin: "0 6% 8px", color: "#aaa" });
    t.textContent = shown ? shown.title : "";
    n.textContent = shown && r.height > 300 ? shown.note : "";
    const room = r.height - t.offsetHeight - n.offsetHeight - 24;
    if (shown && room > 40) {
      const k = Math.min(r.width / shown.image.width, room / shown.image.height);
      c.width = shown.image.width * k * devicePixelRatio;
      c.height = shown.image.height * k * devicePixelRatio;
      Object.assign(c.style, { width: shown.image.width * k + "px", height: shown.image.height * k + "px", margin: "4px auto 0", display: "block" });
      const g = c.getContext("2d");
      g.imageSmoothingQuality = "high";
      g.drawImage(shown.image, 0, 0, c.width, c.height);
    } else c.style.display = "none";
  }
  function apply(t) {
    const ad = !!player && at(t);
    if (ad !== covered) {
      covered = ad;
      tell({ mute: ad, s: id, now: +t.toFixed(3) });
      if (ad) {
        if (!cover) build();
        if (next) shown = next;
        cover.key = null;
        cover.showPopover();
      } else cover.hidePopover();
    }
    if (covered) place();
  }
  function follow(v) {
    if (player === v) return;
    player = v;
    cuts = [];
    const frame = (n, info) => {
      if (player !== v) return;
      apply(info.mediaTime);
      v.requestVideoFrameCallback(frame);
    };
    v.requestVideoFrameCallback(frame);
    v.addEventListener("seeking", () => { if (player === v && !v.paused) apply(v.currentTime); });
  }
  addEventListener("mousemove", (e) => { mouseY = e.clientY; }, true);
  document.addEventListener("mouseleave", () => { mouseY = -1; });
  document.addEventListener("fullscreenchange", () => {   // back on top of the full-screen element
    if (covered) { cover.hidePopover(); cover.showPopover(); cover.key = null; place(); }
  });

  async function told(m) {
    if (m.picture) {
      const b = Uint8Array.from(atob(m.picture), (x) => x.charCodeAt(0));
      next = { image: await createImageBitmap(new Blob([b], { type: "image/jpeg" })), title: m.title || "", note: m.note || "" };
    } else if (m.clear) { cuts = []; if (player) apply(player.currentTime); }
    else if (m.s === id && typeof m.cut === "number") {
      cuts = cuts.filter((c) => c.t < m.cut).slice(-20);
      cuts.push({ t: m.cut, ad: !!m.ad });
    }
  }
  addEventListener("message", (e) => { if (e.data && e.data.__ffDown) told(e.data.__ffDown); });
  if (window === window.top && window.chrome && window.chrome.webview) {
    const pass = (w, m) => { for (let i = 0; i < w.length; i++) { w[i].postMessage({ __ffDown: m }, "*"); pass(w[i], m); } };
    let last = null;                        // for frames that come later
    window.chrome.webview.addEventListener("message", (e) => {
      if (e.data.picture) last = e.data;
      told(e.data); pass(window, e.data);
    });
    addEventListener("message", (e) => { if (e.data && e.data.__ffHello && last && e.source) e.source.postMessage({ __ffDown: last }, "*"); });
  } else window.top.postMessage({ __ffHello: 1 }, "*");

  // The messages go through the top page, which can hand them to the program. They carry
  // only numbers and a small picture, and the program treats them as untrusted.
  function tell(m) { window.top.postMessage({ __ff: m }, "*"); }
  if (window === window.top)
    window.addEventListener("message", (e) => {
      if (e.data && e.data.__ff && window.chrome && window.chrome.webview)
        window.chrome.webview.postMessage(JSON.stringify(e.data.__ff));
    });

  setInterval(() => {
    if (player && !player.isConnected) { player = null; cuts = []; if (covered) apply(0); }
    let v = null;
    for (const x of document.querySelectorAll("video")) {
      const r = x.getBoundingClientRect();
      if (r.width * r.height > (v ? v.area : 40000)) { v = x; v.area = r.width * r.height; }
    }
    if (!v) return;
    follow(v);
    if (v.paused || covered) apply(v.currentTime);
    if (v.mediaKeys && !locked) lock();
    let s = null;
    sources.forEach((x, ms) => { if ((x.url || urls.get(ms)) === v.src || sources.size === 1) s = x; });
    const m = { s: id, store: +ahead(v).toFixed(2), lead: 0, playing: !v.paused, note: "",
                size: v.videoWidth + "x" + v.videoHeight };
    if (locked) m.note = "copy-protected";
    else if (!s) m.note = "no early look on this player";
    else if (s.why) m.note = s.why;
    else {
      const w = s.video;
      // Enough in store? If the player lets the viewer watch behind live, step back once:
      // that gives the head start at once. Otherwise, or if the player jumps back to live,
      // slow down slightly until there is enough.
      if (v.paused || covered) v.__ffPlayed = 0;
      else v.__ffPlayed = (v.__ffPlayed || 0) + 1;
      const back = v.currentTime - (WANT + 1 - m.store);
      const can = (a) => { for (let i = 0; i < a.length; i++) if (a.start(i) + 0.5 <= back && a.end(i) >= v.currentTime - 1) return true; return false; };
      if (v.__ffPlayed > 24 && !v.__ffBack && m.store > 0 && m.store < WANT - 0.5 && (can(v.buffered) || can(v.seekable))) {
        v.__ffBack = true;
        m.back = +(v.currentTime - back).toFixed(2);
        v.currentTime = back;
      }
      if (!v.paused && m.store < WANT && slowed !== v && m.store > 0 && v.playbackRate === 1) {
        slowed = v; v.playbackRate = 0.92;
      } else if (slowed === v && (m.store >= WANT + 0.7 || v.paused)) {
        v.playbackRate = 1; slowed = null;
      }
      s.listen();
      const target = v.currentTime + Math.max(0, Math.min(WANT, m.store - 0.4));
      if (w.readyState >= 1) {
        const off = w.currentTime - target;
        if (Math.abs(off) > 1.5) w.currentTime = target;
        else w.playbackRate = off > 0.15 ? 0.9 : off < -0.15 ? 1.1 : 1;
        if (v.paused !== w.paused) v.paused ? w.pause() : w.play().catch(() => {});
        m.lead = +(w.currentTime - v.currentTime).toFixed(2);
        for (const b of s.buffers.values())
          if (b.sb && !b.sb.updating && b.sb.buffered.length && b.sb.buffered.start(0) < v.currentTime - 2 * KEEP)
            b.push((sb) => remove.call(sb, 0, v.currentTime - KEEP));
        if (s.shot) { Object.assign(m, s.shot); s.shot = null; }
      }
    }
    m.now = +v.currentTime.toFixed(3);
    tell(m);
  }, 125);
})();
