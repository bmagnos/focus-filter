"""
Pull many frames out of the local game/ad videos, for mega/sweep.py.

    python mega/extract.py --local-games DIR --local-ads DIR [--broadcast broadcasts/tv_2008.json]

One game frame a second and 2.5 ad frames a second: ~200,000 in all, about an hour on
the laptop. (--every 5 or more reads only keyframes: minutes, but far fewer.) Frames go to data_mega/ in the same layout as data/ (labels.csv,
source.txt, 320 px JPGs); that folder isn't committed because it can always be
rebuilt. Resumable: finished videos are skipped. Runs at reduced priority.

--broadcast: a recording WITH its real commercials plus the hand-checked segments
(broadcasts/*.json). Saved as bc_<name>: mega/sweep.py only ever tests on it.
"""
import argparse
import csv
import json
import os
import shutil
import sys
import time
from concurrent.futures import ProcessPoolExecutor, as_completed

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, HERE)
OUT = os.path.join(HERE, "data_mega")
VIDEO = (".mp4", ".mkv", ".webm")
SKIP = {"game": (0.02, 0.03), "ad": (0.0, 0.0)}  # intro / end screens
# Ad breaks left in "commercial-free" uploads (all games scanned, seconds): not used.
DROP = {"yt_game_local_Super_Bow_8756752d": [(5000, 5121)]}


def segments_of(j):
    """[(start, end, label)] from a broadcasts/*.json: breaks are ads, the rest game,
    minus the excluded parts (studio segments...)."""
    cuts = sorted([(a, b, "ad") for a, b in j["breaks"]] + [(a, b, "skip") for a, b in j.get("exclude", [])])
    out, at = [], j["start"]
    for a, b, lab in cuts:
        out += [(at, a, "game"), (a, b, lab)]
        at = b
    return out + [(at, j["end"], "game")]


def label_at(segments, t):
    for a, b, lab in segments:
        if a + 1.5 <= t <= b - 1.5:  # not right at a switch
            return lab
    return None


def finish(tmp, out):
    """Rename when complete. Windows refuses while anything (a virus scan, a folder
    listing) has the folder open, so keep trying for a minute."""
    for i in range(60):
        try:
            return os.rename(tmp, out)
        except OSError:
            if i == 59:
                raise
            time.sleep(1)


def frames(c, s, bad):
    """Decode, stepping over damaged packets (downloads have a few). After one, pictures
    are smeared until the next keyframe, so those are dropped too. bad[0] counts them."""
    import av
    clean = True
    for packet in c.demux(s):
        try:
            got = packet.decode()
        except av.error.InvalidDataError:
            bad[0] += 1
            clean = False
            continue
        for fr in got:
            clean = clean or bool(fr.key_frame)
            if clean:
                yield fr


def extract(path, label, folder, every, segments):
    import av
    import cv2

    from common import SAVE_WIDTH, limit_cpu
    limit_cpu(0.5)
    cv2.setNumThreads(1)
    out = os.path.join(OUT, folder)
    if os.path.exists(os.path.join(out, "labels.csv")):
        return folder, -1
    tmp = out + ".partial"
    if os.path.exists(os.path.join(tmp, "source.txt")):  # complete (written last), only the rename failed
        finish(tmp, out)
        return folder, -1
    shutil.rmtree(tmp, ignore_errors=True)
    os.makedirs(tmp, exist_ok=True)
    c = av.open(path)
    s = c.streams.video[0]
    s.codec_context.skip_frame = "NONKEY" if every >= 5 else "NONREF"
    s.codec_context.thread_count = 1
    dur = c.duration / 1e6
    lo, hi = (dur * SKIP[label][0], dur * (1 - SKIP[label][1])) if label else (0, dur)
    rows, last, bad = [], -1e9, [0]
    for fr in frames(c, s, bad):
        t = fr.time
        if t is None or t < lo or t > hi or t - last < every:
            continue
        if any(a <= t <= b for a, b in DROP.get(folder, ())):
            continue
        lab = label or label_at(segments, t)
        if lab not in ("game", "ad"):
            continue
        img = fr.to_ndarray(format="bgr24")
        if img.mean() < 8:  # black frame between shots
            continue
        h = max(1, round(img.shape[0] * SAVE_WIDTH / img.shape[1]))
        img = cv2.resize(img, (SAVE_WIDTH, h), interpolation=cv2.INTER_AREA)
        name = f"{int(t * 1000):09d}.jpg"
        cv2.imwrite(os.path.join(tmp, name), img, [cv2.IMWRITE_JPEG_QUALITY, 88])
        rows.append((name, f"{t:.3f}", lab))
        last = t
    c.close()
    if bad[0]:
        print(f"{folder}: skipped {bad[0]} damaged packets", flush=True)
    with open(os.path.join(tmp, "labels.csv"), "w", newline="") as f:
        w = csv.writer(f)
        w.writerow(["file", "t", "label"])
        w.writerows(rows)
    with open(os.path.join(tmp, "source.txt"), "w", encoding="utf-8") as f:
        f.write(f"{path}\n{os.path.basename(path)}\n")
    finish(tmp, out)
    return folder, len(rows)


def main():
    from collect import folder_for, local_vid
    ap = argparse.ArgumentParser()
    ap.add_argument("--local-games")
    ap.add_argument("--local-ads")
    ap.add_argument("--broadcast", action="append", default=[], metavar="JSON")
    ap.add_argument("--every", type=float, default=1.0, help="games: seconds between frames")
    ap.add_argument("--every-ad", type=float, default=0.4, help="ads: seconds between frames (short and all different)")
    ap.add_argument("--workers", type=int, default=3)
    args = ap.parse_args()
    jobs = []
    for d, label, every in ((args.local_games, "game", args.every), (args.local_ads, "ad", args.every_ad)):
        for f in sorted(os.listdir(d)) if d else []:
            if f.lower().endswith(VIDEO):
                name = os.path.basename(folder_for(label, local_vid(f)))  # same name as in data/
                jobs.append((os.path.join(d, f), label, name, every, None))
    for js in args.broadcast:
        with open(js) as f:
            j = json.load(f)
        name = "bc_" + os.path.splitext(os.path.basename(js))[0]
        jobs.append((j["file"], None, name, args.every_ad, segments_of(j)))
    total = 0
    with ProcessPoolExecutor(args.workers) as ex:
        futs = {ex.submit(extract, *j): j[2] for j in jobs}
        for i, fu in enumerate(as_completed(futs), 1):
            try:
                name, n = fu.result()
            except Exception as e:
                print(f"[{i}/{len(jobs)}] FAILED {futs[fu]}: {e}", flush=True)
                continue
            total += max(n, 0)
            print(f"[{i}/{len(jobs)}] {name}: {'already done' if n < 0 else f'{n} frames'}", flush=True)
    print(f"New frames: {total}")


if __name__ == "__main__":
    main()
