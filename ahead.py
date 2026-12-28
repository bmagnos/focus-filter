"""The detector for FocusFilter's own browser (browser/). It gets frames some seconds before
they are shown, so it can take its time to decide and still be exact: when it is sure that
a break began, it looks back for the frame where it did, and the browser covers the video
when that frame is due.

Reads one JSON object per line and answers the same way:
    {"s": id, "at": seconds, "jpeg": base64}    a frame; `at` is its time in the stream
    {"cmd": "wrong", "s": id, "now": seconds}   F9: it's wrong right now
    {"cmd": "pause", "on": true}
    -> {"s": id, "cut": seconds, "ad": true}    from this moment on it's an ad (or not)
    -> {"s": id, "state": "waiting" | "watching" | "ad" | "paused"}
    -> {"picture": base64, "title": ..., "note": ...}   for the next break
    {"s": id, "heard": seconds, "sound": base64}   a second of sound that ends at `heard`,
                                                   16 kHz mono, 16 bit
Works without the sound too. Ends when its input ends."""
import base64
import collections
import io
import json
import sys

import cv2
import numpy as np

import paintings
from audio import SR, load_audio_model
from common import BreakTracker, load_video_model

SMOOTH_S = 2.0     # as in run.py
ARM_S = 15.0       # block nothing until the show has been on this long
LOCK_S = 15.0      # after "wrong", ignore the model this long
BACK_S = 5.0       # look back at most this far for the first frame of a break
JUMP_S = 3.0       # the time jumps ahead further than this: another place in the stream
AGAIN_S = 30.0     # back by less than this: seen before, the cuts still hold


def evidence(p):
    """Log-odds, limited so that no single score decides."""
    p = min(max(p, 1e-3), 1 - 1e-3)
    return float(np.clip(np.log(p / (1 - p)), -3, 3))


class Decider:
    """Scores with stream times in, cuts out: [(time, ad)].

    Every score is evidence for or against a commercial. For each moment of the last seconds,
    what came after it is added up; the moment with the highest sum is the turning point, and
    once the sum is high enough the change is placed there. Break timing (BreakTracker) is
    additional evidence: it moves how much is enough.

    On a real 3-hour broadcast (24 breaks, scores of the 1 Hz timeline, 4.7 s ahead):
      rules of run.py, live:   98% of ads covered, 9.5% of the show hidden, 1.8 s of ad seen
      this, picture only:      98.5% covered,      5% hidden, 33 false alarms, 0 s of ad seen
      this, with the sound:    98% covered,        2% hidden, 6-9 false alarms, 0 s of ad seen"""

    ON, OFF, TIMING = 8.0, 6.0, 1.5     # evidence needed; share of the timing in it
    SOUND = 0.6                         # weight of the sound; the picture has 1
    NEAR_S = 1.5                        # a frame is judged with the sound this close to it
    MIN_AD, MIN_SHOW = 8.0, 6.0         # seconds between two changes

    def __init__(self):
        self.reset()

    def reset(self):
        self.timing = BreakTracker(temp=0.3)
        self.past = collections.deque()      # (time, evidence of the picture, seconds, score)
        self.sound = collections.deque()     # (time, evidence, how much it says 0..1)
        self.last = self.quiet = None
        self.since, self.locked = -1e9, -1e9
        self.armed, self.ad = False, False

    def force(self, ad, now, lock=0.0):
        self.ad, self.since, self.locked = ad, now, now + lock
        self.timing.force(ad, now)
        self.past.clear()

    def arm(self, t):
        """True once the show has been on for ARM_S."""
        recent = [f[3] for f in self.past if f[0] >= t - SMOOTH_S]
        if sum(recent) / len(recent) > 0.35:
            self.quiet = None
        elif self.quiet is None:
            self.quiet = t
        elif t - self.quiet >= ARM_S:
            self.armed = True
        return self.armed

    def turn(self):
        """The turning point if there is enough evidence for one, else None. A break starts
        right after the last frame of the show, so that nothing of it is seen."""
        sign, best, total, at = -1 if self.ad else 1, 0.0, 0.0, None
        frames = [f for f in self.past if f[0] > self.since]
        heard = self.heard([f[0] for f in frames])
        for k in range(len(frames) - 1, -1, -1):
            total += sign * (frames[k][1] + heard[k]) * frames[k][2]
            if total > best:
                best, at = total, k
        q = min(max(self.timing.p_ad, 0.018), 0.982)
        timing = self.TIMING * float(np.log(q / (1 - q)))
        need = self.OFF + timing if self.ad else self.ON - timing
        if at is None or best < max(1.5, need):
            return None
        t = frames[at][0]
        if t - self.since < (self.MIN_AD if self.ad else self.MIN_SHOW):
            return None
        return t if self.ad or at == 0 else frames[at - 1][0] + 0.001

    def heard(self, times):
        """Evidence of the sound around each of these times; 0 where there is none."""
        out = np.zeros(len(times))
        if self.sound and len(times):
            u, e, w = np.array(self.sound).T
            near = (np.abs(np.asarray(times)[:, None] - u) <= self.NEAR_S) * 1.0
            out = self.SOUND * (near @ (e * w)) / np.maximum(near.sum(1), 1)
        return out

    def add_sound(self, t, p, info):
        """`p`: ad probability of the second of sound around `t`."""
        if self.sound and not 0 < t - self.sound[-1][0] < JUMP_S:
            self.sound.clear()
        self.sound.append((t, evidence(p), info))
        while self.sound[0][0] < t - 2 * BACK_S:
            self.sound.popleft()

    def add(self, t, p):
        if self.last is not None and not -AGAIN_S < t - self.last < JUMP_S:
            was = self.ad
            self.reset()
            if was:
                return [(t, False)]
        if self.last is not None and t <= self.last:
            return []
        step = 0.12 if self.last is None else min(0.3, t - self.last)
        self.last = t
        self.past.append((t, evidence(p), step, p))
        both = evidence(p) + float(self.heard([t])[0])
        self.timing.update(1 / (1 + float(np.exp(-both))), t)
        while self.past[0][0] < t - BACK_S:
            self.past.popleft()
        if t < self.locked or not (self.armed or self.arm(t)):
            return []
        at = self.turn()
        if at is None:
            return []
        self.ad, self.since = not self.ad, at
        return [(at, self.ad)]

    def wrong(self, now, shown):
        """`shown`: is the video covered at this moment?"""
        self.armed = True
        self.force(not shown, self.last if self.last is not None else now, LOCK_S)
        return [(now, self.ad)]


class Ear:
    """The audio model for one second of sound at a time (audio.py)."""

    def __init__(self):
        self.score = load_audio_model()
        self.levels = collections.deque(maxlen=60)      # what is loud here

    def hear(self, data):
        """-> (ad probability or None if silent, how much it says 0..1)"""
        x = np.frombuffer(data, np.int16).astype(np.float32) / 32768
        if self.score is None or len(x) != SR:
            return None, 0.0
        rms = float(np.sqrt(np.mean(x ** 2)))
        if rms > 1e-4:
            self.levels.append(rms)
        p, info, _, _ = self.score(x, float(np.median(self.levels)) if self.levels else 0.0)
        return p, info


def next_picture(deck):
    img, m = deck.next()
    if img is None:
        return None
    img.thumbnail((1280, 1280))
    b = io.BytesIO()
    img.save(b, "JPEG", quality=88)
    by = ", ".join(x for x in (m.get("artist"), m.get("date")) if x)
    return {"picture": base64.b64encode(b.getvalue()).decode(), "note": m.get("note") or "",
            "title": "  -  ".join(x for x in (m.get("title"), by) if x)}


def check():
    """engine.exe --check-setup: is everything there, and does it work?"""
    model, score = load_video_model(), load_audio_model()
    if model is None or score is None:
        return "A model is missing or doesn't fit this version of the code."
    if not 0 <= model.score(np.zeros((180, 320, 3), np.uint8)) <= 1:
        return "The video model is damaged."
    score(np.random.default_rng(0).normal(0, 0.05, SR).astype(np.float32), 0.05)
    print(f"OK: Python {sys.version.split()[0]}, video + audio models, {len(paintings.load())} pictures")
    return 0


def main():
    out = sys.stdout
    sys.stdout = sys.stderr                  # messages of the other modules

    def say(m):
        out.write(json.dumps(m, separators=(",", ":")) + "\n")
        out.flush()

    model = load_video_model()
    if model is None:
        sys.exit("No usable model.")
    ear, heard = Ear(), 0
    paintings.fetch_in_background()
    deck, d, stream, state, paused = paintings.Deck(), Decider(), None, None, False
    picture = next_picture(deck)
    if picture:
        say(picture)
    say({"state": "ready"})
    seen = 0
    for line in sys.stdin:
        try:
            m = json.loads(line)
            cuts = []
            if m.get("cmd") == "pause":
                paused = bool(m["on"])
                if stream is not None:
                    d.force(False, d.last or 0.0)
            elif m.get("cmd") == "wrong":
                if m["s"] == stream:
                    cuts = d.wrong(float(m["now"]), bool(m["shown"]))
            else:
                if m["s"] != stream:
                    stream, state = m["s"], None
                    d.reset()
                if "sound" in m:
                    p, info = ear.hear(base64.b64decode(m["sound"]))
                    if p is not None:
                        d.add_sound(float(m["heard"]) - 0.5, p, info)
                    heard += 1
                    if heard % 15 == 1:              # for the log
                        print(f"sound {m['heard']:.1f}: " + (f"{p:.2f}, says {info:.1f}" if p is not None else "silent"),
                              file=sys.stderr, flush=True)
                    continue
                img = cv2.imdecode(np.frombuffer(base64.b64decode(m["jpeg"]), np.uint8), cv2.IMREAD_COLOR)
                if img is None or paused:
                    cuts = []
                else:
                    cuts = d.add(float(m["at"]), model.score(img))
        except (ValueError, KeyError, TypeError) as e:
            print("odd input:", type(e).__name__, file=sys.stderr, flush=True)
            continue
        seen += 1
        if not picture and seen % 80 == 0 and (picture := next_picture(deck)):
            say(picture)                     # the first one has been downloaded
        for t, ad in cuts:
            say({"s": stream, "cut": round(t, 3), "ad": ad})
            if ad and (picture := next_picture(deck)):
                say(picture)                 # shown from the break after this one
        now = "paused" if paused else "ad" if d.ad else "watching" if d.armed else "waiting"
        if now != state:
            state = now
            say({"s": stream, "state": state})


if __name__ == "__main__":
    sys.exit(check() if sys.argv[1:] == ["--check-setup"] else main())
