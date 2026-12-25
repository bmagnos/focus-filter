"""
Record + label frames while you watch.

    python record.py              (waits for a video playing in a browser, then records it)

Hotkeys (work while the browser has focus):
    F8  toggle  GAME <-> AD      (press when a commercial starts / ends)
    F9  toggle  SKIP             (menus, buffering, stuff you don't want trained on)
    Ctrl+C in this terminal to stop.

Label network promos and "coming up next" bumpers however you want the
blocker to treat them. Be consistent.
"""
import argparse
import csv
import os
import time
import winsound

import cv2

from common import DATA_DIR, Capturer, Hotkeys, wait_for_video


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--fps", type=float, default=1.0, help="frames saved per second")
    args = ap.parse_args()

    print("Waiting for a playing video in a browser window...", flush=True)
    region = wait_for_video()
    cap = Capturer(region)
    session = time.strftime("%Y%m%d_%H%M%S")
    out_dir = os.path.join(DATA_DIR, session)
    os.makedirs(out_dir, exist_ok=True)
    f = open(os.path.join(out_dir, "labels.csv"), "w", newline="")
    w = csv.writer(f)
    w.writerow(["file", "t", "label"])

    hk = Hotkeys(["f8", "f9"])
    label, skip = "game", False
    counts = {"game": 0, "ad": 0, "skip": 0}
    period = 1.0 / args.fps
    next_t = time.time()
    n = 0
    print(f"Recording to {out_dir}\nStarting label: GAME.  F8 = toggle ad, F9 = toggle skip.")

    try:
        while True:
            for k in hk.poll():
                if k == "f8":
                    label = "ad" if label == "game" else "game"
                    winsound.Beep(1200 if label == "ad" else 600, 120)
                    print(f"[{time.strftime('%H:%M:%S')}] label -> {label.upper()}")
                elif k == "f9":
                    skip = not skip
                    winsound.Beep(900, 60)
                    print(f"[{time.strftime('%H:%M:%S')}] skip -> {skip}")

            now = time.time()
            if now >= next_t:
                frame = cap.grab()
                name = f"{n:06d}.jpg"
                cv2.imwrite(os.path.join(out_dir, name), frame,
                            [cv2.IMWRITE_JPEG_QUALITY, 85])
                lab = "skip" if skip else label
                w.writerow([name, f"{now:.3f}", lab])
                counts[lab] += 1
                n += 1
                next_t = next_t + period if now - next_t < period else now + period
                if n % 60 == 0:
                    f.flush()
                    print(f"  {n} frames  (game {counts['game']}, ad {counts['ad']}, "
                          f"skip {counts['skip']})  current: {lab.upper()}")
            time.sleep(0.02)
    except KeyboardInterrupt:
        pass
    finally:
        f.close()
        print(f"\nSaved {n} frames: {counts}")


if __name__ == "__main__":
    main()
