"""
Real broadcasts with real commercial breaks: score them, propose break
boundaries, make frame sheets to verify them by eye, and keep verified labels.

    python breaks.py score  FILE NAME      # 1 Hz video+audio timeline -> broadcasts/NAME.npz
    python breaks.py propose NAME           # candidate breaks + sheets in broadcasts/sheets/NAME/
    python breaks.py sheet  NAME T0 T1      # frame sheet for any time range (seconds)

Verified labels live in broadcasts/NAME.json:
    {"file": "...", "duration": s, "breaks": [[start_s, end_s], ...], "notes": "..."}
They are used to fit BreakTracker's timing and to evaluate decoders
(real break timing, unlike replay.py's spliced streams).
"""
import argparse
import json
import os
import sys

import cv2
import numpy as np

from common import HERE, SAVE_WIDTH, AdGate, Embedder, limit_cpu

BDIR = os.path.join(HERE, "broadcasts")


def frames_at(path, times):
    """Frames (SAVE_WIDTH wide) at the given times, read sequentially (fast)."""
    cap = cv2.VideoCapture(path)
    fps = cap.get(cv2.CAP_PROP_FPS) or 30
    out, idx = [], 0
    for t in times:
        target = int(round(t * fps))
        if target < idx or target - idx > fps * 20:   # far jump: seek
            cap.set(cv2.CAP_PROP_POS_FRAMES, target)
            idx = target
        while idx < target:
            if not cap.grab():
                break
            idx += 1
        ok, fr = cap.read()
        idx += 1
        if not ok:
            out.append(None)
            continue
        h = max(1, round(SAVE_WIDTH * fr.shape[0] / fr.shape[1]))
        out.append(cv2.resize(fr, (SAVE_WIDTH, h), interpolation=cv2.INTER_AREA))
    cap.release()
    return out


def score(path, name, video_only=False):
    """1 Hz timeline: video ad prob, audio ad prob (nan = none), audio info."""
    import torch
    import audio
    from common import MODEL_PATH, make_head
    limit_cpu()
    ck = torch.load(MODEL_PATH, map_location="cpu")
    head = make_head(ck["dim"])
    head.load_state_dict(ck["head"])
    head.eval()
    emb = Embedder(ck)
    cap = cv2.VideoCapture(path)
    dur = cap.get(cv2.CAP_PROP_FRAME_COUNT) / (cap.get(cv2.CAP_PROP_FPS) or 30)
    cap.release()
    n = int(dur)
    pv = np.full(n, np.nan, np.float32)
    vpart = os.path.join(BDIR, f"{name}.video.npy")
    if os.path.exists(vpart):
        pv = np.load(vpart)
        print("  video pass loaded from checkpoint", flush=True)
    for i0 in (range(0, n, 600) if not os.path.exists(vpart) else []):  # 10 min at a time
        ts = list(range(i0, min(n, i0 + 600)))
        frs = frames_at(path, [t + 0.5 for t in ts])
        ok = [k for k, f in enumerate(frs) if f is not None]
        for j in range(0, len(ok), 64):
            b = ok[j:j + 64]
            with torch.inference_mode():
                x = torch.from_numpy(emb.embed([frs[k] for k in b]))
                pv[[ts[k] for k in b]] = torch.sigmoid(head(x).squeeze(1)).numpy()
        print(f"  video {min(n, i0 + 600) / 60:.0f}/{n / 60:.0f} min", flush=True)
    os.makedirs(BDIR, exist_ok=True)
    vpart = os.path.join(BDIR, f"{name}.video.npy")
    np.save(vpart, pv)  # checkpoint: video pass is the slow part
    # audio: 1 s chunks over the whole file, combined like run.py (last 2 s)
    pa, info = np.full(n, np.nan, np.float32), np.zeros(n, np.float32)
    scorer = None if video_only else audio.load_audio_model()
    if scorer is not None:
        levels = []
        for i0 in range(0, n, 600):
            w = audio.read_audio(path, max(0, i0 - 2), min(n, i0 + 600) - max(0, i0 - 2))
            if w is None:
                break
            off = i0 - max(0, i0 - 2)
            for t in range(i0, min(n, i0 + 600)):
                a = (t - i0 + off) * audio.SR
                seg = w[max(0, a - 4 * audio.SR + audio.SR): a + audio.SR]
                if len(seg) < 2 * audio.SR:
                    continue
                r = float(np.sqrt(np.mean(seg[-audio.SR:] ** 2)))
                if r > 1e-4:
                    levels.append(r)
                    del levels[:-60]
                typical = float(np.median(levels)) if levels else 0.0
                res = scorer(seg, typical)
                if res[0] is not None:
                    pa[t], info[t] = res[0], res[1]
            print(f"  audio {min(n, i0 + 600) / 60:.0f}/{n / 60:.0f} min", flush=True)
    os.makedirs(BDIR, exist_ok=True)
    np.savez(os.path.join(BDIR, f"{name}.npz"), pv=pv, pa=pa, info=info, src=path)
    print(f"Saved broadcasts/{name}.npz ({n / 60:.0f} min)")


def sheet(path, t0, t1, out, step=2.0, cols=8):
    ts = list(np.arange(t0, t1, step))
    frs = frames_at(path, ts)
    tiles = []
    for t, f in zip(ts, frs):
        im = np.zeros((108, 192, 3), np.uint8) if f is None else cv2.resize(f, (192, 108))
        m, s = divmod(int(t), 60)
        cv2.putText(im, f"{m}:{s:02d}", (4, 18), 0, 0.55, (0, 255, 255), 2)
        tiles.append(im)
    tiles += [np.zeros((108, 192, 3), np.uint8)] * (-len(tiles) % cols)
    cv2.imwrite(out, np.vstack([np.hstack(tiles[i:i + cols]) for i in range(0, len(tiles), cols)]))


def trim(name):
    """(start_s, end_s) of the game itself, from broadcasts/NAME.trim.json.
    Studio shows before and after are cut off: they are not game and not commercials."""
    f = os.path.join(BDIR, f"{name}.trim.json")
    if not os.path.exists(f):
        return 0, None
    t = json.load(open(f))
    return int(t.get("start", 0)), t.get("end")


def propose(name):
    d = np.load(os.path.join(BDIR, f"{name}.npz"))
    pv, pa, info, path = d["pv"], d["pa"], d["info"], str(d["src"])
    t0, t1 = trim(name)
    w = 0.3 * (0.25 + 0.75 * info)
    p = np.where(np.isnan(pa), pv, (1 - w) * pv + w * np.nan_to_num(pa))
    p = np.nan_to_num(p, nan=0.0)
    g = AdGate(window_s=8.0, min_ad_s=30.0, min_game_s=30.0, fast_after_s=1e9)  # coarse
    state = [g.update(float(q), float(t)) and False or g.ad for t, q in enumerate(p)]
    state = np.array(state, bool)
    edges = np.flatnonzero(np.diff(state.astype(int))) + 1
    breaks, start = [], None
    for e in edges:
        if state[e]:
            start = e
        elif start is not None:
            breaks.append([int(start), int(e)])
            start = None
    breaks = [b for b in breaks if b[0] >= t0 and (t1 is None or b[1] <= t1)]
    sd = os.path.join(BDIR, "sheets", name)
    os.makedirs(sd, exist_ok=True)
    print(f"{len(breaks)} candidate breaks:")
    for k, (a, b) in enumerate(breaks):
        print(f"  {k:2d}  {a // 60}:{a % 60:02d} - {b // 60}:{b % 60:02d}  ({b - a} s)")
        sheet(path, max(0, a - 30), a + 30, os.path.join(sd, f"{k:02d}_start.jpg"))
        sheet(path, max(0, b - 30), b + 30, os.path.join(sd, f"{k:02d}_end.jpg"))
    with open(os.path.join(BDIR, f"{name}.proposed.json"), "w") as f:
        json.dump({"file": path, "duration": int(len(p)), "breaks": breaks}, f, indent=1)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("cmd", choices=["score", "propose", "sheet"])
    ap.add_argument("args", nargs="*")
    ap.add_argument("--video-only", action="store_true")
    a = ap.parse_args()
    sys.stdout.reconfigure(errors="replace")
    if a.cmd == "score":
        score(a.args[0], a.args[1], video_only=a.video_only)
    elif a.cmd == "propose":
        propose(a.args[0])
    else:
        d = np.load(os.path.join(BDIR, f"{a.args[0]}.npz"))
        sheet(str(d["src"]), float(a.args[1]), float(a.args[2]),
              os.path.join(BDIR, "sheets", f"{a.args[0]}_{a.args[1]}_{a.args[2]}.jpg"))


if __name__ == "__main__":
    main()
