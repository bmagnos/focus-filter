"""
The live blocker.

    python run.py
    python run.py --on 0.8 --off 0.3      (tune how eager it is)
    python run.py --forget                (forget last time's video area)

It waits for a browser window (Firefox, Chrome, Edge...) to be on screen, attaches
to it, finds the playing video in it by itself and follows it when the window moves or resizes, or the page
changes (theatre mode, scrolling). It only ever works on an open browser:
with the desktop or another app over the video, or the browser minimized or
closed, it sits idle (nothing covered, nothing muted, nothing analysed or
saved) and carries on by itself when the video is back.

Starting it while another copy runs (any version) replaces that copy.

Hotkeys (work while the browser has focus):
    F8  pause / resume blocking
    F9  "it's wrong right now": flips the state immediately AND saves the
        last few seconds as correction training data (data/fix_*).
        Re-run train.py later and the model learns from its mistakes.
    Automatic: an ad-like stretch shorter than 20 s in the middle of play is
        a mistake (breaks are longer), so its frames are saved as GAME
        (data/auto_*, weighted 4x). Reverse: frames below 0.9 deep inside a
        break (ad mode and median >= 0.9 for 20 s either side, no game-like
        stretch over 8 s) are saved as AD.
    F10 toggle "this is GAME, record it": keeps the video shown and saves
        2 frames/s as GAME training data until F10 again (max 60 s).
        Use it on tricky stretches (interviews, crowd/sideline shots).
    Audio: scored once a second over the last 4 s; counts less when quiet or
        just crowd noise. 1 s audio chunks that disagree with confident video
        (short runs only) are saved to data/audio_auto_* for audio.py.
    Ctrl+C in this terminal to quit (sound is restored).
"""
import argparse
import collections
import csv
import os
import re
import signal
import sys
import time
import tkinter as tk

import cv2
import numpy as np
import torch

from common import (DATA_DIR, MODEL_PATH, PREP_VERSION, PREV_MODEL_PATH, AdGate, AppWindow, TimedGate, BlackOverlay,
                    latest_version,
                    Capturer, Embedder, FreezeCheck, Hotkeys, Muter, find_video_rect, load_target,
                    make_head, minimize_own_console, overlap, touches, window_at)
import paintings
from replace_old import stop_others

POLL_MS = 125          # aim for 8 checks per second (as fast as the CPU allows)
SMOOTH_SECONDS = 2.0   # seconds of predictions to average (time-based; tuned by replay sweep with audio)
FIX_SECONDS = 3.0      # how much recent footage F9 saves as corrections
LOCK_SECONDS = 15.0    # after F9, ignore the model this long
PROBE_SETTLE_S = 0.5   # after a move/resize, wait this long before locating the video
RECHECK_S = 4.0        # while watching, check this often that the video is still where we think
PROBE_FRAMES = 8       # captures (~1 s) used to locate the video
FS_CONTROLS_PX = 90    # fullscreen: bottom strip that opens up for the mouse (player controls)
CONTROLS_FRAC = 0.12   # windowed: the same, as a share of the video's height
SPIKE_HI = 0.1         # spike checker: during play, anything above this is "ad-like"
DIP_LO = 0.9           # dip checker: inside a break, anything below this is "game-like"
REC_EVERY_S = 0.5      # F10 recording: save a GAME frame this often
REC_MAX_S = 60.0       # F10 recording auto-stops after this long
AUDIO_EVERY_S = 1.0    # re-score the last 4 s of audio (1 s chunks) this often
AUDIO_SR = 16000       # audio sample rate used by audio.py
IDLE_AFTER_S = 1.0     # video hidden this long (other app, desktop, minimized) -> idle
IDLE_POLL_MS = 500     # while idle, only look for the browser this often
AWAY_RESET_S = 60.0    # idle longer than this: forget the old state, start from game
ARM_S = 15.0           # block nothing until the game has been seen steadily for this long
GONE_S = 20.0          # nothing has moved for this long: look for the video again
SILENT_RMS = 1e-3      # quieter than this = no sound at all
UNSETTLED_S = 5.0      # after a window move/resize or re-found video area, no auto-labels for this long
ACTX_S = 15.0          # audio auto-labels: confident VIDEO context needed on each side
ARUN_MAX = 4           # ...and the disagreeing audio must be at most this many 1 s chunks
SPIKE_MAX_S = 20.0     # ad breaks last longer than this; shorter ad-like stretches
                       # in the middle of play are mistakes -> auto-labeled GAME
SPIKE_END_S = 8.0      # a stretch ends after this long below 0.5
SPIKE_EVERY_S = 0.5    # keep a spike frame this often
DIP_MAX_S = 8.0        # reverse case: no game-like (<0.5) stretch longer than this...
DIP_CTX_S = 20.0       # ...within this many seconds either side, all in ad mode, median >= DIP_LO


def save_corrections(frames, label, prefix="fix_"):
    d = os.path.join(DATA_DIR, prefix + time.strftime("%Y%m%d"))
    os.makedirs(d, exist_ok=True)
    path = os.path.join(d, "labels.csv")
    new = not os.path.exists(path)
    with open(path, "a", newline="") as f:
        w = csv.writer(f)
        if new:
            w.writerow(["file", "t", "label"])
        for t, fr in frames:
            name = f"{int(t * 1000)}.jpg"
            cv2.imwrite(os.path.join(d, name), fr, [cv2.IMWRITE_JPEG_QUALITY, 85])
            w.writerow([name, f"{t:.3f}", label])
    return len(frames)


def save_audio_chunks(chunks, label):
    """Auto-labeled 1 s audio chunks -> data/audio_auto_<date>/ as 16 kHz wav."""
    import wave as wv
    import numpy as np
    d = os.path.join(DATA_DIR, "audio_auto_" + time.strftime("%Y%m%d"))
    os.makedirs(d, exist_ok=True)
    path = os.path.join(d, "labels.csv")
    new = not os.path.exists(path)
    with open(path, "a", newline="") as f:
        w = csv.writer(f)
        if new:
            w.writerow(["file", "t", "label", "info"])
        for t, a, info in chunks:
            name = f"{int(t * 1000)}.wav"
            with wv.open(os.path.join(d, name), "wb") as o:
                o.setnchannels(1)
                o.setsampwidth(2)
                o.setframerate(AUDIO_SR)
                o.writeframes((np.clip(a, -1, 1) * 32767).astype(np.int16).tobytes())
            w.writerow([name, f"{t:.3f}", label, f"{info:.3f}"])
    return len(chunks)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--on", type=float, default=0.85, help="avg ad prob to black out")
    ap.add_argument("--off", type=float, default=0.35, help="avg ad prob to restore")
    ap.add_argument("--min-ad", type=float, default=10.0,
                    help="seconds to stay blacked out before it may restore")
    ap.add_argument("--min-game", type=float, default=6.0,
                    help="seconds to stay restored before it may black out again")
    ap.add_argument("--window", type=float, default=SMOOTH_SECONDS,
                    help="seconds of predictions to average")
    ap.add_argument("--no-timing", action="store_true",
                    help="turn off the break-timing check (BreakTracker veto)")
    ap.add_argument("--model", help="try this video model (e.g. mega/runs/run1/candidate.pt) "
                                    "instead of the newest one")
    ap.add_argument("--forget", action="store_true", help="forget where the video was last time and find it again")
    ap.add_argument("--audio-weight", type=float, default=0.3,
                    help="share of the decision from audio (0 = video only)")
    args = ap.parse_args()

    ui = AppWindow()
    ui.say("loading")
    ck = None
    # newest versioned model first, then model.pt, then the previous one
    for path in [args.model] if args.model else [
            x for x in (latest_version("video"), MODEL_PATH, PREV_MODEL_PATH) if x]:
        try:
            c = torch.load(path, map_location="cpu")
        except Exception:
            continue
        if c.get("prep") == PREP_VERSION:
            ck = c
            print(f"Video model: {os.path.basename(path)}")
            break
    if ck is None:
        sys.exit("No usable model for this code version. Run train.py.")
    head = make_head(ck["dim"])
    head.load_state_dict(ck["head"])
    head.eval()
    print("Loading image model...")
    embedder = Embedder(ck)
    listener, audio_predict = None, None
    if args.audio_weight > 0:
        from audio import AudioListener, load_audio_model
        audio_predict = load_audio_model()
        if audio_predict is None:
            print("No usable audio model yet (run audio.py): using video only.")
        else:
            listener = AudioListener()
            print(f"Audio on: {args.audio_weight:.0%} of the decision "
                  "(listens to the PC's output, even while muted)")

    stop_others()  # ready to take over: replace a copy that's already running

    target = load_target(args.forget)
    region = target.region() or target.info.get("abs") or {"left": 0, "top": 0, "width": 640, "height": 360}
    if target.hwnd and target.located:
        print(f"Watching: {target.name}  (follows the window)")
    cap = Capturer(region)
    root = tk.Tk()
    root.withdraw()
    overlay = BlackOverlay(root, region)
    muter = Muter()
    hk = Hotkeys(["f8", "f9", "f10"])

    gate = AdGate(args.on, args.off, args.window,
                  args.min_ad, args.min_game)
    if not args.no_timing:
        gate = TimedGate(gate)
        print("Break-timing check: on (--no-timing to turn off)")
    freeze = FreezeCheck()
    recent = collections.deque(maxlen=int(FIX_SECONDS * 1000 / POLL_MS))
    st = {"shown": False, "paused": False, "last_print": 0.0, "region": region, "checks": 0,
          "client": None, "probe": None, "probe_at": 0.0,
          "rec_until": 0.0, "rec_n": 0, "rec_last": 0.0, "pa": None, "audio_at": 0.0,
          "info": 0.0, "vhist": collections.deque(), "achunks": collections.deque(maxlen=90),
          "arun": [],
          "spike": None, "spike_pending": None, "spike_last_end": -1e9,
          "fhist": collections.deque(), "fh_last": 0.0, "fh_done": 0.0, "dip_buf": [],
          "bg": [], "bg_at": 0.0, "moved": [], "hunt_since": None, "hunt_hint": False, "hunt_said": 0.0, "misses": 0,
          "armed": None, "page": None, "game_since": None,  # see check_armed
          "frozen": False, "hidden": None, "was_at": None, "covered_said": False,
          "idle": True, "idle_since": time.time(), "hidden_since": None, "tested": False,
          "unsettled_until": 0.0, "resize_until": 0.0}  # window moved/resized: no auto-labels until then

    def track_spike(p, frame, now):
        """Short, ISOLATED ad-like stretches during play are model mistakes: save
        them as GAME. Isolated = >= SPIKE_MAX_S of normal play before and after,
        so a real break the model scores patchily (several short stretches
        close together) is never mislabeled."""
        if now < st["unsettled_until"]:  # window being moved/resized: frames are junk
            st["spike"] = st["spike_pending"] = None
            return
        sp, pend = st["spike"], st["spike_pending"]
        if p > SPIKE_HI:
            if sp is None:
                if pend is not None:  # another stretch soon after: probably a break
                    st["spike_pending"] = pend = None
                isolated = now - st["spike_last_end"] >= SPIKE_MAX_S
                sp = st["spike"] = {"start": now, "frames": [], "kept_at": 0.0,
                                    "isolated": isolated}
            sp["last_hi"] = now
            if now - sp["kept_at"] >= SPIKE_EVERY_S and len(sp["frames"]) < 60:
                sp["frames"].append((now, frame))
                sp["kept_at"] = now
        elif sp is not None and now - sp["last_hi"] >= SPIKE_END_S:
            dur = sp["last_hi"] - sp["start"]
            if dur < SPIKE_MAX_S and sp["isolated"] and sp["frames"]:
                st["spike_pending"] = (sp["frames"], dur, sp["last_hi"])
            st["spike_last_end"], st["spike"] = sp["last_hi"], None
        if pend is not None and st["spike"] is None and now - pend[2] >= SPIKE_MAX_S:
            n = save_corrections(pend[0], "game", prefix="auto_")
            print(f"[{time.strftime('%H:%M:%S')}] auto-labeled {n} frames as GAME "
                  f"({pend[1]:.1f}s ad-like spike in the middle of play)")
            st["spike_pending"] = None

    def track_audio(now):
        """Audio auto-labels: a short run (<= ARUN_MAX s) of 1 s audio chunks whose
        audio score disagrees with CONFIDENT video on both sides (video <= 0.1
        for +-ACTX_S = game, >= 0.9 = ad) is saved with the video's label."""
        vh = st["vhist"]
        while vh and vh[0][0] < now - 4 * ACTX_S:
            vh.popleft()
        ac = st["achunks"]
        while ac and ac[0][0] <= now - ACTX_S - 1:
            t, a, pl, il = ac.popleft()
            vs = [q for tv, q in vh if t - ACTX_S <= tv <= t + ACTX_S]
            ctx = None
            if len(vs) >= ACTX_S * 2:  # enough video evidence around it
                ctx = "game" if max(vs) <= SPIKE_HI else "ad" if min(vs) >= DIP_LO else None
            wrong = (ctx is not None and pl is not None and il >= 0.2
                     and ((ctx == "game" and pl > 0.5) or (ctx == "ad" and pl < 0.5)))
            run = st["arun"]
            if wrong and (not run or run[0][3] == ctx):
                run.append((t, a, il, ctx))
                continue
            if run and len(run) <= ARUN_MAX:
                n = save_audio_chunks([(rt, ra, ri) for rt, ra, ri, _ in run], run[0][3])
                print(f"[{time.strftime('%H:%M:%S')}] auto-labeled {n}s of audio as "
                      f"{run[0][3].upper()} (audio disagreed with confident video)")
            st["arun"] = [(t, a, il, ctx)] if wrong else []

    def track_dip(p, frame, now):
        """Reverse: frames scored below DIP_LO deep inside an ad break are model
        mistakes -> save as AD. Judged 20 s later on the whole surroundings (not on
        continuity, so normal in-break wobbles don't reset it): within +-DIP_CTX_S
        the blocker stayed in ad mode, the median score is >= DIP_LO, and no
        game-like (< 0.5) stretch lasts longer than DIP_MAX_S."""
        fh = st["fhist"]
        if now - st["fh_last"] >= SPIKE_EVERY_S:
            settled = now >= st["unsettled_until"]  # no labels from resize junk
            fh.append((now, p, frame if (p < DIP_LO and settled) else None, gate.ad))
            st["fh_last"] = now
        while fh and fh[0][0] < now - 3 * DIP_CTX_S:
            fh.popleft()
        if not fh or fh[0][0] > now - 2 * DIP_CTX_S:
            return  # not enough history yet
        for t, q, fr, _ in list(fh):
            if t <= st["fh_done"] or t > now - DIP_CTX_S:
                continue
            st["fh_done"] = t
            if fr is None:
                continue
            ctx = [(tt, qq, aa) for tt, qq, _, aa in fh if t - DIP_CTX_S <= tt <= t + DIP_CTX_S]
            if not ctx or not all(aa for _, _, aa in ctx):
                continue
            if float(np.median([qq for _, qq, _ in ctx])) < DIP_LO:
                continue
            run, longest, prev = 0.0, 0.0, None
            for tt, qq, _ in ctx:
                run = run + (tt - prev) if (qq < 0.5 and prev is not None) else 0.0
                longest, prev = max(longest, run), tt
            if longest > DIP_MAX_S:
                continue
            st["dip_buf"].append((t, fr))
        if st["dip_buf"] and now - st["dip_buf"][-1][0] > DIP_CTX_S + 5:
            n = save_corrections(st["dip_buf"], "ad", prefix="auto_")
            print(f"[{time.strftime('%H:%M:%S')}] auto-labeled {n} frames as AD "
                  "(game-like dips deep inside an ad break)")
            st["dip_buf"] = []

    def apply(why):
        """Make overlay + mute match the gate's decision."""
        want = gate.ad and not st["paused"] and not st["idle"] and not st["frozen"] and st["armed"]
        if want == st["shown"]:
            return
        st["shown"] = want
        if want:
            overlay.show()
            muter.mute()
        else:
            overlay.hide()
            muter.unmute()
        print(f"[{time.strftime('%H:%M:%S')}] "
              f"{'AD   -> blacked out' if want else 'GAME -> restored'}  ({why})")

    def snapshot(cl):
        """Small grayscale capture of the whole browser page."""
        img = np.array(cap.sct.grab(cl))[:, :, :3]
        return cv2.cvtColor(cv2.resize(img, (320, max(1, round(cl["height"] * 320 / cl["width"]))),
                                       interpolation=cv2.INTER_AREA), cv2.COLOR_BGR2GRAY)

    def video_in(frames, cl):
        """Screen box of the playing video seen in the snapshots, or None."""
        found = find_video_rect(frames)
        if not found:
            return None
        x, y, w, h = (round(v * cl["width"] / 320) for v in found)
        return {"left": cl["left"] + x, "top": cl["top"] + y, "width": w, "height": h}

    def adopt(video, cl, now):
        target.adopt(video, cl)
        st["unsettled_until"] = now + UNSETTLED_S
        st["bg"], st["moved"], st["bg_at"] = [], [], now + RECHECK_S
        print(f"[{time.strftime('%H:%M:%S')}] video area found: {video['width']}x"
              f"{video['height']} at ({video['left']},{video['top']})", flush=True)

    def hunt(now):
        """Video not located: look for a playing video in each visible browser
        window in turn. Nothing is judged, covered or muted meanwhile."""
        if st["hunt_since"] is None:
            st["hunt_since"] = now
            go_idle("looking for the video", now)
            if now - st["hunt_said"] > 60:
                st["hunt_said"] = now
                print(f"[{time.strftime('%H:%M:%S')}] Browser on screen: {target.name}. "
                      "Looking for the playing video in it...", flush=True)
        elif not st["hunt_hint"] and now - st["hunt_since"] > 30:
            st["hunt_hint"] = True
            print("  Still looking: make sure the video is playing and not covered.", flush=True)
        cl = target.client()
        if cl is None:
            st["probe"] = None
            target.try_next()
        elif cl != st["client"] or st["probe"] is None:
            # other windows may cover part of the page: ignore what moves there
            st["hidden"] = target.hidden_cells(cl, overlay.hwnd())
            if st["hidden"].mean() > 0.9:
                st["probe"] = None
                target.try_next()
            else:
                st["client"], st["probe"] = cl, []
        else:
            st["probe"].append(snapshot(cl))
            if len(st["probe"]) >= PROBE_FRAMES:
                hidden = st["hidden"] | target.hidden_cells(cl, overlay.hwnd())
                h, w = st["probe"][0].shape
                gone = cv2.resize(hidden.astype(np.uint8), (w, h), interpolation=cv2.INTER_NEAREST) > 0
                for f in st["probe"]:
                    f[gone] = 0
                video = video_in(st["probe"], cl)
                st["probe"] = None
                if video and touches(hidden, video, cl):
                    if not st["covered_said"]:
                        st["covered_said"] = True
                        ny, nx = hidden.shape
                        jj, ii = np.nonzero(hidden)
                        k = np.argmin(np.hypot((ii + 0.5) / nx * cl["width"] + cl["left"]
                                               - video["left"] - video["width"] / 2,
                                               (jj + 0.5) / ny * cl["height"] + cl["top"]
                                               - video["top"] - video["height"] / 2))
                        who = window_at(cl["left"] + int((ii[k] + 0.5) * cl["width"] / nx),
                                        cl["top"] + int((jj[k] + 0.5) * cl["height"] / ny))
                        print(f'  The video is partly covered by "{who}": move that window away.',
                              flush=True)
                    video = None
                last = st["moved"]
                back = video and st["was_at"] and st["was_at"][0] == target.hwnd \
                    and overlap(st["was_at"][1], video)[0] >= 0.8
                if back or video and last and overlap(last[-1], video)[0] >= 0.8:
                    adopt(video, cl, now)  # two checks agree
                elif video:
                    st["moved"], st["misses"] = [video], 0
                elif last and st["misses"] < 2:
                    st["misses"] += 1  # a calm moment: keep the candidate a little longer
                else:
                    st["moved"] = []
                    target.try_next()

    def elsewhere(now):
        """Our window has been out of sight for 3 s: attach to another browser window
        if one is on screen."""
        if now - st["idle_since"] > 3 and target.switch_to_visible(overlay.hwnd()):
            st["client"] = st["probe"] = None
            st["moved"] = []

    def recheck(cl, now):
        """Every RECHECK_S, alongside normal watching: has the video moved inside the
        page (theatre mode, scrolling)? Acts only when consecutive checks agree on
        the new place; a smaller box inside the current one needs three, since a
        calm picture also makes the moving area look smaller."""
        if now < st["bg_at"]:
            return
        st["bg"].append(snapshot(cl))
        if len(st["bg"]) < PROBE_FRAMES:
            return
        video, st["bg"], st["bg_at"] = video_in(st["bg"], cl), [], now + RECHECK_S
        if video is None:
            return  # nothing clearly moves (paused, static shot): no evidence either way
        same, inside = overlap(st["region"], video)
        if same >= 0.75:
            st["moved"] = []
            return
        if st["moved"] and overlap(st["moved"][-1], video)[0] < 0.8:
            st["moved"] = []
        st["moved"].append(video)
        st["bg_at"] = now + 0.5  # confirm quickly
        if len(st["moved"]) >= (3 if inside > 0.9 else 2):
            adopt(video, cl, now)

    def check_armed(now):
        """Start by only watching: blocking begins once the game itself has been on for
        ARM_S without a doubt. Starts over for another window or page (its title without
        a "(3)" for new messages), but never in the middle of a block."""
        if not st["shown"]:
            page = (target.hwnd, re.sub(r"^\(\d+\)\s*", "", target.name))
            if page != st["page"]:
                if st["armed"] is not False:
                    print(f"[{time.strftime('%H:%M:%S')}] waiting to see the game before "
                          "blocking anything", flush=True)
                st["page"], st["armed"], st["game_since"] = page, False, None
        if st["armed"]:
            return
        if gate.ad or gate.avg > args.off or freeze.still_for(now) >= 1:
            st["game_since"] = None
        elif st["game_since"] is None:
            st["game_since"] = now
        elif now - st["game_since"] >= ARM_S:
            st["armed"] = True
            print(f"[{time.strftime('%H:%M:%S')}] game seen: ad breaks are blocked from now on",
                  flush=True)

    def check_frozen(frame, now):
        """The picture stands still: uncover and unmute, so it's clear that the stream
        stopped. If it goes on in the same break, it is covered again."""
        silent = None  # not known
        if listener is not None and listener.ok:
            wave, _ = listener.latest()
            if wave is not None:
                silent = float(np.sqrt(np.mean(wave[-AUDIO_SR:] ** 2))) < SILENT_RMS
        frozen = freeze.update(frame, now, silent)
        if freeze.still_for(now) >= 1:  # no auto-labels from a still picture
            st["unsettled_until"] = max(st["unsettled_until"], now + 1)
        if frozen != st["frozen"]:
            st["frozen"] = frozen
            if frozen and not st["shown"]:
                print(f"[{time.strftime('%H:%M:%S')}] video stands still", flush=True)
            apply("video frozen" if frozen else "video moving again")
        if frozen and freeze.still_for(now) >= GONE_S and not target.is_fullscreen():
            # paused, ended, or another page in the same window: look again. If it plays
            # on in the same place, one look is enough.
            st["was_at"], st["moved"] = (target.hwnd, dict(st["region"])), []
            st["client"] = st["probe"] = None
            target.forget_video()

    def go_idle(why, now):
        """Video not visible: uncover, unmute and stop analysing until it is."""
        if st["idle"]:
            return
        st["idle"], st["idle_since"] = True, now
        st["frozen"] = False
        apply("idle")
        if st["rec_until"]:
            st["rec_until"] = 0.0
            print(f"[{time.strftime('%H:%M:%S')}] F10 recording stopped "
                  f"({st['rec_n']} frames saved as GAME)")
        print(f"[{time.strftime('%H:%M:%S')}] IDLE ({why}); carries on when the video is visible",
              flush=True)

    def wake(now):
        """Video visible (again). Histories are dropped so nothing from before the
        gap is auto-labeled or saved by F9."""
        if not st["tested"]:  # first time the video is on screen
            if not overlay.self_test(cap):
                sys.exit("The overlay blocks the screen capture on this PC (needs Windows 10 "
                         "version 2004 or newer). The model would only see black.")
            st["tested"] = True
        st["idle"], st["hidden_since"] = False, None
        freeze.reset(now)
        st["game_since"] = None
        st["bg"], st["moved"], st["bg_at"] = [], [], now + RECHECK_S
        if st["probe"] is not None:
            st["client"] = st["probe"] = None  # interrupted while locating the video: redo
        recent.clear()
        for k in ("fhist", "vhist", "achunks"):
            st[k].clear()
        st["spike"] = st["spike_pending"] = st["pa"] = None
        st["arun"], st["dip_buf"] = [], []
        st["unsettled_until"] = now + UNSETTLED_S
        if gate.ad and now - st["idle_since"] > AWAY_RESET_S:
            gate.force(False, now)  # away too long to assume it's the same break
        print(f"[{time.strftime('%H:%M:%S')}] Watching: {target.name}", flush=True)
        apply("back, same ad break")

    def state():
        """For the app window."""
        return ("paused" if st["paused"] else "browser" if not target.hwnd else
                "looking" if not target.located else "hidden" if st["idle"] else
                "frozen" if st["frozen"] else "ad" if st["shown"] else
                "watching" if st["armed"] else "waiting")

    def tick():
        now = time.time()
        try:
            tick_body(now)
        except Exception as e:  # never let one bad check stop the blocker
            msg = f"{type(e).__name__}: {e}"
            if msg != st.get("last_err"):
                print(f"[{time.strftime('%H:%M:%S')}] error (continuing): {msg[:200]}")
                st["last_err"] = msg
        ui.say(state())
        # schedule from when this check STARTED, so slow checks don't add up
        poll = IDLE_POLL_MS if st["idle"] and st["probe"] is None else POLL_MS
        root.after(max(1, poll - int((time.time() - now) * 1000)), tick)

    def tick_body(now):
        st["checks"] += 1
        if st["shown"] and now - st.get("mute_at", 0) >= 1:
            st["mute_at"] = now
            if muter.keep():
                print(f"[{time.strftime('%H:%M:%S')}] sound was back on during the break: muted again")
        for k in hk.poll() + ui.poll():
            if k == "quit":
                root.quit()
            elif k == "f8":
                st["paused"] = not st["paused"]
                print(f"[{time.strftime('%H:%M:%S')}] {'PAUSED' if st['paused'] else 'RESUMED'}")
                if st["paused"]:
                    gate.force(False, now)
                apply("paused" if st["paused"] else "resumed")
            elif st["idle"]:
                print(f"[{time.strftime('%H:%M:%S')}] {k.upper()} ignored: idle, video not visible")
            elif k == "f9":
                blocked = gate.ad and bool(st["armed"])  # while waiting, nothing is
                correct = "game" if blocked else "ad"
                n = save_corrections(list(recent), correct)
                gate.force(not blocked, now, LOCK_SECONDS)
                st["armed"] = True  # you decide
                apply(f"manual fix, saved {n} frames as {correct.upper()}")
            elif k == "f10":  # toggle "record this as GAME"
                if st["rec_until"]:
                    print(f"[{time.strftime('%H:%M:%S')}] F10 recording stopped "
                          f"({st['rec_n']} frames saved as GAME)")
                    st["rec_until"] = 0.0
                else:
                    st["rec_until"], st["rec_n"], st["rec_last"] = now + REC_MAX_S, 0, 0.0
                    gate.force(False, now)
                    apply("F10: recording as GAME")
                    print(f"[{time.strftime('%H:%M:%S')}] F10 recording as GAME "
                          f"(F10 again to stop, auto-stops after {REC_MAX_S:.0f}s)")
        if st["rec_until"] and now >= st["rec_until"]:
            print(f"[{time.strftime('%H:%M:%S')}] F10 recording auto-stopped "
                  f"({st['rec_n']} frames saved as GAME)")
            st["rec_until"] = 0.0

        # follow the browser window; idle while the video isn't visible (browser
        # closed or minimized, the desktop, or another app in front of it)
        if target.refresh():
            st["client"] = None
        if target.hwnd and not target.located:
            hunt(now)
            return
        if st["hunt_since"] is not None:  # found it
            st["hunt_since"], st["hunt_hint"], st["probe"] = None, False, None
            st["covered_said"] = False
        reg = target.region()
        if reg is None:
            go_idle("no browser open" if not target.hwnd else "browser minimized", now)
            elsewhere(now)
            return
        if reg != st["region"]:
            st["region"] = reg
            cap.set_region(reg)
            # keep the player's control bar reachable (fullscreen toggle etc.)
            overlay.strip = FS_CONTROLS_PX if target.is_fullscreen() else \
                max(40, int(reg["height"] * CONTROLS_FRAC))
            overlay.move(dict(reg))

        if not target.on_screen(reg, overlay.hwnd()):
            if st["idle"]:
                elsewhere(now)
                return
            # brief cover-ups (alt-tab, a notification) just hold the state
            st["hidden_since"] = st["hidden_since"] or now
            if now - st["hidden_since"] >= IDLE_AFTER_S:
                go_idle("video not visible", now)
            return
        st["hidden_since"] = None
        if st["idle"]:
            wake(now)

        # after the window moves/resizes (and at startup), find where the video
        # now sits inside it: watch the whole browser area for ~1 s and snap to
        # the biggest moving rectangle. Waits until resizing has stopped.
        cl = target.client()
        if cl and cl != st["client"]:
            st["unsettled_until"] = now + UNSETTLED_S
            st["resize_until"] = now + PROBE_SETTLE_S
            st["client"], st["probe"], st["probe_at"] = cl, [], now + PROBE_SETTLE_S
            st["bg"], st["moved"] = [], []
        elif cl and st["probe"] is not None and now >= st["probe_at"]:
            if target.is_fullscreen():
                st["probe"] = None  # fullscreen: whole screen is already the video
            else:
                st["probe"].append(snapshot(cl))
                if len(st["probe"]) >= PROBE_FRAMES:
                    video = video_in(st["probe"], cl)
                    st["probe"] = None
                    if video and overlap(st["region"], video)[0] >= 0.5:
                        if video != st["region"]:
                            adopt(video, cl, now)
                    elif video:  # somewhere else altogether: a second look must agree
                        st["moved"], st["bg"], st["bg_at"] = [video], [], now
        elif cl and not target.is_fullscreen():
            recheck(cl, now)

        # while the window is being moved/resized (and until the video area is
        # re-found), don't analyse at all: hold the current state and wait
        resizing = now < st["resize_until"] or st["probe"] is not None
        if not resizing:
            frame = cap.grab()
            recent.append((now, frame))
            check_frozen(frame, now)
            with torch.inference_mode():
                p = torch.sigmoid(head(torch.from_numpy(embedder.embed([frame])))).item()
            if listener is not None and now - st["audio_at"] >= AUDIO_EVERY_S:
                wave, typical = listener.latest()
                st["pa"] = None
                if wave is not None:
                    st["pa"], st["info"], p_last, i_last = audio_predict(wave, typical)
                    st["achunks"].append((now, wave[-AUDIO_SR:].copy(), p_last, i_last))
                st["audio_at"] = now
            pa = st["pa"] if listener is not None else None
            st["vhist"].append((now, p))
            # decision = current video score blended with the latest audio score;
            # audio counts less when it's quiet or just crowd noise (low info).
            # Spike/dip auto-labels still follow the VIDEO score.
            w_eff = args.audio_weight * (0.25 + 0.75 * st["info"])
            pf = p if pa is None else (1 - w_eff) * p + w_eff * pa
            if not st["paused"] and not st["rec_until"] and st["armed"]:
                track_spike(p, frame, now)
                track_dip(p, frame, now)
                if listener is not None:
                    track_audio(now)
            # fast path looks at video; audio can veto it only when it's informative
            # and confident it's game (e.g. a clearly audible commentator)
            veto = pa is not None and pa < 0.2 and st["info"] >= 0.5
            fast_p = min(p, pf) if veto else p
            if st["rec_until"]:  # F10: you said it's game; save it, don't black out
                gate.force(False, now)
                if now - st["rec_last"] >= REC_EVERY_S:
                    st["rec_n"] += save_corrections([(now, frame)], "game")
                    st["rec_last"] = now
            elif not st["paused"] and gate.update(pf, now, fast_p=fast_p):
                apply(f"p={gate.avg:.2f}")
            check_armed(now)
        else:
            p = pa = float("nan")

        if now - st["last_print"] >= 1.0:
            mode = "PAUSED" if st["paused"] else (
                "WAIT" if not st["armed"] else "STILL" if st["frozen"] else "AD  " if gate.ad else "GAME")
            rate = st["checks"] / max(1e-6, now - st["last_print"]) if st["last_print"] else 0
            aud = "" if listener is None else (
                f"  audio {pa:.2f} (info {st['info']:.1f})" if pa is not None else
                f"  audio {'(silent)' if listener.ok else '(off: ' + str(listener.err) + ')'}")
            if resizing:
                mode, aud = mode + " (resizing)", ""
            print(f"  {mode}  video {p:.2f}{aud}  avg {gate.avg:.2f}  "
                  f"({rate:.0f} checks/s)", flush=True)
            st["last_print"], st["checks"] = now, 0

    signal.signal(signal.SIGINT, lambda *_: root.quit())
    if not target.hwnd:
        print("IDLE: waiting for a browser window. Open the game in Firefox, Chrome, Edge...")
    print("Running. F8 pause, F9 'it's wrong', F10 record as GAME, Ctrl+C quit.")
    coming = paintings.fetch_in_background()
    if coming:
        print(f"Fetching {coming} paintings for the ad breaks in the background.")
    restore_console = minimize_own_console() if not ui.on else lambda: None
    root.after(POLL_MS, tick)
    try:
        root.mainloop()
    finally:
        if st["shown"]:
            muter.unmute()
        restore_console()
        if listener is not None:
            listener.close()
        try:
            root.destroy()
        except tk.TclError:
            pass
        print("Stopped; sound restored.")


if __name__ == "__main__":
    main()
