"""
Shared pieces: finding the browser and its video, capture, the image model,
the black overlay (hidden from screen capture), mute control, hotkeys.
Live use is Windows only; the model and training parts also import on Linux
(mega/ trains on a rented GPU machine).
"""
import ctypes
import json
import os
import queue
import re
import time

import cv2
import numpy as np

import paintings
from paintings import HERE, USER_DIR

WINDOWS = hasattr(ctypes, "windll")
if WINDOWS:
    try:
        import tkinter as tk

        import mss
    except ImportError:      # the browser's detector is packed without them
        tk = mss = None
    # Real pixels everywhere, so Tk coordinates match the screen capture.
    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(2)
    except Exception:
        ctypes.windll.user32.SetProcessDPIAware()

DATA_DIR = os.path.join(USER_DIR, "data")
MODEL_PATH = os.path.join(HERE, "model.pt")
PREV_MODEL_PATH = os.path.join(HERE, "model_prev.pt")  # last good model (fallback)
REGION_PATH = os.path.join(USER_DIR, "region.json")

SAVE_WIDTH = 320    # frames are stored/processed at this width
IMG_SIZE = 224      # model input size
PREP_VERSION = 3    # bump when normalize_frame changes (invalidates feature caches)
BOTTLENECK = (192, 108)  # every frame is reduced to this before the model (16:9)
EMB_DIM = 960       # MobileNetV3-Large pooled feature size


# --------------------------------------------------------------- capture ---
class Capturer:
    def __init__(self, region):
        self.region = region
        self.sct = mss.mss()
        self.h = max(1, round(SAVE_WIDTH * region["height"] / region["width"]))

    def set_region(self, region):
        self.region = region
        self.h = max(1, round(SAVE_WIDTH * region["height"] / region["width"]))

    def grab(self):
        """Returns a small BGR frame (SAVE_WIDTH wide)."""
        img = np.array(self.sct.grab(self.region))[:, :, :3]
        return cv2.resize(img, (SAVE_WIDTH, self.h), interpolation=cv2.INTER_AREA)


# ------------------------------------------------------------ versioning ---
MODELS_DIR = os.path.join(HERE, "models")


def model_files(kind, exts=("onnx", "pt")):
    """models/<kind>_vN.* paths, best first: highest number, and for the same number
    the order of `exts`. (.onnx: what the live program runs, made from the .pt by
    tools/export_onnx.py; .pt: as trained, needs PyTorch.)"""
    if not os.path.isdir(MODELS_DIR):
        return []
    found = [(-int(m.group(1)), exts.index(m.group(2)), f) for f in os.listdir(MODELS_DIR)
             if (m := re.fullmatch(rf"{kind}_v(\d+)\.(\w+)", f)) and m.group(2) in exts]
    return [os.path.join(MODELS_DIR, f) for _, _, f in sorted(found)]


def latest_version(kind):
    """Path of the highest-numbered models/<kind>_vN.pt, or None."""
    return next(iter(model_files(kind, ("pt",))), None)


def have_torch():
    """Is PyTorch installed? (without loading it)"""
    from importlib.util import find_spec
    return find_spec("torch") is not None


def load_newest(paths, load_onnx, load_pt):
    """The first of `paths` that loads and fits this version of the code, as
    (model, path), or (None, None). The loaders return None for one that doesn't fit."""
    skipped = None
    for path in paths:
        name = os.path.basename(path)
        is_pt = not path.endswith(".onnx")
        if not os.path.exists(path):
            continue
        if is_pt and not have_torch():
            skipped = skipped or name
            continue
        try:
            model = (load_pt if is_pt else load_onnx)(path)
        except Exception as e:
            print(f"{name} doesn't load ({type(e).__name__}: {str(e)[:120]})")
            continue
        if model is None:
            continue
        if is_pt:
            print(f"{name} runs with PyTorch. For the packaged program: python tools/export_onnx.py")
        elif skipped:
            print(f"{skipped} is newer than {name} but needs PyTorch, or: python tools/export_onnx.py")
        return model, path
    if skipped:
        print(f"{skipped} needs PyTorch, which isn't installed.")
    return None, None


def save_versioned(src_path, kind):
    """Keep every trained model: copy `src_path` to models/<kind>_v<N>.pt with the
    next free N, and return that path. (model.pt / audio_model.pt stay the
    "current" copies.)"""
    import shutil
    os.makedirs(MODELS_DIR, exist_ok=True)
    nums = [int(m.group(1)) for f in os.listdir(MODELS_DIR)
            if (m := re.fullmatch(rf"{kind}_v(\d+)\.pt", f))]
    dst = os.path.join(MODELS_DIR, f"{kind}_v{max(nums, default=0) + 1}.pt")
    shutil.copyfile(src_path, dst)
    return dst


# ------------------------------------------------------------ cpu limits ---
def limit_cpu(share=2 / 3):
    """For batch jobs (train/mine/replay/audio): below-normal priority on only
    `share` of the cores (the upper ones), so the PC and a running run.py
    (normal priority) stay smooth."""
    total = os.cpu_count() or 2
    if not WINDOWS:
        return total  # a training machine: use all of it
    n = max(1, int(total * share))
    k = ctypes.windll.kernel32
    h = k.GetCurrentProcess()
    # below-normal: a live run.py (normal priority) always wins; idle was too
    # slow. Handle must be passed pointer-sized (64-bit).
    k.SetPriorityClass(ctypes.c_void_p(h), 0x4000)  # BELOW_NORMAL_PRIORITY_CLASS
    k.SetProcessAffinityMask(ctypes.c_void_p(h),
                             ctypes.c_size_t(((1 << n) - 1) << (total - n)))
    cv2.setNumThreads(n)
    os.environ["FOCUSFILTER_THREADS"] = str(n)  # read by Embedder
    return n


# ------------------------------------------------------------ field shots ---
OFF_FIELD = 0.15  # below this much turf-green, a game frame is an "off-field" shot


def field_fraction(bgr):
    """Share of the frame that looks like turf (green). Off-field game shots
    (crowd, sideline, bench, interviews) score low; the model finds those
    hardest because they look more like commercials."""
    hsv = cv2.cvtColor(cv2.resize(bgr, (160, 90), interpolation=cv2.INTER_AREA),
                       cv2.COLOR_BGR2HSV)
    h, s, v = hsv[:, :, 0], hsv[:, :, 1], hsv[:, :, 2]
    return float(((h >= 30) & (h <= 90) & (s >= 60) & (v >= 40)).mean())


# --------------------------------------------------------- normalization ---
def normalize_frame(bgr):
    """Make every source look alike before the model sees it, so it can't tell
    ads from games by framing: trim black letterbox/pillarbox bars (4:3 ads,
    a sloppily dragged capture box), then center-crop to 16:9. Used for
    training frames AND live captures, so both get identical treatment."""
    h, w = bgr.shape[:2]
    lit = cv2.cvtColor(bgr, cv2.COLOR_BGR2GRAY) > 24
    rows = np.flatnonzero(lit.mean(1) > 0.02)   # rows with real content
    cols = np.flatnonzero(lit.mean(0) > 0.02)
    if len(rows) and len(cols):
        y0, y1 = min(rows[0], int(h * 0.3)), max(rows[-1] + 1, int(h * 0.7))
        x0, x1 = min(cols[0], int(w * 0.3)), max(cols[-1] + 1, int(w * 0.7))
        bgr = bgr[y0:y1, x0:x1]   # never trims more than 30% per side (dark scenes)
        h, w = bgr.shape[:2]
    target = 16 / 9
    if w / h > target:
        cw = int(round(h * target))
        x = (w - cw) // 2
        bgr = bgr[:, x:x + cw]
    else:
        ch = int(round(w / target))
        y = (h - ch) // 2
        bgr = bgr[y:y + ch]
    # Sharpness bottleneck: squeeze every frame to the same low resolution, so a
    # crisp 1080p game and a soft 480p ad end up with equal detail and the model
    # can't use sharpness to tell which source a frame came from.
    return cv2.resize(bgr, BOTTLENECK, interpolation=cv2.INTER_AREA)


# ----------------------------------------------------------------- model ---
BACKBONES = {  # torchvision name -> pretrained weights
    "mobilenet_v3_large": "IMAGENET1K_V2",  # the original, frozen in video_v1-v3
    "efficientnet_b0": "IMAGENET1K_V1",
    "efficientnet_b2": "IMAGENET1K_V1",
    "convnext_tiny": "IMAGENET1K_V1",
}


def model_input(bgr):
    """Captured frame -> the RGB image the network gets (uint8, IMG_SIZE square)."""
    rgb = cv2.cvtColor(normalize_frame(bgr), cv2.COLOR_BGR2RGB)
    return cv2.resize(rgb, (IMG_SIZE, IMG_SIZE), interpolation=cv2.INTER_AREA)


def build_backbone(name="mobilenet_v3_large", pretrained=True):
    """Image -> feature vector network (the classifier layer removed)."""
    import torch
    import torchvision.models as tvm
    m = tvm.get_model(name, weights=BACKBONES[name] if pretrained else None)
    norm = [m.classifier[0]] if name.startswith("convnext") else []
    return torch.nn.Sequential(m.features, m.avgpool, *norm, torch.nn.Flatten())


class Embedder:
    """Image model used as a feature extractor. Plain Embedder() is the frozen
    pretrained MobileNetV3-Large; Embedder(checkpoint) uses the checkpoint's own
    fine-tuned network if it has one (models trained by mega/)."""

    def __init__(self, ck=None):
        import torch
        self.torch = torch
        self.device = "cuda" if torch.cuda.is_available() else "cpu"
        if self.device == "cpu":
            torch.set_num_threads(int(os.environ.get("FOCUSFILTER_THREADS", 0))
                                  or os.cpu_count() or 4)
        if ck and "net" in ck:
            self.net = build_backbone(ck["backbone"], pretrained=False)
            self.net.load_state_dict(ck["net"])  # stored as half precision
        else:
            self.net = build_backbone()
        self.net = self.net.eval().to(self.device)
        self.mean = np.array([0.485, 0.456, 0.406], dtype=np.float32)
        self.std = np.array([0.229, 0.224, 0.225], dtype=np.float32)

    def _prep(self, bgr):
        x = model_input(bgr)
        x = (x.astype(np.float32) / 255.0 - self.mean) / self.std
        return x.transpose(2, 0, 1)

    def embed(self, frames):
        with self.torch.inference_mode():
            t = self.torch.from_numpy(np.stack([self._prep(f) for f in frames]))
            return self.net(t.to(self.device)).cpu().numpy()


def make_head(dim=EMB_DIM):
    """Small classifier on top of the frozen features. Outputs a logit (ad)."""
    import torch.nn as nn
    return nn.Sequential(
        nn.Dropout(0.3), nn.Linear(dim, 256), nn.ReLU(),
        nn.Dropout(0.3), nn.Linear(256, 1))


def onnx_session(path, threads):
    """ONNX Runtime on the CPU. Its threads sleep between frames instead of spinning."""
    import onnxruntime as ort
    o = ort.SessionOptions()
    o.intra_op_num_threads, o.inter_op_num_threads = threads, 1
    o.add_session_config_entry("session.intra_op.allow_spinning", "0")
    return ort.InferenceSession(path, o, providers=["CPUExecutionProvider"])


class OnnxVideoModel:
    """Whole video model in one file: network, normalization and head."""

    def __init__(self, path):
        # more than 2 threads gain little on a network this small
        self.session = onnx_session(path, int(os.environ.get("FOCUSFILTER_THREADS", 0))
                                    or min(2, os.cpu_count() or 2))
        self.meta = self.session.get_modelmeta().custom_metadata_map

    def score(self, frame):
        """Ad probability of a captured BGR frame."""
        return float(self.session.run(None, {"image": model_input(frame)[None]})[0][0])


class TorchVideoModel:
    """The same from a .pt checkpoint (a model that was just trained)."""

    def __init__(self, ck):
        import torch
        self.torch = torch
        self.embedder = Embedder(ck)
        self.head = make_head(ck["dim"])
        self.head.load_state_dict(ck["head"])
        self.head.eval()

    def score(self, frame):
        with self.torch.inference_mode():
            x = self.torch.from_numpy(self.embedder.embed([frame]))
            return self.torch.sigmoid(self.head(x)).item()


def load_video_model(path=None):
    """The video model run.py uses, or None: `path`, else the newest version, else
    model.pt, else the previous one. Has score(frame) -> ad probability."""
    def from_onnx(p):
        m = OnnxVideoModel(p)
        return m if m.meta.get("prep") == str(PREP_VERSION) else None

    def from_pt(p):
        import torch
        ck = torch.load(p, map_location="cpu")
        return TorchVideoModel(ck) if ck.get("prep") == PREP_VERSION else None

    model, used = load_newest([path] if path else [*model_files("video"), MODEL_PATH, PREV_MODEL_PATH],
                              from_onnx, from_pt)
    if model:
        print(f"Video model: {os.path.basename(used)}")
    return model


# ------------------------------------------------------------- decisions ---
class AdGate:
    """Turns noisy per-frame ad probabilities into stable on/off decisions.

    - averages the predictions from the last `window_s` SECONDS (by timestamp,
      so a slow PC checking fewer times per second doesn't stretch it out)
    - hysteresis: blacks out at avg >= on, restores only at avg <= off
    - dwell times: stays blacked out >= min_ad_s and shown >= min_game_s
      after any switch, so a few odd frames can't make it flicker
    Shared by run.py (live) and replay.py (offline test), so what replay
    measures is exactly what run.py does."""

    def __init__(self, on=0.85, off=0.35, window_s=3.0, min_ad_s=10.0, min_game_s=6.0,
                 fast_after_s=90.0, fast_min=0.9):
        import collections
        self.on, self.off, self.window_s = on, off, window_s
        self.min_ad_s, self.min_game_s = min_ad_s, min_game_s
        # fast path: after a long stretch of game, a half-window of uniformly
        # confident ad scores is enough (~50% faster blackout)
        self.fast_after_s, self.fast_min = fast_after_s, fast_min
        self.probs = collections.deque()  # (time, prob)
        self.fprobs = collections.deque()  # (time, fast-path prob)
        self.started = None  # time of the first sample since the last reset
        self.ad, self.since, self.lock_until = False, -1e9, 0.0

    @property
    def avg(self):
        return float(np.mean([p for _, p in self.probs])) if self.probs else 0.0

    def update(self, p, now, fast_p=None):
        """Feed one prediction. Returns True if the state flipped. fast_p (default p)
        is what the fast path looks at: run.py passes the video score there, so
        audio's slower reaction can't hold back a clear-cut blackout."""
        self.probs.append((now, p))
        self.fprobs.append((now, p if fast_p is None else fast_p))
        while self.probs[0][0] < now - self.window_s:
            self.probs.popleft()
        while self.fprobs[0][0] < now - self.window_s:
            self.fprobs.popleft()
        if self.started is None:
            self.started = now
        if now < self.lock_until:
            return False
        held = now - self.since
        half = self.window_s / 2
        if (not self.ad and held >= self.fast_after_s and now - self.started >= half * 0.9
                and all(q >= self.fast_min for t, q in self.fprobs if t >= now - half)):
            self.ad, self.since = True, now
            return True
        # otherwise need a (nearly) full window of evidence before deciding
        if now - self.started < self.window_s * 0.9:
            return False
        if not self.ad and self.avg >= self.on and held >= self.min_game_s:
            self.ad, self.since = True, now
            return True
        if self.ad and self.avg <= self.off and held >= self.min_ad_s:
            self.ad, self.since = False, now
            return True
        return False

    def force(self, ad, now, lock_s=0.0):
        """Manual override (F9 / pause): set the state and ignore the model a while."""
        self.ad, self.since, self.lock_until = ad, now, now + lock_s
        self.probs.clear()
        self.fprobs.clear()
        self.started = None


class BreakTracker:
    """Timing-aware alternative to AdGate: a hidden semi-Markov model that tracks,
    once a second, P(state, seconds since the last switch) for state in {game, ad}.

    - Switch chances depend on elapsed time ("hazard"): a break is unlikely 1 min
      into play but likely after ~10-15 min; play is very likely back after
      ~2-3 min of ads. Durations are log-normal (median, spread), fit from
      labeled broadcasts (fit_durations) or the defaults below.
    - Each second's averaged score is evidence, tempered by `temp` because
      neighbouring seconds aren't independent.
    - decision: ad when P(ad) >= on (enter) / stays until P(ad) <= off.
    """

    def __init__(self, game_med=480.0, game_sd=0.6, ad_med=150.0, ad_sd=0.35,
                 temp=0.5, on=0.5, off=0.5, max_game=2400, max_ad=600):
        self.temp, self.on, self.off = temp, on, off
        self.h = {0: self._hazard(game_med, game_sd, max_game),
                  1: self._hazard(ad_med, ad_sd, max_ad)}
        # alpha[s][d]: P(state s, d seconds in it); start: game, unknown elapsed time
        g = np.ones(max_game) / max_game
        self.alpha = {0: g * 0.95, 1: np.ones(max_ad) / max_ad * 0.05}
        self.ad = False
        self.p_ad = float(self.alpha[1].sum())
        self._acc, self._sec = [], None

    @staticmethod
    def _hazard(median, sd, n):
        """Discrete-time hazard h(d) = P(switch at d | lasted d) for a log-normal duration."""
        from math import erf, log, sqrt
        d = np.arange(n + 1, dtype=np.float64) + 0.5
        cdf = np.array([0.5 * (1 + erf((log(x) - log(median)) / (sd * sqrt(2)))) for x in d])
        surv = 1 - cdf[:-1]
        h = (cdf[1:] - cdf[:-1]) / np.maximum(surv, 1e-9)
        h = np.clip(h, 1e-6, 0.5)
        h[-1] = 0.5  # don't stay forever at the cap
        return h

    def _step(self, p):
        """One second of evidence p (mean ad prob over that second)."""
        p = min(max(p, 1e-3), 1 - 1e-3)
        llr = self.temp * np.clip(np.log(p / (1 - p)), -6, 6)  # log L(ad)/L(game)
        a0, a1 = self.alpha[0], self.alpha[1]
        sw0, sw1 = float((a0 * self.h[0]).sum()), float((a1 * self.h[1]).sum())
        n0, n1 = np.empty_like(a0), np.empty_like(a1)
        n0[1:], n0[0] = a0[:-1] * (1 - self.h[0][:-1]), sw1      # stay in game / ad->game
        n0[-1] += a0[-1] * (1 - self.h[0][-1])
        n1[1:], n1[0] = a1[:-1] * (1 - self.h[1][:-1]), sw0      # stay in ad / game->ad
        n1[-1] += a1[-1] * (1 - self.h[1][-1])
        n1 *= np.exp(llr / 2)
        n0 *= np.exp(-llr / 2)
        z = n0.sum() + n1.sum()
        self.alpha = {0: n0 / z, 1: n1 / z}
        self.p_ad = float(self.alpha[1].sum())

    def update(self, p, now):
        """Feed a prediction (any rate). Returns True if the decision flipped.
        Evidence is averaged per whole second, then the model steps."""
        sec = int(now)
        if self._sec is None:
            self._sec = sec
        if sec != self._sec:
            if self._acc:
                for _ in range(min(sec - self._sec, 5)):  # catch up after a stall
                    self._step(float(np.mean(self._acc)))
            self._acc, self._sec = [], sec
        self._acc.append(p)
        was = self.ad
        if not self.ad and self.p_ad >= self.on:
            self.ad = True
        elif self.ad and self.p_ad <= self.off:
            self.ad = False
        return self.ad != was

    @property
    def avg(self):  # for status lines (same name as AdGate)
        return self.p_ad

    def force(self, ad, now, lock_s=0.0):
        """F9/F8: snap to a known state with the clock reset."""
        s = 1 if ad else 0
        self.alpha = {0: np.zeros_like(self.alpha[0]), 1: np.zeros_like(self.alpha[1])}
        self.alpha[s][0] = 1.0
        self.ad, self.p_ad = bool(ad), float(s)
        self._acc, self._sec = [], int(now)


class TimedGate:
    """AdGate + break timing as ADDITIONAL EVIDENCE (never a veto or override).
    BreakTracker (semi-Markov, log-normal play/break durations) gives P(ad) from
    timing plus recent history; its log-odds times `weight`, clipped to
    [-down, +up], are added to every score's log-odds before AdGate sees it
    (pulling down is capped harder so an obvious break isn't delayed). A clear
    0.99 still blacks out at once; a borderline 0.88 two minutes after the last
    break is pulled under the threshold; mid-break dips are pulled up.
    Real 2008 TV broadcast (broadcasts/tv_2008.json, 8 Hz, game time only):
      plain AdGate:  ads covered 91.8%, game blacked 15.4%, false blackouts 105
      this:          ads covered 97.2%, game blacked 10.2%, false blackouts 50
    and a clear break (video+audio ~1.0) still blacks out within 1 s. A harder
    down cap (4.5) gives 26 false blackouts but delays such breaks ~3 s; the
    old veto version could too. `python eval_timing.py` (needs broadcasts/tv_2008.npz)."""

    def __init__(self, gate, tracker=None, weight=1.5, down=2.0, up=4.5):
        self.g = gate
        self.bt = tracker or BreakTracker(temp=0.3)
        self.weight, self.down, self.up = weight, down, up

    @property
    def ad(self):
        return self.g.ad

    @property
    def avg(self):
        return self.g.avg

    def adjust(self, p):
        """Score with the timing evidence added (log-odds)."""
        if p is None:
            return None
        q = min(max(self.bt.p_ad, 1e-4), 1 - 1e-4)
        off = float(np.clip(self.weight * np.log(q / (1 - q)), -self.down, self.up))
        p = min(max(p, 1e-3), 1 - 1e-3)
        return float(1 / (1 + np.exp(-(np.log(p / (1 - p)) + off))))

    def update(self, p, now, fast_p=None):
        self.bt.update(p, now)                 # tracker sees the raw score
        return self.g.update(self.adjust(p), now, fast_p=self.adjust(fast_p))

    def force(self, ad, now, lock_s=0.0):
        self.g.force(ad, now, lock_s)
        self.bt.force(ad, now)


def fit_durations(segments):
    """Log-normal (median, spread) from a list of durations in seconds."""
    x = np.log(np.asarray(segments, np.float64))
    return float(np.exp(x.mean())), float(max(x.std(), 0.1))


# ---------------------------------------------------------- browser window ---
class _RECT(ctypes.Structure):
    _fields_ = [("left", ctypes.c_long), ("top", ctypes.c_long),
                ("right", ctypes.c_long), ("bottom", ctypes.c_long)]


class _POINT(ctypes.Structure):
    _fields_ = [("x", ctypes.c_long), ("y", ctypes.c_long)]


def _win_text(hwnd):
    buf = ctypes.create_unicode_buffer(512)
    ctypes.windll.user32.GetWindowTextW(hwnd, buf, 512)
    return buf.value


def _win_class(hwnd):
    buf = ctypes.create_unicode_buffer(256)
    ctypes.windll.user32.GetClassNameW(hwnd, buf, 256)
    return buf.value


def _root_at(x, y):
    u = ctypes.windll.user32
    return u.GetAncestor(u.WindowFromPoint(_POINT(x, y)), 2)  # GA_ROOT


OURS = set()  # FocusFilter's own window: hidden from the capture, so it may lie over the video


def _page_at(x, y, overlay_hwnd=None):
    """The window at a screen point, looking through the overlay and our own window."""
    root = _root_at(x, y)
    if root and (root == overlay_hwnd or root in OURS):
        root = _below(root, x, y)
    return root


BROWSERS = {"firefox.exe", "chrome.exe", "msedge.exe", "brave.exe", "opera.exe",
            "vivaldi.exe", "chromium.exe", "librewolf.exe", "waterfox.exe", "zen.exe", "arc.exe"}


def _exe_name(hwnd):
    """Program a window belongs to, e.g. "firefox.exe" ("" if unknown)."""
    k, pid = ctypes.windll.kernel32, ctypes.c_ulong()
    ctypes.windll.user32.GetWindowThreadProcessId(ctypes.c_void_p(hwnd), ctypes.byref(pid))
    k.OpenProcess.restype = ctypes.c_void_p
    ph = k.OpenProcess(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
    if not ph:
        return ""
    buf, n = ctypes.create_unicode_buffer(1024), ctypes.c_ulong(1024)
    ok = k.QueryFullProcessImageNameW(ctypes.c_void_p(ph), 0, buf, ctypes.byref(n))
    k.CloseHandle(ctypes.c_void_p(ph))
    return os.path.basename(buf.value).lower() if ok else ""


def _below(hwnd, x, y):
    """The first visible window under `hwnd` at a screen point."""
    u, r = ctypes.windll.user32, _RECT()
    h = u.GetWindow(hwnd, 2)  # GW_HWNDNEXT
    while h:
        if (h not in OURS and u.IsWindowVisible(h) and not u.IsIconic(h) and not _cloaked(h)
                and not u.GetWindowLongW(h, -20) & 0x20  # click-through
                and u.GetWindowRect(h, ctypes.byref(r))
                and r.left <= x < r.right and r.top <= y < r.bottom):
            return h
        h = u.GetWindow(h, 2)
    return None


def is_browser(hwnd):
    """By program, not window class: Electron apps (Discord, VS Code...)
    use the same window class as Chrome."""
    return bool(hwnd) and _exe_name(hwnd) in BROWSERS


def _cloaked(hwnd):
    """True for windows Windows hides itself (other virtual desktop, suspended app)."""
    v = ctypes.c_int(0)
    ctypes.windll.dwmapi.DwmGetWindowAttribute(ctypes.c_void_p(hwnd), 14, ctypes.byref(v), 4)
    return bool(v.value)


def browser_windows():
    """Open browser windows, topmost first (minimized ones left out)."""
    u, found = ctypes.windll.user32, []

    @ctypes.WINFUNCTYPE(ctypes.c_bool, ctypes.c_void_p, ctypes.c_void_p)
    def cb(hwnd, _):
        if (u.IsWindowVisible(hwnd) and not u.IsIconic(hwnd) and _win_text(hwnd)
                and not _cloaked(hwnd) and is_browser(hwnd)):
            cr = _client_rect(hwnd)
            if cr and cr[2] >= 200 and cr[3] >= 150:  # skip tiny popups
                found.append(hwnd)
        return True
    u.EnumWindows(cb, 0)
    return found


def _client_rect(hwnd):
    u, r, p = ctypes.windll.user32, _RECT(), _POINT(0, 0)
    if not u.GetClientRect(hwnd, ctypes.byref(r)) or not u.ClientToScreen(hwnd, ctypes.byref(p)):
        return None
    return p.x, p.y, r.right, r.bottom


class _MONITORINFO(ctypes.Structure):
    _fields_ = [("cbSize", ctypes.c_ulong), ("rcMonitor", _RECT),
                ("rcWork", _RECT), ("dwFlags", ctypes.c_ulong)]


def _monitor_rect(hwnd):
    """(left, top, width, height) of the monitor the window is on."""
    u = ctypes.windll.user32
    u.MonitorFromWindow.restype = ctypes.c_void_p
    mon = u.MonitorFromWindow(hwnd, 2)  # MONITOR_DEFAULTTONEAREST
    mi = _MONITORINFO()
    mi.cbSize = ctypes.sizeof(_MONITORINFO)
    if not mon or not u.GetMonitorInfoW(ctypes.c_void_p(mon), ctypes.byref(mi)):
        return None
    r = mi.rcMonitor
    return r.left, r.top, r.right - r.left, r.bottom - r.top


class BrowserTarget:
    """The video area, remembered relative to the browser window (Firefox,
    Chrome, Edge...) so the capture box and overlay follow the window when it
    moves or resizes. Only ever attaches to an open browser window; with none
    open, hwnd is None, region() is None and run.py sits idle."""

    def __init__(self, info):
        self.info = info
        self.known = {info["hwnd"]: info["rel"]} if info.get("hwnd") and info.get("rel") else {}
        self.hwnd, self._looked = None, -1e9
        self.refresh()

    def refresh(self, every_s=1.0):
        """Keep the current window while it exists; otherwise look for an open
        browser (at most once per every_s). True if it attached to a new one."""
        u = ctypes.windll.user32
        if self.hwnd and u.IsWindow(self.hwnd):
            return False
        self.hwnd = None
        if time.time() - self._looked < every_s:
            return False
        self._looked = time.time()
        self._attach(self._find())
        return self.hwnd is not None

    def _attach(self, hwnd):
        # another window: where its video was if it's been watched before, else unknown
        self.info["rel"] = self.known.get(hwnd)
        self.hwnd = hwnd

    def switch_to_visible(self, overlay_hwnd=None):
        """Our window isn't showing: attach to another browser window that is on
        screen, if there is one. True if it switched."""
        for w in browser_windows():
            cr = _client_rect(w)
            if w == self.hwnd or not cr:
                continue
            x, y = cr[0] + cr[2] // 2, cr[1] + cr[3] // 2
            if _page_at(x, y, overlay_hwnd) == w:
                self._attach(w)
                return True
        return False

    @property
    def located(self):
        """Do we know where the video is in this window? (fullscreen: everywhere)"""
        return self.info.get("rel") is not None or self.is_fullscreen()

    def try_next(self):
        """No video found here: move on to the next open browser window."""
        wins = sorted(browser_windows())  # fixed order, so every window gets a turn
        if wins:
            later = [w for w in wins if self.hwnd is not None and w > self.hwnd]
            self._attach((later or wins)[0])

    def _find(self):
        u = ctypes.windll.user32
        h = self.info.get("hwnd")
        if h and u.IsWindow(h) and is_browser(h):
            return h
        # browser restarted: the same kind of browser first, then any, topmost first
        wins = browser_windows()
        same = [w for w in wins if _win_class(w) == self.info.get("cls")]
        return (same or wins or [None])[0]

    @property
    def name(self):
        return _win_text(self.hwnd) if self.hwnd else "no browser open"

    def region(self):
        """Current capture box, or None if the browser is minimized/closed."""
        u = ctypes.windll.user32
        if not self.hwnd or not u.IsWindow(self.hwnd) or u.IsIconic(self.hwnd):
            return None
        cr = _client_rect(self.hwnd)
        if not cr or cr[2] < 50 or cr[3] < 50:
            return None
        # Fullscreen (F11 or the player's fullscreen button): the browser fills
        # its monitor and the video fills the browser, so watch the whole thing.
        mon = _monitor_rect(self.hwnd)
        if mon and all(abs(a - b) <= 2 for a, b in zip(cr, mon)):
            return {"left": mon[0], "top": mon[1], "width": mon[2], "height": mon[3]}
        if self.info.get("rel") is None:  # video not found yet: the whole page
            return {"left": cr[0], "top": cr[1], "width": cr[2], "height": cr[3]}
        fx, fy, fw, fh = self.info["rel"]
        return {"left": cr[0] + round(fx * cr[2]), "top": cr[1] + round(fy * cr[3]),
                "width": max(50, round(fw * cr[2])), "height": max(50, round(fh * cr[3]))}

    def on_screen(self, region, overlay_hwnd=None):
        """True if the middle of the video is really visible: False when another
        app or the desktop is there (the overlay itself is looked through)."""
        if not self.hwnd:
            return False
        x, y = (region["left"] + region["width"] // 2, region["top"] + region["height"] // 2)
        return _page_at(x, y, overlay_hwnd) == self.hwnd

    def hidden_cells(self, cl, overlay_hwnd=None, nx=32, ny=20):
        """Grid (ny x nx) over the browser page: True where another window covers it."""
        out = np.zeros((ny, nx), bool)
        for j in range(ny):
            for i in range(nx):
                x = cl["left"] + int((i + 0.5) * cl["width"] / nx)
                y = cl["top"] + int((j + 0.5) * cl["height"] / ny)
                out[j, i] = _page_at(x, y, overlay_hwnd) != self.hwnd
        return out

    def forget_video(self):
        """The video is no longer where it was: it has to be found again."""
        self.info["rel"] = None
        self.known.pop(self.hwnd, None)

    def client(self):
        """The browser's content area on screen (mss dict), or None."""
        if not self.hwnd or ctypes.windll.user32.IsIconic(self.hwnd):
            return None
        cr = _client_rect(self.hwnd)
        if not cr or cr[2] < 50 or cr[3] < 50:
            return None
        return {"left": cr[0], "top": cr[1], "width": cr[2], "height": cr[3]}

    def is_fullscreen(self):
        cr, mon = _client_rect(self.hwnd) if self.hwnd else None, _monitor_rect(self.hwnd)
        return bool(cr and mon and all(abs(a - b) <= 2 for a, b in zip(cr, mon)))

    def adopt(self, video, client):
        """Remember a newly found video box (screen coords) relative to the window."""
        self.info["rel"] = [(video["left"] - client["left"]) / client["width"],
                            (video["top"] - client["top"]) / client["height"],
                            video["width"] / client["width"], video["height"] / client["height"]]
        self.known[self.hwnd] = self.info["rel"]
        self.info["abs"] = video
        self.info.update(hwnd=self.hwnd, cls=_win_class(self.hwnd), title=_win_text(self.hwnd))
        os.makedirs(os.path.dirname(REGION_PATH), exist_ok=True)
        with open(REGION_PATH, "w") as f:
            json.dump(self.info, f, indent=2)


def overlap(a, b):
    """(intersection / union, share of b inside a) of two boxes (mss dicts)."""
    w = min(a["left"] + a["width"], b["left"] + b["width"]) - max(a["left"], b["left"])
    h = min(a["top"] + a["height"], b["top"] + b["height"]) - max(a["top"], b["top"])
    inter = max(0, w) * max(0, h)
    aa, bb = a["width"] * a["height"], b["width"] * b["height"]
    return inter / (aa + bb - inter), inter / bb


def touches(hidden, box, cl):
    """Is any of `box` (screen coords), or the edge right around it, covered? Then only
    part of the video can be seen and its size would be measured wrong."""
    ny, nx = hidden.shape
    cw, ch = cl["width"] / nx, cl["height"] / ny
    x, y = box["left"] - cl["left"], box["top"] - cl["top"]
    i0, i1 = int(x / cw - 0.5), int((x + box["width"]) / cw + 0.5)
    j0, j1 = int(y / ch - 0.5), int((y + box["height"]) / ch + 0.5)
    return bool(hidden[max(0, j0):j1 + 1, max(0, i0):i1 + 1].any())


def window_at(x, y):
    """Title (or program) of the window at a screen point, for messages."""
    h = _root_at(x, y)
    return (_win_text(h) or _exe_name(h) or "another window")[:60] if h else "another window"


def minimize_own_console():
    """The window FocusFilter.exe or start.bat opens tends to land right on top of the
    video. Minimize it, but only if it is ours alone: a terminal the user opened and
    typed the command in is left as it is. Returns a function that brings it back."""
    import psutil
    k, u = ctypes.windll.kernel32, ctypes.windll.user32
    k.GetConsoleWindow.restype = ctypes.c_void_p
    hwnd = k.GetConsoleWindow()
    buf = (ctypes.c_ulong * 64)()
    pids = list(buf[:min(k.GetConsoleProcessList(buf, 64), 64)])
    started = False
    try:
        for pid in pids:
            p = psutil.Process(pid)
            name, line = p.name().lower(), " ".join(p.cmdline()).lower()
            if name == "focusfilter.exe" or "start.ps1" in line or "start.bat" in line:
                started = True
            elif not name.startswith("python"):
                return lambda: None  # someone's own terminal
    except psutil.Error:
        return lambda: None
    if not hwnd or not started:
        return lambda: None
    u.ShowWindow(ctypes.c_void_p(hwnd), 7)  # SW_SHOWMINNOACTIVE
    return lambda: u.ShowWindow(ctypes.c_void_p(hwnd), 4)  # SW_SHOWNOACTIVATE


class AppWindow:
    """The window of FocusFilter.exe, when it started us (launcher/FocusFilter.cs). It
    reads our "@ui <state>" lines; its buttons arrive as named events. If it is gone,
    however that happened, poll() says "quit", so the sound never stays off."""

    def __init__(self):
        k, pid = ctypes.windll.kernel32, os.environ.get("FOCUSFILTER_UI", "")
        self.on, self.last, self.events = pid.isdigit(), None, {}
        if not self.on:
            return
        k.OpenProcess.restype = k.OpenEventW.restype = ctypes.c_void_p
        SYNCHRONIZE = 0x100000
        self.process = k.OpenProcess(SYNCHRONIZE, False, int(pid))
        for name in ("pause", "wrong", "quit"):
            self.events[name] = k.OpenEventW(SYNCHRONIZE, False, f"Local\\FocusFilter-{pid}-{name}")
        hwnd = os.environ.get("FOCUSFILTER_UI_HWND", "")
        if hwnd.isdigit():
            OURS.add(int(hwnd))

    def say(self, state):
        if self.on and state != self.last:
            self.last = state
            print("@ui " + state, flush=True)

    def poll(self):
        """Buttons pressed since the last call, as hotkey names or "quit"."""
        if not self.on:
            return []

        def hit(h):
            return bool(h) and ctypes.windll.kernel32.WaitForSingleObject(ctypes.c_void_p(h), 0) == 0
        out = [key for name, key in (("pause", "f8"), ("wrong", "f9"), ("quit", "quit"))
               if hit(self.events[name])]
        if not self.process or hit(self.process):
            out.append("quit")
        return out


class FreezeCheck:
    """Has the video stopped (buffering, stream down, paused, or no video at all)?

    Still = almost no pixel changed for a while. A small moving part, like a loading
    spinner, doesn't count as moving. An ad can also show a still picture for a few
    seconds, but then its sound goes on, so silence makes it certain sooner."""

    STILL_S = {True: 3.0, None: 6.0, False: 20.0}  # silent: yes, not known, no
    BACK_S = 1.0  # moving again for this long: it's back
    EVERY_S, DIFF, SHARE = 0.5, 8, 0.02

    def __init__(self):
        self.reset(0.0)

    def reset(self, now):
        self.ref, self.at, self.frozen = None, now, False
        self.last_move, self.moving_since = now, None

    def still_for(self, now):
        return now - self.last_move

    def update(self, frame, now, silent):
        """frame: small BGR capture of the video. Returns True while it is frozen."""
        if self.ref is not None and now - self.at < self.EVERY_S:
            return self.frozen
        g = cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY).astype(np.int16)
        moved = (self.ref is None or self.ref.shape != g.shape
                 or float((np.abs(g - self.ref) > self.DIFF).mean()) > self.SHARE)
        self.ref, self.at = g, now
        if moved:
            self.last_move = now
            self.moving_since = self.moving_since if self.moving_since is not None else now
            if self.frozen and now - self.moving_since >= self.BACK_S:
                self.frozen = False
        else:
            self.moving_since = None
            if self.still_for(now) >= self.STILL_S[silent]:
                self.frozen = True
        return self.frozen


def find_video_rect(frames, min_frac=0.08):
    """Given ~1 s of small grayscale captures of the whole browser area, return
    (x, y, w, h) of the biggest area that's changing (the playing video), in the
    frames' pixel coordinates, or None if nothing clearly moves (paused, static)."""
    if len(frames) < 2 or len({f.shape for f in frames}) != 1:
        return None  # window changed size mid-probe: try again later
    sd = np.stack(frames).astype(np.float32).std(axis=0)
    mask = sd > 6
    H, W = mask.shape

    def longest_run(on):  # (start, end) of the longest run of True
        best, start = (0, 0), None
        for i, v in enumerate(list(on) + [False]):
            if v and start is None:
                start = i
            elif not v and start is not None:
                if i - start > best[1] - best[0]:
                    best = (start, i)
                start = None
        return best

    # plain numpy (OpenCV's connected components crashed live): the video is the
    # longest band of moving columns, then the longest band of moving rows in it
    def smooth(v):  # bridge small calm stretches inside the video
        return np.convolve(v, np.ones(15) / 15, mode="same")
    cols = smooth(mask.mean(0))
    x0, x1 = longest_run(cols > 0.15 * cols.max()) if cols.max() > 0 else (0, 0)
    if x1 - x0 < 8:
        return None
    rows = smooth(mask[:, x0:x1].mean(1))
    y0, y1 = longest_run(rows > 0.15 * rows.max())
    w, h = x1 - x0, y1 - y0
    if h < 8:
        return None
    # players are 16:9 and the width is the reliable measurement (calm areas of
    # the picture shrink the moving-rows band), so snap the height to it
    h16 = int(round(w * 9 / 16))
    if 0.5 * h16 <= h <= 1.15 * h16:
        cy = (y0 + y1) / 2
        y0 = int(round(min(max(cy - h16 / 2, 0), H - h16))) if h16 <= H else 0
        y1, h = y0 + min(h16, H), min(h16, H)
    area = float(mask[y0:y1, x0:x1].sum())
    if w * h < min_frac * W * H or area < 0.25 * w * h or w < 2 * h / 3:
        return None  # too small, too sparse, or a tall strip (chat, ticker): not a video
    if h > 1.15 * h16 and not 1.25 <= w / h <= 1.42:
        return None  # neither 16:9 nor 4:3: a page being scrolled or loaded
    # a video changes all the time, a page that loads or jumps only now and then
    box = np.stack(frames)[:, y0:y0 + h, x0:x0 + w].astype(np.int16)
    busy = (np.abs(np.diff(box, axis=0)) > 3).mean(axis=(1, 2)) > 0.02
    if busy.mean() < 0.6:
        return None
    return x0, y0, w, h


def load_target(forget=False):
    """The browser window and video area from last time, if any. Never asks anything:
    whatever isn't known is found by watching the screen."""
    info = {}
    if not forget and os.path.exists(REGION_PATH):
        try:
            with open(REGION_PATH) as f:
                info = json.load(f)
        except ValueError:
            pass  # damaged file: find the video again
    try:  # anything odd in it: find the video again
        x, y, w, h = (float(v) for v in info["rel"])
        ok = -0.5 < x < 1 and -0.5 < y < 1 and 0 < w <= 2 and 0 < h <= 2 and isinstance(info.get("hwnd", 0), int)
    except (TypeError, ValueError, KeyError):
        ok = False
    return BrowserTarget(info if ok else {})


def wait_for_video():
    """Wait until a video plays in a browser window on screen; returns its box (mss)."""
    target, last = load_target(forget=True), None
    with mss.mss() as sct:
        while True:
            target.refresh()
            cl = target.client()
            found = None
            if cl and target.on_screen(cl):
                frames = []
                for _ in range(8):
                    img = np.array(sct.grab(cl))[:, :, :3]
                    img = cv2.resize(img, (320, max(1, round(cl["height"] * 320 / cl["width"]))),
                                     interpolation=cv2.INTER_AREA)
                    frames.append(cv2.cvtColor(img, cv2.COLOR_BGR2GRAY))
                    time.sleep(0.125)
                r = find_video_rect(frames)
                if r:
                    x, y, w, h = (round(v * cl["width"] / 320) for v in r)
                    found = {"left": cl["left"] + x, "top": cl["top"] + y, "width": w, "height": h}
            if found and last and overlap(last, found)[0] >= 0.8:
                return found
            if not found:
                time.sleep(0.5)
                target.try_next()
            last = found


# --------------------------------------------------------------- overlay ---
WDA_EXCLUDEFROMCAPTURE = 0x11  # Windows 10 2004+


def exclude_from_capture(win):
    """Hide a Tk window from screen capture (it stays visible on the monitor)."""
    win.update_idletasks()
    user32 = ctypes.windll.user32
    hwnd = user32.GetAncestor(win.winfo_id(), 2)  # GA_ROOT
    return bool(user32.SetWindowDisplayAffinity(hwnd, WDA_EXCLUDEFROMCAPTURE))


class BlackOverlay:
    """Covers the video during breaks, with a painting and its story (see paintings.py)."""

    def __init__(self, root, region):
        self.win = tk.Toplevel(root)
        self.win.overrideredirect(True)
        self.win.configure(bg="black")
        self.deck, self.img, self.meta, self.photo = paintings.Deck(), None, None, None
        self.pic = tk.Label(self.win, bg="black", bd=0)
        self.pic.place(relx=0.5, rely=0.5, anchor="center")
        # title, story and keys at the bottom (the overlay is invisible to the
        # capture, so nothing here ever reaches the model)
        self.caption = tk.Frame(self.win, bg="black")
        self.lines = [tk.Label(self.caption, bg="black", fg=c, justify="center", bd=0, pady=1)
                      for c in ("#d8d8d8", "#b0b0b0", "#7c7c7c")]
        self.caption.place(relx=0.5, rely=1.0, y=-6, anchor="s")
        self.title, self.strip, self.open, self.left_at = "", 0, False, 0.0
        self.shown, self.timer = False, None
        self.region = region
        self.move(region)
        # Never withdrawn: Tk recreates the native window on withdraw/deiconify,
        # which silently drops the exclude-from-capture flag (the model then sees
        # black). Instead it stays mapped and toggles between invisible and black,
        # and is click-through so it never blocks the video player's controls.
        self.win.attributes("-topmost", True)
        self.win.attributes("-alpha", 0.0)
        self.win.update()
        u = ctypes.windll.user32
        GWL_EXSTYLE, WS_EX_LAYERED, WS_EX_TRANSPARENT, WS_EX_TOOLWINDOW = -20, 0x80000, 0x20, 0x80
        h = self.hwnd()
        u.SetWindowLongW(h, GWL_EXSTYLE, u.GetWindowLongW(h, GWL_EXSTYLE)
                         | WS_EX_LAYERED | WS_EX_TRANSPARENT | WS_EX_TOOLWINDOW)
        exclude_from_capture(self.win)

    def move(self, region):
        changed = (region["width"], region["height"]) != (self.region["width"], self.region["height"])
        self.region = region
        self.win.geometry(f"{region['width']}x{region['height']}"
                          f"+{region['left']}+{region['top']}")
        if changed and self.img is not None:
            self._fit()
        if self.open:
            self._cut(True)

    # The overlay covers the whole video, but the player's own buttons (full screen,
    # exit) sit at the bottom edge. With the mouse there, that strip opens up; clicks
    # go through the overlay anyway.
    def _cut(self, open_):
        g, u = ctypes.windll.gdi32, ctypes.windll.user32
        g.CreateRectRgn.restype = ctypes.c_void_p
        rgn = None
        if open_:
            rgn = ctypes.c_void_p(g.CreateRectRgn(0, 0, self.region["width"],
                                                  max(1, self.region["height"] - self.strip)))
        u.SetWindowRgn(ctypes.c_void_p(self.hwnd()), rgn, True)  # Windows owns rgn now
        self.open = open_

    def mouse_at(self, x, y, now):
        """Open or close the strip for the mouse being at a screen point."""
        r = self.region
        there = (r["left"] <= x < r["left"] + r["width"]
                 and r["top"] + r["height"] - self.strip <= y < r["top"] + r["height"])
        if there:
            self.left_at = now
        want = self.shown and (there or self.open and now - self.left_at < 0.8)
        if want != self.open:
            self._cut(want)

    def _watch_mouse(self):
        p = _POINT()
        if ctypes.windll.user32.GetCursorPos(ctypes.byref(p)):
            self.mouse_at(p.x, p.y, time.time())
        self.timer = self.win.after(60, self._watch_mouse) if self.shown else None

    def _fit(self):
        """Scale the current painting to fit the overlay (letterboxed in black)."""
        from PIL import Image, ImageTk
        # in a small window the text is smaller and the note loses sentences from the end
        wide, big = max(100, int(self.region["width"] * 0.9)), self.region["height"] >= 600
        for label, font in zip(self.lines, (("Segoe UI Semibold", 16 if big else 12),
                                            ("Segoe UI", 13 if big else 10), ("Segoe UI", 10 if big else 8))):
            label.configure(font=font, wraplength=wide)
        note = re.split(r"(?<=[.!?]) (?=[A-Z\"])", (self.meta or {}).get("note") or "")
        while True:
            for label, text in zip(self.lines, (self.title, " ".join(note), "Ad break, sound off   ·   "
                                                "F9 if wrong   ·   F8 pause   ·   " + ("mouse to the bottom edge: video buttons" if big else "video buttons: bottom edge"))):
                label.pack_forget()
                label.configure(text=text)
                if text:
                    label.pack()
            self.caption.update_idletasks()
            text_h = self.caption.winfo_reqheight()
            if not note or text_h <= 0.35 * self.region["height"]:
                break
            note.pop()
        W, H = self.region["width"], self.region["height"] - text_h - 14
        if self.img is None or W < 10 or H < 10:
            self.pic.configure(image="")
            return
        s = min(W / self.img.width, H / self.img.height)
        im = self.img.resize((max(1, int(self.img.width * s)), max(1, int(self.img.height * s))),
                             Image.LANCZOS)
        self.photo = ImageTk.PhotoImage(im)      # keep a reference or Tk drops it
        self.pic.configure(image=self.photo)
        self.pic.place(relx=0.5, rely=0.5, y=-(text_h + 6) // 2, anchor="center")

    def _new_painting(self):
        try:
            self.img, self.meta = self.deck.next()
        except Exception:
            self.img, self.meta = None, None
        m = self.meta
        by = ", ".join(x for x in (m.get("artist"), m.get("date")) if x) if m else ""
        self.title = "  -  ".join(x for x in (m.get("title"), by) if x) if m else ""
        try:
            self._fit()
        except Exception:
            self.img = None
            self.pic.configure(image="")

    def hwnd(self):
        return ctypes.windll.user32.GetAncestor(self.win.winfo_id(), 2)

    def show(self):
        self._new_painting()
        self.win.attributes("-alpha", 1.0)
        self.win.attributes("-topmost", True)
        self.win.lift()
        self.win.update()
        self.shown = True
        if self.timer is None:
            self._watch_mouse()

    def hide(self):
        self.shown = False
        self.win.attributes("-alpha", 0.0)
        if self.open:
            self._cut(False)
        self.win.update()

    def self_test(self, cap):
        """Check the capture still sees the video while the overlay is up."""
        before = cap.grab()
        self.show()
        time.sleep(0.4)
        self.win.update()
        after = cap.grab()
        self.hide()
        if before.mean() < 10:
            print("Note: screen is very dark right now, so the overlay test is inconclusive.")
            return True
        return after.mean() > 10


# ------------------------------------------------------------------ mute ---
class Muter:
    """Mutes the Windows output device in use; restores every device it touched.

    The device is looked up each time, not once at the start: when headphones connect
    or disconnect mid-stream, the sound moves to another device. keep() is called every
    second during a break and mutes that one too, or again if something unmuted it."""

    def __init__(self):
        self.on, self.touched = False, {}  # device id -> (volume control, was it muted before)
        self._current()  # fail at the start, not at the first break

    @staticmethod
    def _current():
        from pycaw.pycaw import AudioUtilities
        dev = AudioUtilities.GetSpeakers()
        try:
            return dev.id, dev.EndpointVolume  # newer pycaw
        except AttributeError:
            from ctypes import POINTER, cast
            from comtypes import CLSCTX_ALL
            from pycaw.pycaw import IAudioEndpointVolume
            iface = dev.Activate(IAudioEndpointVolume._iid_, CLSCTX_ALL, None)
            return dev.GetId(), cast(iface, POINTER(IAudioEndpointVolume))

    def mute(self):
        self.on = True
        self.keep()

    def keep(self):
        """During a break: make sure the device in use is muted. True if it had to act."""
        if not self.on:
            return False
        try:
            dev, vol = self._current()
            muted = bool(vol.GetMute())
            if dev not in self.touched:
                self.touched[dev] = (vol, muted)
            if not muted:
                vol.SetMute(1, None)
            return not muted
        except Exception:
            return False  # between two devices: next second

    def unmute(self):
        self.on = False
        for vol, was_muted in self.touched.values():
            try:
                if not was_muted:
                    vol.SetMute(0, None)
            except Exception:
                pass  # that device is gone
        self.touched = {}


# --------------------------------------------------------------- hotkeys ---
class Hotkeys:
    """Global hotkeys (work while the browser has focus). poll() drains presses."""

    def __init__(self, names):
        from pynput import keyboard
        wanted = {getattr(keyboard.Key, n): n for n in names}
        self.q = queue.Queue()

        def on_press(key):
            if key in wanted:
                self.q.put(wanted[key])

        self.listener = keyboard.Listener(on_press=on_press)
        self.listener.daemon = True
        self.listener.start()

    def poll(self):
        out = []
        while True:
            try:
                out.append(self.q.get_nowait())
            except queue.Empty:
                return out
