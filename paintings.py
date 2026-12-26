"""Pictures for the overlay. None are in the repo: paintings.json lists 612 public-domain
Renaissance paintings with a short note and a link to the image at the museum that owns
each one. run.py fetches them into paintings/ in the background, a few per minute, so the
first breaks may still be black. To fetch them all now:

    python paintings.py

Own pictures: put them in paintings/ with a credits.json, a list of
{"file": "a.jpg", "title": "...", "artist": "...", "date": "...", "note": "..."}."""
import json
import os
import random
import subprocess
import sys
import threading
import time
from urllib.parse import quote, urlsplit

# where the program's own files are (models, lists); _MEIPASS: inside the packaged engine
HERE = getattr(sys, "_MEIPASS", None) or os.path.dirname(os.path.abspath(__file__))
# everything written while running goes here, so an update never touches it
USER_DIR = os.environ.get("FOCUSFILTER_USER") or HERE
FOLDER = os.path.join(USER_DIR, "paintings")
LIST = os.path.join(HERE, "paintings.json")
MAX_SIDE = 1600   # pixels; what is kept on disk
PAUSE_S = 3.0     # between two downloads: easy on the museums and on the stream
GIVE_UP = 5       # failures in a row at one museum: leave it until the next start


def load():
    """Everything listed: ours first, then the user's own."""
    out, seen = [], set()
    for path in (LIST, os.path.join(FOLDER, "credits.json")):
        try:
            with open(path, encoding="utf-8") as f:
                items = json.load(f)
        except (OSError, ValueError):
            continue
        for m in items:
            if m.get("file") and m["file"] not in seen:
                seen.add(m["file"])
                out.append(m)
    return out


def path_of(m):
    """Where the picture is on disk, or None. Downloads are kept as .jpg."""
    base = os.path.join(FOLDER, m["file"])
    for p in (base, os.path.splitext(base)[0] + ".jpg"):
        if os.path.exists(p):
            return p
    return None


def fetch(m):
    """Download one picture and keep a copy of screen size. True if it worked."""
    from PIL import Image
    if urlsplit(m["url"]).scheme != "https":
        return False
    os.makedirs(FOLDER, exist_ok=True)
    dest = os.path.splitext(os.path.join(FOLDER, os.path.basename(m["file"])))[0] + ".jpg"
    raw = dest + ".tmp"
    # Windows' own curl: Python can't check the certificates of some of these sites
    curl = os.path.join(os.environ.get("SystemRoot", r"C:\Windows"), "System32", "curl.exe")
    try:
        subprocess.run([curl, "-sfL", "--proto", "=https", "--proto-redir", "=https", "-A", "focusfilter",
                        "--max-time", "60", "--limit-rate", "800K", "--max-filesize", "40000000",
                        "-o", raw, quote(m["url"], safe=":/!,?=&%")],
                       check=True, creationflags=0x08004000)  # no window, low priority
        with Image.open(raw) as im:
            im.draft("RGB", (MAX_SIDE, MAX_SIDE))
            im = im.convert("RGB")
            im.thumbnail((MAX_SIDE, MAX_SIDE), Image.LANCZOS)
            im.save(raw, "JPEG", quality=88)
        os.replace(raw, dest)
        return True
    except (OSError, ValueError, subprocess.SubprocessError, Image.DecompressionBombError):
        return False
    finally:
        if os.path.exists(raw):
            os.remove(raw)


def fetch_missing(stop=lambda: False, pause=PAUSE_S, say=None):
    """Fetch what isn't there yet, in random order. Returns how many were added."""
    todo = [m for m in load() if m.get("url") and path_of(m) is None]
    random.shuffle(todo)
    failed, added = {}, 0
    for n, m in enumerate(todo, 1):
        host = urlsplit(m["url"]).netloc
        if failed.get(host, 0) >= GIVE_UP:
            continue
        if stop():
            break
        ok = fetch(m)
        failed[host] = 0 if ok else failed.get(host, 0) + 1
        added += ok
        if say:
            say(f"{n}/{len(todo)}  {'ok' if ok else 'failed'}  {m['title']}")
        time.sleep(pause)
    return added


def fetch_in_background():
    """Returns how many are still to come."""
    todo = sum(1 for m in load() if m.get("url") and path_of(m) is None)
    if todo:
        threading.Thread(target=fetch_missing, daemon=True).start()
    return todo


class Deck:
    """A different picture each time; no repeats until all that are there were shown."""

    def __init__(self):
        self.items, self.shown = load(), set()

    def next(self):
        """(image, its entry), or (None, None) if there are no pictures yet."""
        from PIL import Image
        for _ in range(5):
            have = [m for m in self.items if path_of(m)]
            if not have:
                break
            fresh = [m for m in have if m["file"] not in self.shown]
            if not fresh:
                self.shown.clear()
                fresh = have
            m = random.choice(fresh)
            self.shown.add(m["file"])
            path = path_of(m)
            try:
                with Image.open(path) as im:
                    return im.convert("RGB"), m
            except (OSError, ValueError):  # damaged file
                if m.get("url"):
                    try:
                        os.remove(path)  # it's fetched again at the next start
                    except OSError:
                        pass
        return None, None


if __name__ == "__main__":
    n = fetch_missing(pause=1.0, say=lambda s: print(s, flush=True))
    left = sum(1 for m in load() if m.get("url") and path_of(m) is None)
    print(f"{n} added, {left} missing." + (" Run it again later for the rest." if left else ""))
    sys.exit(0)
