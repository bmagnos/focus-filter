"""
Train the ad classifier on everything in data/.

    python train.py
    python train.py --aug 0        # faster: skip augmented copies

Data it uses:
  data/yt_game_*  data/yt_ad_*   from collect.py (YouTube, auto-labeled)
  data/<date>_*                  your own recordings from record.py (optional)
  data/fix_*                     F9 corrections from run.py (optional)

Pipeline (CPU-friendly):
  1. Each frame -> 960 numbers from a pretrained MobileNetV3 (frozen).
     Results are cached per folder, so re-training only processes new frames.
  2. YouTube frames also get --aug altered copies (crop, brightness, blur,
     heavy JPEG) so the model copes with what your screen capture looks like.
  3. A small classifier is trained on those numbers (seconds).
  4. Cross-validates by video (each video is scored by a model that never saw
     it), broken down by source, lists the worst videos (likely mislabeled),
     and checks the classes can't be told apart by image quality alone.
     Then trains on everything -> model.pt.
"""
import argparse
import csv
import glob
import os
import random
import shutil
import time
import zlib
from concurrent.futures import ThreadPoolExecutor

import cv2
import numpy as np
import torch
import torch.nn as nn

from common import (DATA_DIR, EMB_DIM, MODEL_PATH, PREP_VERSION, PREV_MODEL_PATH, Embedder,
                    OFF_FIELD, field_fraction, limit_cpu, make_head, normalize_frame,
                    save_versioned)

CACHE_NAME = f"emb_cache_v{PREP_VERSION}.npz"  # new preprocessing -> new cache


# ------------------------------------------------------------------ data ---
def load_session(sdir, margin):
    """Returns [(file, label 0/1)], dropping skip frames and frames near switches."""
    rows = []
    with open(os.path.join(sdir, "labels.csv")) as f:
        for r in csv.DictReader(f):
            rows.append((r["file"], float(r["t"]), r["label"]))
    switches, prev = [], None
    for _, t, lab in rows:
        if lab == "skip":
            continue
        if prev is not None and lab != prev:
            switches.append(t)
        prev = lab
    switches = np.array(switches)
    keep = []
    for name, t, lab in rows:
        if lab == "skip":
            continue
        if len(switches) and np.min(np.abs(switches - t)) < margin:
            continue
        keep.append((name, 1 if lab == "ad" else 0))
    return keep


def augment(img, key):
    """Deterministic 'looks like a screen capture of a stream' distortion.
    Applied the same way to both classes, so source quality (720p game file vs
    480p ad compilation vs 1080p stream) stops being a usable clue."""
    rng = np.random.default_rng(zlib.crc32(key.encode()))
    h, w = img.shape[:2]
    sh, sw = rng.uniform(0.8, 1.0), rng.uniform(0.8, 1.0)   # framing + aspect jitter
    ch, cw = int(h * sh), int(w * sw)
    y, x = rng.integers(0, h - ch + 1), rng.integers(0, w - cw + 1)
    img = cv2.resize(img[y:y + ch, x:x + cw], (w, h), interpolation=cv2.INTER_LINEAR)
    if rng.random() < 0.7:   # resolution loss: low-bitrate / low-res stream
        f = rng.uniform(0.3, 0.9)
        small = cv2.resize(img, (max(16, int(w * f)), max(9, int(h * f))),
                           interpolation=cv2.INTER_AREA)
        img = cv2.resize(small, (w, h), interpolation=cv2.INTER_LINEAR)
    img = cv2.convertScaleAbs(img, alpha=rng.uniform(0.8, 1.2), beta=rng.uniform(-20, 20))
    if rng.random() < 0.5:   # colour grading / display differences
        hsv = cv2.cvtColor(img, cv2.COLOR_BGR2HSV).astype(np.float32)
        hsv[:, :, 1] *= rng.uniform(0.7, 1.3)
        img = cv2.cvtColor(np.clip(hsv, 0, 255).astype(np.uint8), cv2.COLOR_HSV2BGR)
    if rng.random() < 0.3:
        img = cv2.GaussianBlur(img, (3, 3), 0)
    if rng.random() < 0.2:   # stream noise
        img = np.clip(img + rng.normal(0, rng.uniform(2, 6), img.shape),
                      0, 255).astype(np.uint8)
    q = int(rng.integers(30, 90))
    ok, enc = cv2.imencode(".jpg", img, [cv2.IMWRITE_JPEG_QUALITY, q])
    return cv2.imdecode(enc, cv2.IMREAD_COLOR) if ok else img


def load_image(sdir, key):
    name, _, aug = key.partition("|")
    img = cv2.imread(os.path.join(sdir, name))
    return augment(img, sdir + key) if aug else img


class EmbedCache:
    """Embeds frames in big batches across all folders, with per-folder caches."""

    def __init__(self, embedder, batch=64):
        self.embedder, self.batch = embedder, batch
        self.pool = ThreadPoolExecutor(os.cpu_count() or 4)
        self.prefetcher = ThreadPoolExecutor(1)  # separate pool: no self-deadlock
        self.caches = {}

    def _cache(self, sdir):
        if sdir not in self.caches:
            p = os.path.join(sdir, CACHE_NAME)
            c = {}
            if os.path.exists(p):
                try:
                    d = np.load(p)
                    c = dict(zip(d["names"].tolist(), d["emb"]))
                except Exception:
                    c = {}  # corrupt cache: rebuild
            self.caches[sdir] = c
        return self.caches[sdir]

    def _save(self, sdir):
        c = self.caches[sdir]
        np.savez(os.path.join(sdir, CACHE_NAME),
                 names=np.array(list(c.keys())), emb=np.stack(list(c.values())))

    def fill(self, wanted):
        """wanted: {sdir: [keys]}. Embeds everything not cached yet."""
        todo = [(s, k) for s, keys in wanted.items()
                for k in keys if k not in self._cache(s)]
        if not todo:
            return
        print(f"Extracting features for {len(todo)} frames "
              f"({self.embedder.device.upper()})...")
        t0, dirty = time.time(), set()
        nxt = None
        for i in range(0, len(todo), self.batch):
            chunk = todo[i:i + self.batch]
            # images for this batch were prefetched while the last batch ran
            imgs = nxt.result() if nxt else list(self.pool.map(lambda sk: load_image(*sk), chunk))
            following = todo[i + self.batch:i + 2 * self.batch]
            nxt = self.prefetcher.submit(
                lambda c=following: list(self.pool.map(lambda sk: load_image(*sk), c))) \
                if following else None
            good = [(sk, im) for sk, im in zip(chunk, imgs) if im is not None]
            if good:
                embs = self.embedder.embed([im for _, im in good])
                for ((s, k), _), e in zip(good, embs):
                    self._cache(s)[k] = e
                    dirty.add(s)
            done = i + len(chunk)
            rate = done / max(1e-6, time.time() - t0)
            print(f"  {done}/{len(todo)}  {rate:.0f} frames/s  "
                  f"~{(len(todo) - done) / max(rate, 1e-6) / 60:.0f} min left   ", end="\r")
            if done % (self.batch * 100) < self.batch:  # checkpoint now and then
                for s in dirty:
                    self._save(s)
                dirty.clear()
        print()
        for s in dirty:
            self._save(s)

    def get(self, sdir, keys):
        c = self._cache(sdir)
        keys = [k for k in keys if k in c]
        return keys, (np.stack([c[k] for k in keys]) if keys else np.zeros((0, EMB_DIM)))


# ----------------------------------------------------------------- model ---
def train_head(X, y, w=None, epochs=30, lr=1e-3):
    X = torch.from_numpy(X).float()
    y = torch.from_numpy(y).float()
    w = torch.ones(len(y)) if w is None else torch.from_numpy(w).float()
    # balance classes
    pos = float((w * y).sum() / w.sum())
    w = w * torch.where(y > 0, 0.5 / max(pos, 1e-6), 0.5 / max(1 - pos, 1e-6))
    head = make_head(X.shape[1])
    opt = torch.optim.AdamW(head.parameters(), lr=lr, weight_decay=1e-3)
    sched = torch.optim.lr_scheduler.CosineAnnealingLR(opt, epochs)
    loss_fn = nn.BCEWithLogitsLoss(reduction="none")
    for _ in range(epochs):
        head.train()
        perm = torch.randperm(len(X))
        for i in range(0, len(X), 512):
            idx = perm[i:i + 512]
            opt.zero_grad()
            loss = (loss_fn(head(X[idx]).squeeze(1), y[idx]) * w[idx]).mean()
            loss.backward()
            opt.step()
        sched.step()
    return head.eval()


def predict(head, X):
    with torch.inference_mode():
        return torch.sigmoid(head(torch.from_numpy(X).float()).squeeze(1)).numpy()


def report(p, y, name):
    if len(y) == 0:
        return
    pred = p >= 0.5
    ads, games = y == 1, y == 0
    print(f"\n  {name}  ({len(y)} frames)")
    if ads.any():
        print(f"    ads caught:          {pred[ads].mean():.1%}  of {ads.sum()}")
    if games.any():
        print(f"    game frames blacked: {pred[games].mean():.1%}  of {games.sum()}"
              "   <- false alarms, want this low")


def group(sdir):
    b = os.path.basename(sdir)
    for prefix, name in (("yt_game_local_", "games: your files"),
                         ("yt_game_", "games: YouTube"),
                         ("yt_ad_local_", "ads: your files"),
                         ("yt_ad_ia_", "ads: Archive.org"),
                         ("yt_ad_", "ads: YouTube")):
        if b.startswith(prefix):
            return name
    return "your recordings" if kind(sdir) == "real" else "corrections"


def title(sdir):
    try:
        with open(os.path.join(sdir, "source.txt"), encoding="utf-8") as f:
            return f.read().splitlines()[1][:70]
    except (OSError, IndexError):
        return os.path.basename(sdir)


def quality_stats(path):
    """Cheap image-quality/framing numbers that say nothing about content."""
    img = cv2.imread(path)
    if img is None:
        return None
    n = normalize_frame(img)  # what the model sees: framing already equalized
    g = cv2.cvtColor(n, cv2.COLOR_BGR2GRAY)
    sat = cv2.cvtColor(n, cv2.COLOR_BGR2HSV)[:, :, 1]
    return [np.log1p(cv2.Laplacian(g, cv2.CV_64F).var()), g.mean(), g.std(), sat.mean()]


def shortcut_check(sessions, labels, folds, k):
    """Can a classifier that sees ONLY quality/framing numbers tell the classes
    apart? If yes, the image model could be cheating the same way."""
    rng = random.Random(1)
    paths = []
    for s in sessions:
        names = list(labels[s])
        rng.shuffle(names)
        paths += [(s, n) for n in names[:60]]
    with ThreadPoolExecutor(os.cpu_count() or 4) as ex:
        stats = list(ex.map(lambda sn: quality_stats(os.path.join(*sn)), paths))
    rows = [(s, st, labels[s][n]) for (s, n), st in zip(paths, stats) if st is not None]
    X = np.array([r[1] for r in rows], dtype=np.float32)
    y = np.array([r[2] for r in rows], dtype=np.float32)
    f = np.array([folds[r[0]] for r in rows])
    X = (X - X.mean(0)) / (X.std(0) + 1e-6)
    correct = np.zeros(len(y), bool)
    for fold in range(k):
        tr, te = f != fold, f == fold
        if not te.any() or len(np.unique(y[tr])) < 2:
            continue
        Xt, yt = torch.from_numpy(X[tr]), torch.from_numpy(y[tr])
        w = torch.where(yt > 0, 0.5 / yt.mean(), 0.5 / (1 - yt.mean()))
        lin = nn.Sequential(nn.Linear(X.shape[1], 16), nn.ReLU(), nn.Linear(16, 1))
        opt = torch.optim.Adam(lin.parameters(), 1e-2)
        for _ in range(300):
            opt.zero_grad()
            loss = (nn.functional.binary_cross_entropy_with_logits(
                lin(Xt).squeeze(1), yt, reduction="none") * w).mean()
            loss.backward()
            opt.step()
        with torch.inference_mode():
            correct[te] = (lin(torch.from_numpy(X[te])).squeeze(1).numpy() > 0) == (y[te] > 0)
    bal = 0.5 * (correct[y == 1].mean() + correct[y == 0].mean())
    print(f"\n  Shortcut check: quality/framing alone tells ads from games "
          f"{bal:.0%} of the time (50% = no shortcut).")
    if bal > 0.75:
        print("    ! High. Ads and games differ a lot in resolution/sharpness/colour.\n"
              "      Normalization + augmentation reduce how much the model can lean on\n"
              "      that, but more varied sources (e.g. modern ads, more game files)\n"
              "      are the real fix.")


# ------------------------------------------------------------------ main ---
def kind(sdir):
    b = os.path.basename(sdir)
    if b.startswith("yt_"):
        return "yt"
    if b.startswith("fix_"):
        return "fix"
    if b.startswith("auto_"):
        return "auto"
    return "real"


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--aug", type=int, default=1,
                    help="augmented copies per YouTube frame (0 = fastest)")
    ap.add_argument("--margin", type=float, default=2.0,
                    help="seconds around label switches to ignore (own recordings)")
    ap.add_argument("--epochs", type=int, default=30)
    ap.add_argument("--folds", type=int, default=5,
                    help="cross-validation folds (split by video)")
    ap.add_argument("--full-cpu", action="store_true",
                    help="use all cores at normal priority (default: half, low priority)")
    ap.add_argument("--offfield-boost", type=float, default=2.0,
                    help="extra weight for game frames with no field visible "
                         "(crowd, sideline, interviews): the hardest game shots")
    ap.add_argument("--quick", action="store_true",
                    help="skip cross-validation; just train and save the model (fast)")
    ap.add_argument("--hard-boost", type=float, default=0.0,
                    help="extra weight for frames cross-validation got wrong (0 = off)")
    args = ap.parse_args()
    if not args.full_cpu:
        print(f"Using {limit_cpu()} CPU cores at low priority (--full-cpu for all).")

    sessions = sorted(d for d in glob.glob(os.path.join(DATA_DIR, "*"))
                      if os.path.exists(os.path.join(d, "labels.csv"))
                      and not os.path.basename(d).startswith("audio_"))  # audio.py's data
    if not sessions:
        raise SystemExit("No data yet. Run collect.py first.")

    items = {s: load_session(s, args.margin) for s in sessions}
    items = {s: v for s, v in items.items() if v}
    labels = {s: dict(v) for s, v in items.items()}
    wanted = {}
    for s, v in items.items():
        keys = [n for n, _ in v]
        if kind(s) == "yt":
            keys += [f"{n}|a{k}" for n, _ in v for k in range(args.aug)]
        wanted[s] = keys

    def count(k):
        return sum(len(v) for s, v in items.items() if kind(s) == k)
    print(f"Folders: {len(items)}  |  YouTube frames {count('yt')}, "
          f"your recordings {count('real')}, corrections {count('fix')}, "
          f"auto-labeled {count('auto')}")

    print("Loading pretrained image model (downloads once)...")
    cache = EmbedCache(Embedder())
    cache.fill(wanted)

    boost = {}  # (folder, frame name) -> extra weight for hard examples

    # off-field game shots (no turf visible) look most like commercials
    game_frames = [(s, n) for s in items for n, lab in items[s] if lab == 0]
    with ThreadPoolExecutor(os.cpu_count() or 4) as ex:
        def green(sn):
            img = cv2.imread(os.path.join(*sn))
            return 1.0 if img is None else field_fraction(img)
        greens = list(ex.map(green, game_frames))
    offfield = {sn for sn, g in zip(game_frames, greens) if g < OFF_FIELD}
    print(f"Off-field game frames (no field visible): {len(offfield)} of "
          f"{len(game_frames)}, weighted x{args.offfield_boost:g}")

    def gather(sel, originals_only=False):
        Xs, ys, ws = [], [], []
        for s in sel:
            keys = [k for k in wanted[s] if not (originals_only and "|" in k)]
            keys, X = cache.get(s, keys)
            if not keys:
                continue
            Xs.append(X)
            ys.append(np.array([labels[s][k.split("|")[0]] for k in keys]))
            # weight each folder so long games don't drown out short ad clips;
            # corrections count extra since they're exactly your setup
            per = {"yt": 1.0, "real": 3.0, "fix": 5.0, "auto": 4.0}[kind(s)]
            base = per * min(1.0, 300 / len(keys))
            ws.append(np.array([base * boost.get((s, k.split("|")[0]), 1.0)
                                * (args.offfield_boost if (s, k.split("|")[0]) in offfield
                                   else 1.0) for k in keys]))
        if not Xs:
            return np.zeros((0, EMB_DIM)), np.zeros(0), np.zeros(0)
        return np.concatenate(Xs), np.concatenate(ys), np.concatenate(ws)

    # --- evaluation: k-fold by video, every web video scored by a
    #     model that never saw it ---
    yt = [s for s in items if kind(s) == "yt"]
    folds, rng = {}, random.Random(0)
    for cls in ("yt_game_", "yt_ad_"):
        members = sorted(s for s in yt if os.path.basename(s).startswith(cls))
        rng.shuffle(members)
        for i, s in enumerate(members):
            folds[s] = i % args.folds
    n_cls = [sum(os.path.basename(s).startswith(c) for s in yt)
             for c in ("yt_game_", "yt_ad_")]
    real = [s for s in items if kind(s) == "real"]
    if args.quick:
        print("--quick: skipping evaluation.")
    elif min(n_cls) >= args.folds:
        def cross_validate():
            oof = {}
            for fold in range(args.folds):
                tr = [s for s in items if kind(s) != "real" and folds.get(s) != fold]
                head = train_head(*gather(tr), epochs=args.epochs)
                for s in (s for s in yt if folds[s] == fold):
                    keys, X = cache.get(s, [k for k in wanted[s] if "|" not in k])
                    if keys:
                        oof[s] = (predict(head, X), np.array([labels[s][k] for k in keys]))
                if fold == 0 and real:
                    Xr, yr, _ = gather(real)
                    report(predict(head, Xr), yr,
                           "YOUR screen recordings (never trained on, best real-world test)")
            return oof

        print(f"\nCross-validating ({args.folds} folds, split by video)...")
        oof = cross_validate()
        if args.hard_boost > 0:
            # frames the held-out models got wrong (crowd shots, sidelines,
            # close-ups...) get extra weight, then everything is re-checked
            def wrongness(p, y):
                return np.clip((np.where(y == 1, 1 - p, p) - 0.25) / 0.5, 0, 1)
            P0 = np.concatenate([p for p, _ in oof.values()])
            Y0 = np.concatenate([y for _, y in oof.values()])
            before = ((P0 >= 0.5)[Y0 == 1].mean(), (P0 >= 0.5)[Y0 == 0].mean())
            for s_, (p, y) in oof.items():
                names = [k for k in wanted[s_] if "|" not in k and k in cache._cache(s_)]
                for name, wv in zip(names, wrongness(p, y)):
                    if wv > 0:
                        boost[(s_, name)] = 1.0 + args.hard_boost * float(wv)
            print(f"  before hard-example boost: ads caught {before[0]:.1%}, "
                  f"game frames blacked {before[1]:.1%}")
            print(f"  boosting {len(boost)} hard frames x up to {1 + args.hard_boost:.0f}, "
                  "re-checking...")
            oof = cross_validate()
        P = np.concatenate([p for p, _ in oof.values()])
        Y = np.concatenate([y for _, y in oof.values()])
        report(P, Y, "All held-out web videos")
        for g in sorted({group(s) for s in oof}):
            sel = [s for s in oof if group(s) == g]
            report(np.concatenate([oof[s][0] for s in sel]),
                   np.concatenate([oof[s][1] for s in sel]), f"{g}  ({len(sel)} videos)")
        # field vs off-field game shots, reported separately
        on_p, off_p = [], []
        for s_, (p, y) in oof.items():
            if y[0] != 0:
                continue
            names = [k for k in wanted[s_] if "|" not in k and k in cache._cache(s_)]
            for name, q in zip(names, p):
                (off_p if (s_, name) in offfield else on_p).append(q >= 0.5)
        if on_p and off_p:
            print(f"\n  game frames blacked, field visible:    {np.mean(on_p):.1%}  of {len(on_p)}")
            print(f"  game frames blacked, OFF-field shots:  {np.mean(off_p):.1%}  of {len(off_p)}"
                  "   <- crowd/sideline/interviews")
        # worst offenders: often a labeling problem (ads inside a "game" upload,
        # show footage inside an "ad" compilation) rather than a model problem
        games = sorted((float((oof[s][0] >= 0.5).mean()), s) for s in oof if oof[s][1][0] == 0)
        ads = sorted((float((oof[s][0] >= 0.5).mean()), s) for s in oof if oof[s][1][0] == 1)
        print("\n  Games blacked out most (check for commercials inside):")
        for r, s in games[::-1][:3]:
            print(f"    {r:5.1%}  {title(s)}")
        print("  Ads caught least (check for non-ad footage inside):")
        for r, s in ads[:3]:
            print(f"    {r:5.1%}  {title(s)}")
        shortcut_check(list(oof), labels, folds, args.folds)
    else:
        print(f"\n(Need >= {args.folds} game and ad videos for cross-validation; "
              f"have {n_cls[0]} game, {n_cls[1]} ad. Skipping evaluation.)")

    # --- final model on everything ---
    X, y, w = gather(list(items))
    if y.min() == y.max():
        raise SystemExit("Need both game and ad data.")
    head = train_head(X, y, w, epochs=args.epochs)
    # Atomic swap, keeping the previous model: run.py can be (re)started at any
    # moment and must always find a complete, loadable model.
    tmp = MODEL_PATH + ".tmp"
    torch.save({"head": head.state_dict(), "dim": EMB_DIM, "prep": PREP_VERSION}, tmp)
    if os.path.exists(MODEL_PATH):
        shutil.copyfile(MODEL_PATH, PREV_MODEL_PATH)
    os.replace(tmp, MODEL_PATH)
    print(f"Saved as version: {os.path.basename(save_versioned(MODEL_PATH, 'video'))}")
    print(f"\nTrained on {len(y)} frames. Saved {MODEL_PATH}")


if __name__ == "__main__":
    main()
