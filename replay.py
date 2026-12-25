"""
Offline test of the live blocker: splices a game file and ad files into one
"stream" (e.g. 6 min game, 2 min ads, repeat), samples it at 4 checks per
second, and runs the same decision logic as run.py: AdGate (incl. the fast
path), and the video+audio blend (audio weight scaled by informativeness,
audio veto on the fast path). Reports what you'd actually experience: ad time
blacked out, game time wrongly blacked out, reaction delays, switches.

Video AND audio models are retrained WITHOUT the replayed files (seconds,
from train.py's feature cache and audio.py's audio_cache).

    python train.py                      # once, builds the video feature cache
    python audio.py --local-games G --local-ads A   # once, builds the audio cache
    python replay.py --game GAME.mp4 --ads AD1.mp4 AD2.mp4
    python replay.py --game ... --ads ... --audio-weight 0.4 --on 0.8
    python replay.py --game ... --ads ... --sweep    # rank settings incl. audio weight

Scored streams are cached per game/ads (replay_cache/), so sweeps are instant.
"""
import argparse
import glob
import itertools
import json
import os
import random
import zlib

import cv2
import numpy as np

import audio
import collect
import train
from common import (DATA_DIR, EMB_DIM, HERE, SAVE_WIDTH, AdGate, Embedder, limit_cpu)

POLL_S = 0.25  # checks per second in the replay
CACHE_DIR = os.path.join(HERE, "replay_cache")
VIDEO_EXT = (".mp4", ".mkv", ".webm", ".mov", ".avi")


def heldout_head(exclude, epochs):
    """Train the video classifier on cached features of every folder except `exclude`."""
    sessions = sorted(d for d in glob.glob(os.path.join(DATA_DIR, "*"))
                      if os.path.exists(os.path.join(d, "labels.csv"))
                      and os.path.normpath(d) not in exclude)
    cache = train.EmbedCache(embedder=None)
    Xs, ys, ws = [], [], []
    for s in sessions:
        lab = dict(train.load_session(s, 2.0))
        c = cache._cache(s)
        keys = [k for k in c if k.split("|")[0] in lab]
        if not keys:
            continue
        Xs.append(np.stack([c[k] for k in keys]))
        ys.append(np.array([lab[k.split("|")[0]] for k in keys]))
        per = {"yt": 1.0, "real": 3.0, "fix": 5.0, "auto": 4.0}[train.kind(s)]
        ws.append(np.full(len(keys), per * min(1.0, 300 / len(keys))))
    if not Xs:
        raise SystemExit("No cached features. Run train.py first.")
    return train.train_head(np.concatenate(Xs), np.concatenate(ys),
                            np.concatenate(ws), epochs=epochs)


def heldout_audio(exclude_paths, game_dir, ad_dir):
    """Audio chunk model trained on cached audio of every local file except the
    replayed ones. Returns predict_feats or None (no audio cache yet)."""
    files = []
    for d, y in ((game_dir, 0), (ad_dir, 1)):
        if d and os.path.isdir(d):
            files += [(os.path.join(d, f), y) for f in sorted(os.listdir(d))
                      if os.path.splitext(f)[1].lower() in VIDEO_EXT]
    keep = [(f, y) for f, y in files
            if os.path.normcase(os.path.abspath(f)) not in exclude_paths]
    data = [audio.file_data(f, y, 150) for f, y in keep]
    data = [d for d in data if len(d["y"])]
    if not data:
        return None
    pf, *_ = audio.fit_chunk_model(data)
    return pf


def read_segment(path, start_s, length_s):
    """Frames every POLL_S seconds from [start, start+length), like a screen capture."""
    cap = cv2.VideoCapture(path)
    fps = cap.get(cv2.CAP_PROP_FPS) or 30
    cap.set(cv2.CAP_PROP_POS_MSEC, start_s * 1000)
    step = max(1, int(round(fps * POLL_S)))
    out = []
    while len(out) < int(length_s / POLL_S):
        for _ in range(step - 1):
            if not cap.grab():
                break
        ok, fr = cap.read()
        if not ok:
            break
        h = max(1, round(SAVE_WIDTH * fr.shape[0] / fr.shape[1]))
        out.append(cv2.resize(fr, (SAVE_WIDTH, h), interpolation=cv2.INTER_AREA))
    cap.release()
    return out


def duration(path):
    cap = cv2.VideoCapture(path)
    d = cap.get(cv2.CAP_PROP_FRAME_COUNT) / (cap.get(cv2.CAP_PROP_FPS) or 30)
    cap.release()
    return d


def audio_track(path, start_s, n, apf, levels, span, recency):
    """Per-sample audio score + informativeness for n samples starting at start_s,
    the way run.py computes them: last `span` 1 s chunks, informativeness-weighted
    with recency, typical level = median 1 s level over the last minute."""
    pa, info = np.full(n, np.nan, np.float32), np.zeros(n, np.float32)
    secs = int(np.ceil(n * POLL_S)) + 1
    wave = audio.read_audio(path, start_s - span, secs + span)
    if wave is None or apf is None:
        return pa, info
    cs = audio.chunk_stats(wave)  # chunk j covers [start - span + j, start - span + j + 1)
    feats = [c[0] for c in cs]
    ok = [i for i, f in enumerate(feats) if f is not None]
    probs = np.full(len(cs), np.nan, np.float32)
    if ok:
        probs[ok] = apf(np.stack([feats[i] for i in ok]))
    for i in range(n):
        tau = int(i * POLL_S)                 # whole seconds into the segment
        last = tau + span - 1                 # chunk ending at start + tau
        idx = [j for j in range(last - span + 1, last + 1) if 0 <= j < len(cs)]
        for j in idx:
            if cs[j][1] > 1e-4 and (not levels or levels[-1][0] != (start_s, j)):
                levels.append(((start_s, j), cs[j][1]))
        del levels[:-60]
        typical = float(np.median([v for _, v in levels])) if levels else 0.0
        good = [j for j in idx if not np.isnan(probs[j])]
        if not good or typical <= 0:
            continue
        inf = audio.informativeness([cs[j][1] / typical for j in good], [cs[j][2] for j in good])
        pa[i] = audio.combine(probs[good], inf, recency)
        info[i] = float(np.mean(inf))
    return pa, info


def build_stream(args):
    """Decode + score the spliced stream (slow), or load it from the cache.
    Returns (video probs, audio probs (nan = none), audio info, truth)."""
    os.makedirs(CACHE_DIR, exist_ok=True)
    key = json.dumps([os.path.abspath(args.game), sorted(map(os.path.abspath, args.ads)),
                      args.minutes, args.game_block, args.ad_block,
                      os.path.getmtime(os.path.join(HERE, "model.pt")),
                      os.path.getmtime(audio.AUDIO_MODEL_PATH)
                      if os.path.exists(audio.AUDIO_MODEL_PATH) else 0])
    cache = os.path.join(CACHE_DIR, f"{zlib.crc32(key.encode()):08x}.npz")
    if os.path.exists(cache):
        c = np.load(cache)
        print("Using cached replay scores.")
        return c["pv"], c["pa"], c["info"], c["truth"]
    files = [("game", args.game)] + [("ad", a) for a in args.ads]
    exclude = {os.path.normpath(collect.folder_for(lab, collect.local_vid(os.path.basename(f))))
               for lab, f in files}
    print("Training video + audio models that never saw these files...", flush=True)
    head = heldout_head(exclude, args.epochs)
    apf = heldout_audio({os.path.normcase(os.path.abspath(f)) for _, f in files},
                       os.path.dirname(args.game), os.path.dirname(args.ads[0]))
    if apf is None:
        print("  (no audio cache: run audio.py first; replaying video only)")

    rng = random.Random(0)
    gdur = duration(args.game)
    gpos = gdur * 0.1
    ad_pos = {a: rng.uniform(0, max(0, duration(a) - args.ad_block * 60)) for a in args.ads}
    emb, feats, truth, pas, infos, levels = Embedder(), [], [], [], [], []
    t_total, k = 0.0, 0
    while t_total < args.minutes * 60:
        is_ad = k % 2 == 1
        length = (args.ad_block if is_ad else args.game_block) * 60
        if is_ad:
            src = args.ads[(k // 2) % len(args.ads)]
            start = ad_pos[src]
            ad_pos[src] = (ad_pos[src] + length) % max(1, duration(src) - length)
        else:
            src, start = args.game, gpos
            gpos = (gpos + length) % (gdur * 0.9)
        seg = read_segment(src, start, length)
        feats += [emb.embed(seg[i:i + 64]) for i in range(0, len(seg), 64)]
        a, inf = audio_track(src, start, len(seg), apf, levels, args.audio_span, args.audio_recency)
        pas.append(a), infos.append(inf)
        truth += [int(is_ad)] * len(seg)
        t_total += len(seg) * POLL_S
        k += 1
        print(f"  decoded + scored {t_total / 60:.0f}/{args.minutes:.0f} min", flush=True)
    X = np.concatenate(feats) if feats else np.zeros((0, EMB_DIM))
    pv = train.predict(head, X.astype(np.float32))
    pa, info, truth = np.concatenate(pas), np.concatenate(infos), np.array(truth)
    np.savez(cache, pv=pv, pa=pa, info=info, truth=truth)
    return pv, pa, info, truth


def simulate(pv, pa, info, truth, on, off, window, min_ad, min_game, w_audio):
    """run.py's decision logic: blend, fast-path veto, AdGate."""
    gate = AdGate(on, off, window, min_ad, min_game)
    has_a = ~np.isnan(pa)
    w_eff = w_audio * (0.25 + 0.75 * info)
    pf = np.where(has_a, (1 - w_eff) * pv + w_eff * np.nan_to_num(pa), pv)
    veto = has_a & (np.nan_to_num(pa, nan=1.0) < 0.2) & (info >= 0.5)
    fast = np.where(veto, np.minimum(pv, pf), pv)
    state, switches, false_on = [], 0, 0
    for i in range(len(pv)):
        if gate.update(float(pf[i]), i * POLL_S, fast_p=float(fast[i])):
            switches += 1
            false_on += int(gate.ad and truth[i] == 0)
        state.append(gate.ad)
    state = np.array(state)
    on_delay, off_delay = [], []
    edges = np.flatnonzero(np.diff(truth)) + 1
    for e in edges:
        want = bool(truth[e])
        end = edges[edges > e][0] if (edges > e).any() else len(truth)
        hit = np.flatnonzero(state[e:end] == want)
        (on_delay if want else off_delay).append(hit[0] * POLL_S if len(hit) else None)
    hours = len(truth) * POLL_S / 3600
    return {"state": state, "edges": edges, "switches": switches, "false_on": false_on,
            "false_per_h": false_on / hours, "ad_cov": state[truth == 1].mean(),
            "game_black": state[truth == 0].mean(), "on_delay": on_delay,
            "off_delay": off_delay, "hours": hours}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--game", required=True, help="commercial-free game video")
    ap.add_argument("--ads", nargs="+", required=True, help="ad video(s)")
    ap.add_argument("--minutes", type=float, default=24)
    ap.add_argument("--game-block", type=float, default=6, help="minutes of game between breaks")
    ap.add_argument("--ad-block", type=float, default=2, help="minutes per ad break")
    ap.add_argument("--on", type=float, default=0.85)
    ap.add_argument("--off", type=float, default=0.35)
    ap.add_argument("--min-ad", type=float, default=10.0)
    ap.add_argument("--min-game", type=float, default=6.0)
    ap.add_argument("--window", type=float, default=2.0, help="seconds of averaging")
    ap.add_argument("--audio-weight", type=float, default=0.3)
    ap.add_argument("--audio-span", type=int, default=2, help="1 s audio chunks combined")
    ap.add_argument("--audio-recency", type=float, default=0.6)
    ap.add_argument("--sweep", action="store_true",
                    help="rank --audio-weight/--on/--off/--window by false blackouts")
    ap.add_argument("--epochs", type=int, default=30)
    args = ap.parse_args()

    limit_cpu()
    pv, pa, info, truth = build_stream(args)
    print(f"Audio available for {np.mean(~np.isnan(pa)):.0%} of the stream.")

    if args.sweep:
        rows = []
        for w, on, off, window in itertools.product(
                (0.0, 0.15, 0.3, 0.45, 0.6), (0.75, 0.8, 0.85, 0.9), (0.35, 0.5), (2, 3, 4)):
            r = simulate(pv, pa, info, truth, on, off, window, args.min_ad, args.min_game, w)
            got = [d for d in r["on_delay"] if d is not None]
            back = [d for d in r["off_delay"] if d is not None]
            rows.append((r["false_on"], -r["ad_cov"], np.median(got) if got else 99,
                         w, on, off, window, r, np.median(back) if back else 99))
        print("\n  best setting for each audio weight:")
        print("  audio  false/h  ad covered  game blacked  ad delay  back in   --on  --off  --window")
        for w in (0.0, 0.15, 0.3, 0.45, 0.6):
            f, _, d, w_, on, off, window, r, b = min(x for x in rows if x[3] == w)
            print(f"  {w:5.2f}  {r['false_per_h']:6.1f}   {r['ad_cov']:8.1%}   {r['game_black']:9.1%}"
                  f"   {d:6.1f}s  {b:6.1f}s   {on:5}  {off:5}  {window:7}")
        return

    r = simulate(pv, pa, info, truth, args.on, args.off, args.window, args.min_ad,
                 args.min_game, args.audio_weight)
    state, edges, on_delay, off_delay = r["state"], r["edges"], r["on_delay"], r["off_delay"]
    switches, false_on, hours = r["switches"], r["false_on"], r["hours"]

    def fmt(ds):
        got = [d for d in ds if d is not None]
        miss = len(ds) - len(got)
        s = f"median {np.median(got):.1f}s, worst {max(got):.1f}s" if got else "never"
        return s + (f"  ({miss} missed entirely)" if miss else "")

    print(f"\nReplay: {len(truth) * POLL_S / 60:.0f} min, {len(edges) // 2 + 1} ad breaks")
    print(f"  ad time blacked out:        {state[truth == 1].mean():.1%}   (want high)")
    print(f"  game time blacked out:      {state[truth == 0].mean():.1%}   (want ~0)")
    print(f"  false blackouts during game: {false_on}  ({false_on / hours:.1f}/hour)")
    print(f"  delay to black out an ad:   {fmt(on_delay)}")
    print(f"  delay to restore the game:  {fmt(off_delay)}")
    print(f"  switches: {switches}  ({switches / hours:.0f}/hour)")
    per10 = int(10 / POLL_S)
    row = lambda a: "".join("#" if a[i:i + per10].mean() > 0.5 else "."  # noqa: E731
                            for i in range(0, len(a), per10))
    print("\n  each char = 10s   # = ad / blacked out")
    print("  truth:   " + row(np.asarray(truth, float)))
    print("  blocker: " + row(state.astype(float)))


if __name__ == "__main__":
    main()
