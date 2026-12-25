"""
Find edge cases: scan your commercial-free game files at fresh timestamps and
keep the frames the current model wrongly finds ad-like (crowd shots,
sidelines, close-ups, studio graphics...). They are added to that game's
training folder as game frames, so the next train.py learns them. Also saves
a contact sheet (edge_cases.jpg) of the hardest ones so you can see what they are.

    python mine.py --local-games C:/Users/you/Downloads/focusfilter-games
    python train.py
"""
import argparse
import csv
import os
import random
from concurrent.futures import ThreadPoolExecutor

import cv2
import numpy as np
import torch

import collect
from common import (HERE, MODEL_PATH, OFF_FIELD, PREP_VERSION, SAVE_WIDTH, Embedder,
                    field_fraction, limit_cpu, make_head)

VIDEO_EXT = (".mp4", ".mkv", ".webm", ".mov", ".avi")


def sample(path, n, seed):
    """n frames at random times (skipping intro/outro), SAVE_WIDTH wide."""
    cap = cv2.VideoCapture(path)
    fps, total = cap.get(cv2.CAP_PROP_FPS) or 30, cap.get(cv2.CAP_PROP_FRAME_COUNT)
    dur = total / fps if total else 0
    rng = random.Random(seed)
    out = []
    for t in sorted(rng.uniform(dur * 0.04, dur * 0.97) for _ in range(n)):
        cap.set(cv2.CAP_PROP_POS_MSEC, t * 1000)
        ok, fr = cap.read()
        if not ok or fr is None or fr.mean() < 12 or fr.std() < 10:
            continue
        h = max(1, round(SAVE_WIDTH * fr.shape[0] / fr.shape[1]))
        out.append((t, cv2.resize(fr, (SAVE_WIDTH, h), interpolation=cv2.INTER_AREA)))
    cap.release()
    return out


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--local-games", required=True, metavar="DIR")
    ap.add_argument("--per-game", type=int, default=300, help="frames to scan per game")
    ap.add_argument("--threshold", type=float, default=0.3,
                    help="keep game frames the model scores at least this ad-like")
    ap.add_argument("--offfield", type=int, default=60,
                    help="also keep up to this many off-field frames per game "
                         "(crowd/sideline/interviews), even if the model gets them right")
    args = ap.parse_args()
    print(f"Using {limit_cpu()} CPU cores at low priority.")

    ck = torch.load(MODEL_PATH, map_location="cpu")
    if ck.get("prep") != PREP_VERSION:
        raise SystemExit("model.pt is from older preprocessing; run train.py first.")
    head = make_head(ck["dim"])
    head.load_state_dict(ck["head"])
    head.eval()
    emb = Embedder(ck)

    games = [(f, collect.folder_for("game", collect.local_vid(f)))
             for f in sorted(os.listdir(args.local_games))
             if os.path.splitext(f)[1].lower() in VIDEO_EXT]
    games = [(f, d) for f, d in games if os.path.exists(os.path.join(d, "labels.csv"))]
    print(f"Scanning {len(games)} games, {args.per_game} fresh frames each...")

    def job(fd):
        f, d = fd
        done = sum(n.startswith("m") for n in os.listdir(d))  # new times on re-runs
        return fd, sample(os.path.join(args.local_games, f), args.per_game, f"{f}|mine|{done}")

    hard_all, scanned = [], 0
    with ThreadPoolExecutor(2) as ex:  # 2 decoders at a time: gentle on the CPU
        for (f, d), frames in ex.map(job, games):
            if not frames:
                continue
            X = np.concatenate([emb.embed([fr for _, fr in frames[i:i + 64]])
                                for i in range(0, len(frames), 64)])
            with torch.inference_mode():
                p = torch.sigmoid(head(torch.from_numpy(X)).squeeze(1)).numpy()
            scanned += len(frames)
            keep = [(t, fr, float(q)) for (t, fr), q in zip(frames, p) if q >= args.threshold]
            hard = len(keep)
            taken = {t for t, _, _ in keep}
            extra = [(t, fr, float(q)) for (t, fr), q in zip(frames, p)
                     if t not in taken and field_fraction(fr) < OFF_FIELD]
            keep += extra[:args.offfield]
            start = sum(n.startswith("m") for n in os.listdir(d))
            with open(os.path.join(d, "labels.csv"), "a", newline="") as fh:
                w = csv.writer(fh)
                for i, (t, fr, q) in enumerate(keep):
                    name = f"m{start + i:05d}.jpg"
                    cv2.imwrite(os.path.join(d, name), fr, [cv2.IMWRITE_JPEG_QUALITY, 85])
                    w.writerow([name, f"{t:.2f}", "game"])
            hard_all += [(q, fr) for _, fr, q in keep[:hard]]
            print(f"  {f[:60]:60}  {hard:3d} hard + {len(keep) - hard:3d} off-field"
                  f" of {len(frames)}  (mean ad prob {p.mean():.2f})")

    print(f"\nAdded {len(hard_all)} edge-case game frames out of {scanned} scanned "
          f"({len(hard_all) / max(1, scanned):.1%}).")
    if hard_all:  # contact sheet of the hardest, to eyeball what they are
        hard_all.sort(key=lambda x: -x[0])
        tiles = []
        for q, fr in hard_all[:24]:
            t = cv2.resize(fr, (240, 135))
            cv2.putText(t, f"{q:.2f}", (6, 22), cv2.FONT_HERSHEY_SIMPLEX, 0.7, (0, 255, 255), 2)
            tiles.append(t)
        tiles += [np.zeros_like(tiles[0])] * (-len(tiles) % 6)
        sheet = np.vstack([np.hstack(tiles[i:i + 6]) for i in range(0, len(tiles), 6)])
        cv2.imwrite(os.path.join(HERE, "edge_cases.jpg"), sheet)
        print("Hardest ones: edge_cases.jpg")
    print("Next: python train.py")


if __name__ == "__main__":
    main()
