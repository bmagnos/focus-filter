"""
Build training data automatically from YouTube. No manual labeling.

    python collect.py                     # uses sources.txt
    python collect.py --workers 16        # more parallel videos
    python collect.py --dry-run           # just list what it would pull

Why it's fast:
  * Never downloads whole videos. It asks yt-dlp for the direct video-stream
    URL and seeks straight to a handful of random timestamps, so it only reads
    a few seconds of video around each sampled frame. A 3-hour game costs a
    few MB instead of ~1 GB.
  * Many videos are processed in parallel (threads; decoding releases the GIL).
  * Resumable: finished videos are skipped on the next run, so you can stop
    any time and add more sources later.

Each video becomes data/yt_game_<id>/ or data/yt_ad_<id>/ with frames and a
labels.csv, which train.py picks up like any other session.

Works on any OS, so you can also run it on a beefier machine and copy data/.
"""
import argparse
import csv
import os
import random
import re
import shutil
import sys
import threading
import time
import zlib
from concurrent.futures import ThreadPoolExecutor, as_completed

# Browser-like user agent for the video requests OpenCV makes.
os.environ.setdefault(
    "OPENCV_FFMPEG_CAPTURE_OPTIONS",
    "user_agent;Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/131.0 Safari/537.36")

import json  # noqa: E402
import urllib.parse  # noqa: E402
import urllib.request  # noqa: E402

import cv2  # noqa: E402
from yt_dlp import YoutubeDL  # noqa: E402

HERE = os.path.dirname(os.path.abspath(__file__))
DATA_DIR = os.path.join(HERE, "data")
SAVE_WIDTH = 320  # must match common.SAVE_WIDTH

# 360p progressive-download (not HLS) video stream, H.264 preferred
FORMAT = ("bv*[height<=360][height>=240][vcodec^=avc1][protocol=https]/"
          "bv*[height<=360][height>=240][protocol=https]/"
          "b[height<=360][protocol=https]")

# Per-class rules
RULES = {
    "game": {
        "min_dur": 20 * 60,       # full / condensed games only
        "max_dur": 5 * 3600,
        "frames": 250,            # frames sampled per video
        "skip_start": 0.04,       # skip intros / outros (fraction of video)
        "skip_end": 0.03,
        "reject": r"madden|simulat|\bcpu\b|ps5|xbox|\b2k\b|react|watch ?party|"
                  r"watchalong|live ?chat|podcast|predict|fantasy|reaction|"
                  r"\blive\b|scoreboard|play-by-play|recap",  # fake "live" streams
        # Only official league/conference channels: their full-game uploads are
        # edited with the commercial breaks removed. Fan re-uploads are often raw
        # TV recordings with the ads still in, which would poison the game class.
        "channels": {
            "UCDVYQ4Zhbm3S2dlz7P1GBDg",  # NFL
            "UC60q_WUDde_NK-ze3frvtiA",  # SEC
            "UCzRWWsFjqHk1an4OnVPsl9g",  # ESPN College Football
            "UC0hy7TcR1gGD8nQBqrF2FaA",  # ACC Digital Network
            "UCLnfOCTbfqMy_3ah8OmTHEQ",  # Big 12 Conference
        },
    },
    "ad": {
        "min_dur": 15,
        "max_dur": 90 * 60,       # compilations allowed
        "frames": None,           # computed: 1 frame per ~4s, 3 to max_frames
        "max_frames": 200,
        "skip_start": 0.0,
        "skip_end": 0.0,
        "reject": r"react|reaction|review|ranking|ranked|breakdown|podcast|"
                  r"worst|explained|behind the scenes|making of|parody|meme|"
                  r"nostalgia critic|retrospective|divides|\bai\b|fake|prompts|"
                  r"recreat|episode|bigg boss|olympic",  # commentary, AI spots, non-US promos
    },
}

# Internet Archive ("ia:<query>" lines in sources.txt), ads only. Titles must say
# commercial/ad, and anything that may mix in show or game footage is dropped.
IA_REQUIRE = re.compile(r"commercial|\bads?\b|advert|tv spot", re.I)
IA_REJECT = re.compile(r"programming|with commercials|no commercials|break|bumper|"
                       r"full tape|tape|broadcast|game\b|episode|show|promo|"
                       r"review|wrestling|news|\bvhs\b|w/|during|segment|&|"
                       r"premiere|tribute|bits\b|funny or die|stay tuned|banned|"
                       r"rejected|remake|releases|#", re.I)
DOWNLOAD_GAMES = False
DELAY = 0.0  # --delay: pause before each video request
LOCAL_FILES = {}  # vid -> path, from --local-games
IA_MAX_FILES = 30  # per item, so one big collection can't dominate

print_lock = threading.Lock()
# Windows consoles default to cp1252; emoji in video titles would crash print()
sys.stdout.reconfigure(errors="replace")


def log(*a):
    with print_lock:
        print(*a, flush=True)


def parse_sources(path):
    """Lines: '<game|ad> <count> <search query or URL>'. # comments allowed."""
    out = []
    for raw in open(path, encoding="utf-8"):
        line = raw.split("#", 1)[0].strip()
        if not line:
            continue
        parts = line.split(None, 2)
        if len(parts) < 3 or parts[0] not in RULES or not parts[1].isdigit():
            sys.exit(f"Bad line in {path}: {raw.strip()}")
        out.append((parts[0], int(parts[1]), parts[2]))
    return out


def http_json(url, params=None):
    if params:
        url += "?" + urllib.parse.urlencode(params, doseq=True)
    req = urllib.request.Request(url, headers={"User-Agent": "focusfilter/1.0"})
    with urllib.request.urlopen(req, timeout=60) as r:
        return json.load(r)


def ia_search(label, count, query):
    if label != "ad":
        sys.exit("ia: sources are for ads only (game footage there includes commercials)")
    try:
        d = http_json("https://archive.org/advancedsearch.php", {
            "q": f"({query}) AND mediatype:movies", "fl[]": ["identifier", "title"],
            "rows": count * 3, "sort[]": "downloads desc", "output": "json"})
    except Exception as e:
        log(f"  ! archive.org search failed for '{query}': {e}")
        return []
    rej = re.compile(RULES["ad"]["reject"], re.I)
    out = []
    for doc in d["response"]["docs"]:
        title = str(doc.get("title") or "")
        if (IA_REQUIRE.search(title) and not IA_REJECT.search(title + " " + doc["identifier"])
                and not rej.search(title)):
            out.append(("ia_" + doc["identifier"], title))
    return out[:count]


def ia_streams(ident):
    """[(url, seconds)] for an item's mp4 files, one per original video."""
    meta = http_json(f"https://archive.org/metadata/{urllib.parse.quote(ident)}")
    best = {}
    for f in meta.get("files", []):
        name, length = f.get("name", ""), f.get("length")
        if not name.lower().endswith(".mp4") or not length:
            continue
        try:
            parts = [float(x) for x in str(length).split(":")]
        except ValueError:
            continue
        secs = sum(v * 60 ** i for i, v in enumerate(reversed(parts)))
        key = f.get("original") or name
        size = int(f.get("size") or 0)
        if key not in best or size < best[key][2]:
            best[key] = (name, secs, size)
    files = sorted(best.values())
    random.Random(ident).shuffle(files)
    return [(f"https://archive.org/download/{urllib.parse.quote(ident)}/"
             f"{urllib.parse.quote(n)}", secs) for n, secs, _ in files[:IA_MAX_FILES]]


def search(label, count, query):
    """Fast metadata-only listing (no per-video page loads)."""
    if query.startswith("ia:"):
        return ia_search(label, count, query[3:].strip())
    target = query if query.startswith("http") else f"ytsearch{count}:{query}"
    opts = {"quiet": True, "no_warnings": True, "extract_flat": "in_playlist",
            "skip_download": True, "playlistend": count}
    try:
        with YoutubeDL(opts) as ydl:
            info = ydl.extract_info(target, download=False)
    except Exception as e:
        log(f"  ! search failed for '{query}': {e}")
        return []
    entries = info.get("entries") or [info]
    rule, rej = RULES[label], re.compile(RULES[label]["reject"], re.I)
    vids = []
    for e in entries:
        if not e or not e.get("id"):
            continue
        dur, title = e.get("duration"), e.get("title") or ""
        if dur is not None and not (rule["min_dur"] <= dur <= rule["max_dur"]):
            continue
        if rej.search(title):
            continue
        if "channels" in rule and e.get("channel_id") not in rule["channels"]:
            continue
        vids.append((e["id"], title))
    return vids


def frame_times(label, duration, rng):
    rule = RULES[label]
    start = duration * rule["skip_start"] + (1.0 if label == "ad" else 30.0)
    end = duration * (1 - rule["skip_end"]) - 1.0
    if end <= start:
        return []
    n = rule["frames"] or max(3, min(rule["max_frames"], int(duration / 4)))
    if label == "ad":
        # evenly spaced with jitter: covers every spot in a compilation
        step = (end - start) / n
        return [start + step * (i + rng.random()) for i in range(n)]
    return sorted(rng.uniform(start, end) for _ in range(n))


def local_vid(filename):
    return "local_" + re.sub(r"[^\w.-]", "_", os.path.splitext(filename)[0])[:60]


def folder_for(label, vid):
    # keep folder names short: Windows paths max out at 260 chars
    short = vid if len(vid) <= 24 else f"{vid[:15]}_{zlib.crc32(vid.encode()):08x}"
    return os.path.join(DATA_DIR, f"yt_{label}_{short}")


def process(label, vid, title):
    final = folder_for(label, vid)
    if os.path.exists(os.path.join(final, "labels.csv")):
        return "skip", 0
    tmp = final + ".partial"
    shutil.rmtree(tmp, ignore_errors=True)

    rule, rng = RULES[label], random.Random(vid)
    if DELAY and vid not in LOCAL_FILES:
        time.sleep(DELAY)
    if vid in LOCAL_FILES:
        path = LOCAL_FILES[vid]
        cap = cv2.VideoCapture(path)
        fps, n = cap.get(cv2.CAP_PROP_FPS), cap.get(cv2.CAP_PROP_FRAME_COUNT)
        cap.release()
        if not fps or not n:
            return "could not open file", 0
        duration = n / fps
        if not (rule["min_dur"] <= duration <= rule["max_dur"]):
            return "wrong length", 0
        streams, source = [(path, duration)], path
    elif vid.startswith("ia_"):
        try:
            streams = [(u, d) for u, d in ia_streams(vid[3:]) if 5 <= d <= rule["max_dur"]]
        except Exception as e:
            return f"resolve failed: {str(e)[:80]}", 0
        if not streams:
            return "no usable stream", 0
        source = f"https://archive.org/details/{vid[3:]}"
    else:
        # --download-games: fetch the whole game once (one request instead of
        # hundreds of remote seeks) into data/videos/ and sample it locally.
        download = DOWNLOAD_GAMES and label == "game"
        opts = {"quiet": True, "no_warnings": True, "format": FORMAT,
                "outtmpl": os.path.join(DATA_DIR, "videos", "%(id)s.%(ext)s")}
        try:
            with YoutubeDL(opts) as ydl:
                info = ydl.extract_info(f"https://www.youtube.com/watch?v={vid}",
                                        download=download)
        except Exception as e:
            return f"resolve failed: {str(e)[:80]}", 0
        stream, duration = info.get("url"), info.get("duration")
        if download:
            stream = info["requested_downloads"][0]["filepath"]
        if not stream or not duration:
            return "no usable stream", 0
        if not (rule["min_dur"] <= duration <= rule["max_dur"]):
            return "wrong length", 0
        streams = [(stream, duration)]
        source = f"https://www.youtube.com/watch?v={vid}"

    # (stream index, timestamp); multi-file archive.org items share the frame cap
    jobs = [(k, t) for k, (_, d) in enumerate(streams) for t in frame_times(label, d, rng)]
    if rule["frames"] is None and len(jobs) > rule["max_frames"]:
        jobs = sorted(rng.sample(jobs, rule["max_frames"]))

    os.makedirs(tmp)
    rows, fails, cap, cur = [], 0, None, None
    for k, t in jobs:
        if k != cur:
            if cap is not None:
                cap.release()
            cap, cur = cv2.VideoCapture(streams[k][0], cv2.CAP_FFMPEG), k
        if not cap.isOpened():
            fails += 1
            continue
        cap.set(cv2.CAP_PROP_POS_MSEC, t * 1000)
        ok, fr = cap.read()
        if not ok or fr is None:
            fails += 1
            if fails >= 5 and not rows:
                break
            continue
        if fr.mean() < 12 or fr.std() < 10:  # black screens / flat title cards
            continue
        h = max(1, round(SAVE_WIDTH * fr.shape[0] / fr.shape[1]))
        fr = cv2.resize(fr, (SAVE_WIDTH, h), interpolation=cv2.INTER_AREA)
        name = f"{len(rows):05d}.jpg"
        cv2.imwrite(os.path.join(tmp, name), fr, [cv2.IMWRITE_JPEG_QUALITY, 85])
        rows.append((name, f"{t:.2f}", label))
    if cap is not None:
        cap.release()

    if not rows:
        shutil.rmtree(tmp, ignore_errors=True)
        return "no frames read", 0
    with open(os.path.join(tmp, "labels.csv"), "w", newline="") as f:
        w = csv.writer(f)
        w.writerow(["file", "t", "label"])
        w.writerows(rows)
    with open(os.path.join(tmp, "source.txt"), "w", encoding="utf-8") as f:
        f.write(f"{source}\n{title}\n")
    os.replace(tmp, final)  # atomic: half-finished videos never look done
    return "ok", len(rows)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--sources", help="default: sources.txt (skipped with --local-games)")
    ap.add_argument("--local-games", metavar="DIR",
                    help="also sample game videos you downloaded yourself "
                         "(must be commercial-free full/condensed games)")
    ap.add_argument("--local-ads", metavar="DIR",
                    help="also sample ad videos you downloaded yourself "
                         "(spots or ad-only compilations, no show/game footage)")
    ap.add_argument("--workers", type=int, default=12)
    ap.add_argument("--dry-run", action="store_true")
    # quick end-to-end runs: fewer videos per source line, fewer frames per video
    ap.add_argument("--per-source", type=int, help="cap results per sources.txt line")
    ap.add_argument("--game-frames", type=int, default=RULES["game"]["frames"])
    ap.add_argument("--max-ad-frames", type=int, default=200)
    ap.add_argument("--download-games", action="store_true",
                    help="download game videos whole to data/videos/ and sample locally")
    ap.add_argument("--delay", type=float, default=0.0,
                    help="seconds to wait before each video (be gentle with YouTube)")
    ap.add_argument("--low-cpu", action="store_true",
                    help="idle priority on the upper half of the cores (Windows)")
    args = ap.parse_args()
    if args.low_cpu and os.name == "nt":
        import ctypes
        k, total = ctypes.windll.kernel32, os.cpu_count() or 2
        n = max(1, total // 2)
        k.SetPriorityClass(ctypes.c_void_p(k.GetCurrentProcess()), 0x40)  # IDLE
        k.SetProcessAffinityMask(ctypes.c_void_p(k.GetCurrentProcess()),
                                 ctypes.c_size_t(((1 << n) - 1) << (total - n)))
        cv2.setNumThreads(n)
    global DOWNLOAD_GAMES, DELAY
    DOWNLOAD_GAMES, DELAY = args.download_games, args.delay
    os.makedirs(DATA_DIR, exist_ok=True)
    RULES["game"]["frames"] = args.game_frames
    RULES["ad"]["max_frames"] = args.max_ad_frames

    if args.sources is None and not (args.local_games or args.local_ads):
        args.sources = os.path.join(HERE, "sources.txt")
    sources = parse_sources(args.sources) if args.sources else []
    if args.per_source:
        sources = [(l, min(n, args.per_source), q) for l, n, q in sources]
    log(f"Searching {len(sources)} sources...")
    jobs, seen = [], set()
    with ThreadPoolExecutor(max(1, min(8, args.workers))) as ex:  # --workers 1: one at a time
        futs = {ex.submit(search, *s): s for s in sources}
        for fut in as_completed(futs):
            label = futs[fut][0]
            for vid, title in fut.result():
                if vid in seen:
                    continue  # same video from two queries (or both classes)
                seen.add(vid)
                jobs.append((label, vid, title))
    for label, folder in (("game", args.local_games), ("ad", args.local_ads)):
        if not folder:
            continue
        for name in sorted(os.listdir(folder)):
            if os.path.splitext(name)[1].lower() in (".mp4", ".mkv", ".webm", ".mov", ".avi"):
                vid = local_vid(name)
                LOCAL_FILES[vid] = os.path.join(folder, name)
                jobs.append((label, vid, name))
    n_game = sum(j[0] == "game" for j in jobs)
    log(f"Found {len(jobs)} videos: {n_game} game, {len(jobs) - n_game} ad")
    if args.dry_run:
        for label, vid, title in jobs:
            log(f"  {label:4}  {vid}  {title[:80]}")
        return

    random.Random(0).shuffle(jobs)  # mix classes so a partial run is balanced
    t0, done, frames = time.time(), 0, {"game": 0, "ad": 0}
    errors = {}
    with ThreadPoolExecutor(args.workers) as ex:
        futs = {ex.submit(process, *j): j for j in jobs}
        for fut in as_completed(futs):
            label, vid, title = futs[fut]
            try:
                status, n = fut.result()
            except Exception as e:
                status, n = f"error: {str(e)[:80]}", 0
                log(f"  ! {vid}: {type(e).__name__}: {e}")
            done += 1
            if status == "ok":
                frames[label] += n
            elif status != "skip":
                errors[status.split(":")[0]] = errors.get(status.split(":")[0], 0) + 1
            if done % 10 == 0 or done == len(jobs):
                rate = done / max(1e-6, time.time() - t0)
                eta = (len(jobs) - done) / max(rate, 1e-6) / 60
                log(f"[{done}/{len(jobs)}] new frames: game {frames['game']}, "
                    f"ad {frames['ad']}  |  {rate * 60:.0f} videos/min, ~{eta:.0f} min left")

    log(f"\nDone in {(time.time() - t0) / 60:.1f} min. New frames: {frames}")
    if errors:
        log(f"Skipped videos: {errors}")
        log("If most failed to resolve, update yt-dlp:  pip install -U yt-dlp")
    log("Next: python train.py")


if __name__ == "__main__":
    main()
