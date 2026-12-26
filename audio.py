"""
Audio side of the ad detector (experimental).

Ads and games sound different: commercials are music/voice-over, heavily
compressed and produced; games are crowd noise + commentators. This turns a
short clip into a gain-independent "sound fingerprint" and trains a small
classifier on clips cut from your local game/ad files.

    python audio.py --local-games DIR --local-ads DIR
        cuts 4 s clips (cached in audio_cache/), compares clip lengths and
        ways of combining 1 s chunks on held-out files, saves audio_model.pt

Quiet moments and flat crowd noise carry little information but were being
amplified by loudness normalization; chunks are weighted by
"informativeness" (level relative to the last minute, and how tonal the
sound is: speech/music vs noise) both when combining live and in training.

Loudness is normalized away on purpose: live, the captured level depends on
the player's volume slider, so "louder = ad" would not be reliable.
Live capture (loopback) works even while Windows is muted; see run.py.
"""
import argparse
import os
import random
import sys
import time
import zlib
from concurrent.futures import ThreadPoolExecutor

import numpy as np

SR = 16000          # analysis sample rate (mono)
CHUNK_S = 1.0       # the model scores 1 s chunks...
SPAN_S = 4.0        # ...and live, the last 4 s are combined (informativeness-weighted)
N_FFT, HOP, N_MELS = 512, 160, 64
HERE = getattr(sys, "_MEIPASS", None) or os.path.dirname(os.path.abspath(__file__))
AUDIO_MODEL_PATH = os.path.join(HERE, "audio_model.pt")
VIDEO_EXT = (".mp4", ".mkv", ".webm", ".mov", ".avi")
AUDIO_EXT = (".m4a", ".mp3", ".wav", ".opus", ".ogg", ".aac")


def _mel_filters():
    def hz2mel(f):
        return 2595 * np.log10(1 + f / 700)

    def mel2hz(m):
        return 700 * (10 ** (m / 2595) - 1)
    pts = mel2hz(np.linspace(hz2mel(50), hz2mel(SR / 2), N_MELS + 2))
    bins = np.floor((N_FFT + 1) * pts / SR).astype(int)
    fb = np.zeros((N_MELS, N_FFT // 2 + 1), np.float32)
    for i in range(N_MELS):
        a, b, c = bins[i], bins[i + 1], max(bins[i + 2], bins[i + 1] + 1)
        fb[i, a:b] = (np.arange(a, b) - a) / max(1, b - a)
        fb[i, b:c] = (c - np.arange(b, c)) / max(1, c - b)
    return fb


MEL = _mel_filters()
WIN = np.hanning(N_FFT).astype(np.float32)


def features(wave):
    """Mono float wave at SR -> fixed-length, gain-independent feature vector,
    or None if the clip is (near) silent."""
    wave = np.asarray(wave, np.float32)
    rms = float(np.sqrt(np.mean(wave ** 2)))
    if rms < 1e-4:
        return None
    wave = wave / rms  # loudness normalized away
    n = 1 + max(0, len(wave) - N_FFT) // HOP
    idx = np.arange(N_FFT)[None, :] + HOP * np.arange(n)[:, None]
    frames = np.pad(wave, (0, max(0, idx.max() + 1 - len(wave))))[idx] * WIN
    spec = np.abs(np.fft.rfft(frames, axis=1)) ** 2
    mel = np.log(spec @ MEL.T + 1e-6)                      # (frames, 64)
    loud = np.log(np.mean(frames ** 2, axis=1) + 1e-6)     # per-frame loudness
    flux = np.mean(np.maximum(np.diff(mel, axis=0), 0), axis=1)
    freqs = np.linspace(0, SR / 2, spec.shape[1])
    cent = (spec @ freqs) / (spec.sum(1) + 1e-9) / (SR / 2)
    zcr = np.mean(np.abs(np.diff(np.sign(frames), axis=1)) > 0, axis=1)
    return np.concatenate([
        mel.mean(0), mel.std(0),                            # timbre + its variation
        [loud.std(), np.percentile(loud, 90) - np.percentile(loud, 10)],  # compression
        [flux.mean(), flux.std(), cent.mean(), cent.std(), zcr.mean(), zcr.std()],
    ]).astype(np.float32)


def clips_from_file(path, n, seed, skip=(0.04, 0.97), dur_s=None):
    """n random dur_s-second mono clips from a video file's audio track (or its
    sidecar .m4a when the video is silent)."""
    import av
    dur_s = dur_s or SPAN_S
    out = []
    try:
        c = av.open(path)
        if not c.streams.audio:  # silent video: use its sidecar sound track if present
            c.close()
            side = os.path.splitext(path)[0] + ".m4a"
            if not os.path.exists(side):
                return out
            c = av.open(side)
    except Exception:
        return out
    if not c.streams.audio:
        return out
    st = c.streams.audio[0]
    dur = float(c.duration or 0) / 1e6
    if dur < 10:
        return out
    res = av.AudioResampler(format="flt", layout="mono", rate=SR)
    rng = random.Random(seed)
    need = int(SR * dur_s)
    for t in sorted(rng.uniform(dur * skip[0], dur * skip[1] - dur_s) for _ in range(n)):
        try:
            c.seek(int(t / st.time_base), stream=st)
            buf, got = [], 0
            for fr in c.decode(st):
                if fr.time is not None and fr.time < t - 0.05:
                    continue
                for r in res.resample(fr):
                    a = r.to_ndarray().reshape(-1)
                    buf.append(a)
                    got += len(a)
                if got >= need:
                    break
            if got >= need:
                out.append((t, np.concatenate(buf)[:need]))
        except Exception:
            continue
    c.close()
    return out


# ------------------------------------------------------ informativeness ---
def flatness(wave):
    """Spectral flatness 0..1: ~0 for tonal sound (speech, music), high for
    noise-like sound (crowd roar, hiss)."""
    w = np.asarray(wave, np.float32)
    n = 1 + max(0, len(w) - N_FFT) // HOP
    idx = np.arange(N_FFT)[None, :] + HOP * np.arange(n)[:, None]
    fr = np.pad(w, (0, max(0, idx.max() + 1 - len(w))))[idx] * WIN
    spec = np.abs(np.fft.rfft(fr, axis=1)) ** 2 + 1e-10
    return float(np.mean(np.exp(np.mean(np.log(spec), 1)) / np.mean(spec, 1)))


def informativeness(rel_loud, flat):
    """0..1: how much a chunk is worth listening to. Quiet (relative to the
    recent/typical level) or flat crowd-noise chunks score low; speech and
    music at normal level score high."""
    loud = np.clip(np.asarray(rel_loud, np.float32) / 0.6, 0, 1)
    tonal = 1 - np.clip(np.asarray(flat, np.float32) / 0.35, 0, 1)
    return loud * (0.3 + 0.7 * tonal)


def chunk_stats(wave):
    """Per CHUNK_S piece of a SPAN_S wave: (features or None, raw rms, flatness)."""
    step = int(SR * CHUNK_S)
    out = []
    for i in range(0, len(wave) - step + 1, step):
        w = wave[i:i + step]
        out.append((features(w), float(np.sqrt(np.mean(w ** 2))), flatness(w)))
    return out


# ----------------------------------------------------------- dataset ---
AUDIO_CACHE = os.path.join(HERE, "audio_cache")


def file_data(path, label, n):
    """Cached per-file arrays for SPAN_S clips: F1 (n, k, D) features of each
    1 s chunk, R (n, k) raw rms, FL (n, k) flatness, F2 (n, D) middle 2 s,
    F4 (n, D) whole span. Rows with a silent chunk are dropped."""
    os.makedirs(AUDIO_CACHE, exist_ok=True)
    key = os.path.join(AUDIO_CACHE, f"{zlib.crc32(path.encode()):08x}_{n}_v2.npz")
    if os.path.exists(key):
        d = np.load(key)
        return {k: d[k] for k in d.files}
    F1, R, FL, F2, F4 = [], [], [], [], []
    half = int(SR * 1.0)
    for _, w in clips_from_file(path, n, path):
        cs = chunk_stats(w)
        mid = features(w[len(w) // 2 - half: len(w) // 2 + half])
        whole = features(w)
        if any(f is None for f, _, _ in cs) or mid is None or whole is None:
            continue
        F1.append(np.stack([f for f, _, _ in cs]))
        R.append([r for _, r, _ in cs])
        FL.append([fl for _, _, fl in cs])
        F2.append(mid)
        F4.append(whole)
    D = len(features(np.random.default_rng(0).normal(size=SR).astype(np.float32)))
    k = int(SPAN_S / CHUNK_S)
    d = {"F1": np.array(F1, np.float32).reshape(-1, k, D), "R": np.array(R, np.float32).reshape(-1, k),
         "FL": np.array(FL, np.float32).reshape(-1, k), "F2": np.array(F2, np.float32).reshape(-1, D),
         "F4": np.array(F4, np.float32).reshape(-1, D), "y": np.full(len(F1), label, np.float32)}
    np.savez(key, **d)
    return d


def auto_chunks():
    """1 s chunks auto-labeled live by run.py (data/audio_auto_*): [(feat, y, info)]."""
    import csv
    import glob
    import wave as wv

    from common import DATA_DIR
    out = []
    for d in glob.glob(os.path.join(DATA_DIR, "audio_auto_*")):
        p = os.path.join(d, "labels.csv")
        if not os.path.exists(p):
            continue
        for row in csv.DictReader(open(p)):
            try:
                with wv.open(os.path.join(d, row["file"])) as f:
                    a = np.frombuffer(f.readframes(f.getnframes()), np.int16) / 32768.0
            except Exception:
                continue
            feat = features(a)
            if feat is not None:
                out.append((feat, 1.0 if row["label"] == "ad" else 0.0,
                            float(row.get("info") or 1.0)))
    return out


# ------------------------------------------------------------- scoring ---
def combine(pc, info, recency):
    """Combine per-chunk probs (..., k), oldest first, into one score: weighted by
    informativeness, and by recency**age (newest chunk weight 1)."""
    k = pc.shape[-1]
    age = np.arange(k - 1, -1, -1, dtype=np.float32)
    w = (0.1 + info) * (recency ** age)
    return (pc * w).sum(-1) / w.sum(-1)


def make_predictor(head, mu, sd):
    import torch

    def predict_feats(F):
        with torch.inference_mode():
            x = torch.from_numpy(((np.asarray(F) - mu) / sd).astype(np.float32))
            return torch.sigmoid(head(x).squeeze(-1)).numpy()
    return predict_feats


def load_audio_model():
    """A scorer for live audio, or None if no audio model has been trained.
    scorer(wave_span, typical_rms) -> (ad prob or None, informativeness 0..1):
    scores each 1 s chunk and averages them weighted by informativeness, so
    quiet moments and flat crowd noise count little."""
    from common import load_newest, make_head, model_files, onnx_session

    # both -> (chunk scorer, info); version 2 = 1 s chunks (1: old 2 s model, retrain)
    def from_onnx(p):
        s = onnx_session(p, 1)
        info = s.get_modelmeta().custom_metadata_map
        return (lambda F: s.run(None, {"features": F})[0], info) if info.get("version") == "2" else None

    def from_pt(p):
        import torch
        ck = torch.load(p, map_location="cpu")
        if ck.get("version") != 2:
            return None
        head = make_head(ck["dim"])
        head.load_state_dict(ck["head"])
        head.eval()
        return make_predictor(head, ck["mu"].numpy(), ck["sd"].numpy()), ck

    model, path = load_newest([*model_files("audio"), AUDIO_MODEL_PATH], from_onnx, from_pt)
    if model is None:
        return None
    print(f"Audio model: {os.path.basename(path)}")
    pf, ck = model
    keep = int(ck.get("span_chunks", 4))      # live window, picked by --tune-window
    recency = float(ck.get("recency", 1.0))

    def score(wave, typical_rms):
        """-> (combined ad prob, mean informativeness, last chunk's prob, its info);
        probs are None if the whole span is silent."""
        cs = chunk_stats(wave)[-keep:]
        ok = [c for c in cs if c[0] is not None]
        if not ok:
            return None, 0.0, None, 0.0
        p = pf(np.stack([f for f, _, _ in ok]))
        info = informativeness([r / max(typical_rms, 1e-6) for _, r, _ in ok],
                               [fl for _, _, fl in ok])
        last_ok = cs[-1][0] is not None
        return (float(combine(p, info, recency)), float(np.mean(info)),
                float(p[-1]) if last_ok else None, float(info[-1]) if last_ok else 0.0)
    return score


def open_audio(path):
    """PyAV container with an audio stream for a video file (or its sidecar
    .m4a when the video is silent), or None."""
    import av
    for cand in (path, os.path.splitext(path)[0] + ".m4a"):
        if not os.path.exists(cand):
            continue
        try:
            c = av.open(cand)
        except Exception:
            continue
        if c.streams.audio:
            return c
        c.close()
    return None


def read_audio(path, start_s, length_s):
    """Continuous mono SR audio of [start, start+length) from a file, or None."""
    import av
    c = open_audio(path)
    if c is None:
        return None
    st = c.streams.audio[0]
    res = av.AudioResampler(format="flt", layout="mono", rate=SR)
    need, buf, got = int(SR * length_s), [], 0
    try:
        c.seek(int(max(0.0, start_s) / st.time_base), stream=st)
        for fr in c.decode(st):
            if fr.time is not None and fr.time < start_s - 0.05:
                continue
            for r in res.resample(fr):
                a = r.to_ndarray().reshape(-1)
                buf.append(a)
                got += len(a)
            if got >= need:
                break
    except Exception:
        pass
    c.close()
    if not buf:
        return None
    w = np.concatenate(buf)[:need]
    return np.pad(w, (0, need - len(w)))


def fit_chunk_model(datasets, use_auto=True, epochs=40):
    """Train the 1 s chunk classifier on file_data() dicts (+ live auto-labeled
    chunks at 4x). Returns (predict_feats, head, mu, sd)."""
    import train
    Xs, ys, ws = [], [], []
    for d in datasets:
        k = d["F1"].shape[1]
        X = d["F1"].reshape(-1, d["F1"].shape[-1])
        Xs.append(X)
        ys.append(np.repeat(d["y"], k))
        ws.append(np.full(len(X), min(1.0, 150 * k / max(1, len(X)))))
    auto = auto_chunks() if use_auto else []
    if auto:
        Xs.append(np.stack([a[0] for a in auto]))
        ys.append(np.array([a[1] for a in auto], np.float32))
        ws.append(np.full(len(auto), 4.0))
    X = np.concatenate(Xs)
    mu, sd = X.mean(0), X.std(0) + 1e-6
    head = train.train_head(((X - mu) / sd).astype(np.float32),
                            np.concatenate(ys).astype(np.float32), np.concatenate(ws),
                            epochs=epochs)
    return make_predictor(head, mu, sd), head, mu, sd


class AudioListener:
    """Records what the PC is playing (WASAPI loopback) in a background thread
    and keeps the last SPAN_S seconds, plus a running "typical loudness" (median
    1 s level over the last minute) for informativeness. Loopback still hears
    the stream while Windows is muted (tested on this laptop). soundcard is
    imported inside the thread on purpose: it sets up COM differently from
    pycaw (used for muting) in the main thread."""

    def __init__(self):
        import collections
        import threading
        self.buf = collections.deque(maxlen=int(SR * SPAN_S))
        self.levels = collections.deque(maxlen=60)  # 1 s rms values
        self._acc = []
        self.lock = threading.Lock()
        self.ok, self.err, self.stop = False, None, False
        self.thread = threading.Thread(target=self._run, daemon=True)
        self.thread.start()

    def close(self):
        """Stop recording cleanly (a recorder killed at exit can crash Python)."""
        self.stop = True
        self.thread.join(timeout=2)

    def _run(self):
        try:
            import warnings
            import soundcard as sc
            # "data discontinuity": a few samples dropped while the CPU was busy;
            # harmless for scoring, and it floods the console. soundcard installs
            # an "always" filter for it on import, so ours must come AFTER it.
            warnings.filterwarnings("ignore", message="data discontinuity")
        except Exception as e:  # no audio: run.py falls back to video only
            self.ok, self.err = False, str(e)[:120]
            return
        while not self.stop:
            try:
                self._listen(sc)  # returns when the sound moves to another device
            except Exception as e:  # device unplugged, or none right now: keep trying
                self.ok, self.err = False, str(e)[:120]
                time.sleep(1)

    def _listen(self, sc):
        spk = sc.default_speaker()
        mic = sc.get_microphone(id=spk.id, include_loopback=True)
        with mic.recorder(samplerate=SR, channels=1) as rec:
            self.ok = True
            while not self.stop:
                data = rec.record(numframes=SR // 10).reshape(-1)
                second = False
                with self.lock:
                    self.buf.extend(data)
                    self._acc.append(data)
                    if sum(len(a) for a in self._acc) >= SR:
                        a = np.concatenate(self._acc)
                        self._acc, second = [], True
                        r = float(np.sqrt(np.mean(a ** 2)))
                        if r > 1e-4:
                            self.levels.append(r)
                if second and sc.default_speaker().id != spk.id:
                    return

    def latest(self):
        """(last SPAN_S seconds, typical 1 s rms) or (None, None) if not ready."""
        with self.lock:
            if len(self.buf) < self.buf.maxlen:
                return None, None
            typical = float(np.median(self.levels)) if self.levels else 0.0
            return np.array(self.buf, dtype=np.float32), typical


# ------------------------------------------------------- train + compare ---
def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--local-games", required=True)
    ap.add_argument("--local-ads", required=True)
    ap.add_argument("--per-file", type=int, default=150, help=f"{SPAN_S:g} s clips per file")
    ap.add_argument("--extra-ad-audio", metavar="DIR",
                    help="folder of ad SOUND-only files (.m4a etc.) to learn from as well")
    ap.add_argument("--folds", type=int, default=5)
    ap.add_argument("--info-boost", type=float, default=None,
                    help="extra training weight for informative clips (default: pick by CV)")
    args = ap.parse_args()
    from common import limit_cpu
    limit_cpu()
    import torch
    import train

    files = [(os.path.join(args.local_games, f), 0) for f in sorted(os.listdir(args.local_games))
             if os.path.splitext(f)[1].lower() in VIDEO_EXT]
    files += [(os.path.join(args.local_ads, f), 1) for f in sorted(os.listdir(args.local_ads))
              if os.path.splitext(f)[1].lower() in VIDEO_EXT]
    if args.extra_ad_audio:
        files += [(os.path.join(args.extra_ad_audio, f), 1)
                  for f in sorted(os.listdir(args.extra_ad_audio))
                  if os.path.splitext(f)[1].lower() in AUDIO_EXT]
    print(f"Audio from {sum(y == 0 for _, y in files)} game and "
          f"{sum(y == 1 for _, y in files)} ad files ({SPAN_S:g} s clips, cached)...", flush=True)
    data = []
    with ThreadPoolExecutor(2) as ex:
        for (f, y), d in zip(files, ex.map(lambda fy: file_data(fy[0], fy[1], args.per_file), files)):
            print(f"  {'GAME' if y == 0 else 'AD  '} {len(d['y']):3d} clips  {os.path.basename(f)[:60]}",
                  flush=True)
            if len(d["y"]):
                d["file"] = f
                # loudness relative to this file's typical level (live: last minute)
                d["INFO"] = informativeness(d["R"] / (np.median(d["R"]) + 1e-6), d["FL"])
                data.append(d)
    auto = auto_chunks()
    print(f"Auto-labeled live chunks: {len(auto)}")

    rng = random.Random(0)
    folds = {}
    for y in (0, 1):
        g = [d["file"] for d in data if d["y"][0] == y]
        rng.shuffle(g)
        for i, f in enumerate(g):
            folds[f] = i % args.folds
    k = int(SPAN_S / CHUNK_S)

    def fit(train_sets, view, boost):
        Xs, ys, ws = [], [], []
        for d in train_sets:
            if view == "1s":
                X = d["F1"].reshape(-1, d["F1"].shape[-1])
                y = np.repeat(d["y"], k)
                w = 1 + boost * d["INFO"].reshape(-1)
            else:
                X, y = d[view], d["y"]
                w = 1 + boost * d["INFO"].mean(1)
            Xs.append(X), ys.append(y), ws.append(w * min(1.0, 150 * (k if view == "1s" else 1) / len(y)))
        if view == "1s" and auto:
            Xs.append(np.stack([a[0] for a in auto]))
            ys.append(np.array([a[1] for a in auto], np.float32))
            ws.append(np.array([4.0 * (1 + boost * a[2]) for a in auto]))
        X = np.concatenate(Xs)
        mu, sd = X.mean(0), X.std(0) + 1e-6
        head = train.train_head(((X - mu) / sd).astype(np.float32),
                                np.concatenate(ys).astype(np.float32), np.concatenate(ws), epochs=40)
        return make_predictor(head, mu, sd), head, mu, sd

    # each scheme is judged on the same 4 s spans of held-out files
    schemes = [("2 s clip (old)", "F2", 0), ("4 s clip", "F4", 0),
               ("1 s chunk, single", "1s-single", 0), ("1 s chunks, mean of 4", "1s-mean", 0),
               ("1 s chunks, info-weighted", "1s-info", 0),
               ("1 s info-weighted + info-boosted training", "1s-info", 2.0)]
    results = []
    for name, view, boost in schemes:
        P, Y, I = [], [], []
        for fold in range(args.folds):
            tr = [d for d in data if folds[d["file"]] != fold]
            te = [d for d in data if folds[d["file"]] == fold]
            if not te:
                continue
            pf, *_ = fit(tr, "1s" if view.startswith("1s") else view, boost)
            for d in te:
                if view in ("F2", "F4"):
                    p = pf(d[view])
                else:
                    pc = pf(d["F1"].reshape(-1, d["F1"].shape[-1])).reshape(-1, k)
                    if view == "1s-single":
                        p = pc[:, -1]
                    elif view == "1s-mean":
                        p = pc.mean(1)
                    else:
                        w = 0.1 + d["INFO"]
                        p = (pc * w).sum(1) / w.sum(1)
                P.append(p), Y.append(d["y"]), I.append(d["INFO"].mean(1))
        P, Y, I = np.concatenate(P), np.concatenate(Y), np.concatenate(I)
        miss, false = (P[Y == 1] < 0.5).mean(), (P[Y == 0] >= 0.5).mean()
        quiet = I < np.percentile(I, 25)
        fq = (P[(Y == 0) & quiet] >= 0.5).mean() if ((Y == 0) & quiet).any() else float("nan")
        results.append(((miss + false) / 2, name, view, boost, miss, false, fq))
        print(f"  {name:44s} ads caught {1 - miss:6.1%}   game flagged {false:5.1%}"
              f"   (quietest/crowd-only game spans: {fq:5.1%})", flush=True)

    # ---- live window: accuracy vs. reaction time, on held-out chunk scores ----
    print("\nPicking the live window (held-out files):", flush=True)
    PC, INF, YY = [], [], []
    for fold in range(args.folds):
        tr = [d for d in data if folds[d["file"]] != fold]
        te = [d for d in data if folds[d["file"]] == fold]
        if not te:
            continue
        pf_, *_ = fit(tr, "1s", 2.0)
        for d in te:
            PC.append(pf_(d["F1"].reshape(-1, d["F1"].shape[-1])).reshape(-1, k))
            INF.append(d["INFO"])
            YY.append(d["y"])
    PC, INF, YY = np.concatenate(PC), np.concatenate(INF), np.concatenate(YY)
    g_idx, a_idx = np.flatnonzero(YY == 0), np.flatnonzero(YY == 1)
    wrng = np.random.default_rng(0)
    pairs = [(wrng.choice(g_idx), wrng.choice(a_idx)) for _ in range(2000)]
    rows = []
    for span in range(1, k + 1):
        for recency in (1.0, 0.6):
            if span == 1 and recency != 1.0:
                continue
            p = combine(PC[:, -span:], INF[:, -span:], recency)
            miss, false = (p[YY == 1] < 0.5).mean(), (p[YY == 0] >= 0.5).mean()
            lat = []  # seconds after a game->ad switch until the score says ad
            for gi, ai in pairs:
                seq_p = np.concatenate([PC[gi], PC[ai]])
                seq_i = np.concatenate([INF[gi], INF[ai]])
                hit = None
                for j in range(k, 2 * k):
                    lo = max(0, j + 1 - span)
                    if combine(seq_p[lo:j + 1], seq_i[lo:j + 1], recency) >= 0.5:
                        hit = j - k + 1
                        break
                lat.append(hit if hit is not None else k + 1)
            rows.append(((miss + false) / 2, span, recency, miss, false, float(np.median(lat)),
                         float(np.mean(lat))))
            print(f"  last {span} s, recency {recency:.1f}: ads caught {1 - miss:6.1%}  "
                  f"game flagged {false:5.1%}  reacts in ~{np.mean(lat):.1f} s", flush=True)
    best_err = min(r[0] for r in rows)
    ok = [r for r in rows if r[0] <= best_err + 0.01]       # within ~1 point of the best
    win = min(ok, key=lambda r: (r[6], r[0]))              # then fastest
    span_chunks, recency = win[1], win[2]
    print(f"  -> live window: last {span_chunks} s, recency {recency:.1f} "
          f"(error {win[0]:.1%}, reacts in ~{win[6]:.1f} s)")

    best = min(results)
    _, name, view, boost, *_ = best
    if args.info_boost is not None:
        boost = args.info_boost
    print(f"\nBest: {name}. Training the live model with it...")
    if not view.startswith("1s"):
        print("  (live scoring uses 1 s chunks; training the 1 s info-weighted model anyway)")
    _, head, mu, sd = fit(data, "1s", boost)
    tmp = AUDIO_MODEL_PATH + ".tmp"
    torch.save({"head": head.state_dict(), "dim": int(mu.shape[0]), "version": 2,
                "mu": torch.from_numpy(mu), "sd": torch.from_numpy(sd),
                "chunk_s": CHUNK_S, "span_s": SPAN_S, "info_boost": boost,
                "span_chunks": span_chunks, "recency": recency}, tmp)
    os.replace(tmp, AUDIO_MODEL_PATH)
    from common import save_versioned
    print(f"Saved as version: {os.path.basename(save_versioned(AUDIO_MODEL_PATH, 'audio'))}")
    print(f"Saved {AUDIO_MODEL_PATH}")


if __name__ == "__main__":
    main()
