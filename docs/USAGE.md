# Using focusfilter

How to install, run and retrain it. For what it is and how it works, see the
[README](../README.md).

## Start it on any Windows laptop

Download [FocusFilter.exe](https://github.com/bmagnos/focus-filter/raw/main/FocusFilter.exe),
open it and click **Install FocusFilter**. That one file is enough, and nothing needs to be
installed first, not even Python. It downloads the program with the trained models, its own
Python and the libraries (2 to 10 minutes, about 1 GB on disk), checks that everything
loads, and starts. Cloning the repo and starting `FocusFilter.exe` from there does the same.

The file is not code-signed, so Windows shows "Windows protected your PC" the first time:
choose **More info**, then **Run anyway**. If a PC refuses it completely, clone or download
the repo and double-click `start.bat`: it does the same in a terminal.

- The window shows the current state and how to use it. Closing it stops everything and
  turns the sound back on. If something fails, the full log is `%USERPROFILE%\.focusfilter\log.txt`
  (**Show technical details**).
- The first start puts a **FocusFilter** shortcut on the desktop and in the start menu; use
  that from then on. It starts the installed copy in `%USERPROFILE%\.focusfilter\app`, so the
  downloaded file can be deleted afterwards.
- Every start checks GitHub for a new version and installs it: only the files that
  changed are downloaded. Without a connection it starts the version that's there.
- Every start also checks the installed files and replaces missing or damaged ones. If
  the program can't start because Python or a library is broken, those are installed again.
- Running `FocusFilter.exe` from any other download, older or newer, updates that same
  installed copy and points the shortcut to it. Downloads from before December 25,
  2026 can't update themselves: download it again once. Other
  copies in Downloads, Desktop and Documents are moved to the Recycle Bin at the next
  start, and corrections saved in them to the installed copy. Git clones and folders
  that contain anything else are left alone.
- If you changed a file in the installed copy, the next start replaces it and keeps yours in
  `%USERPROFILE%\.focusfilter\replaced`. To work on the code, use your own clone and
  start it with `.\start.bat --here` (or `python run.py`), which never updates.
- From PowerShell, options are passed on to `run.py`, for example `.\start.bat --no-timing`.
- Starting it again, or starting a newer version, replaces the copy that's
  already running: the old one closes and the sound comes back first.
- `.\start.bat --setup-only` sets up and checks without starting.
- To remove it: Settings > Apps > FocusFilter > Uninstall. That deletes everything in
  `%USERPROFILE%\.focusfilter`, including corrections saved in `app\data`.
- A brand new PC may also need Microsoft's Visual C++ runtime; it installs that too, and
  Windows asks for permission (click Yes).
- Windows "N" editions first need the Media Feature Pack (Settings > Apps >
  Optional features). The script says so if it's missing.

Needs Windows 10 version 2004 or newer, so the overlay can be hidden from
screen capture. The trained models are in the repo, so sections 1 and 2 below
are only for retraining (the training footage isn't included). They need your own Python 3.13 with
`pip install -r requirements.txt`.

## 1. Collect training data (automatic)

```
python collect.py
```

This pulls the videos and commercials listed in `sources.txt`.
It doesn't download whole videos. It jumps to random timestamps in each
stream and grabs single frames, so a 3-hour game costs a few MB.
About 12 videos are processed in parallel.

- `python collect.py --dry-run` shows what it found without pulling anything.
- You can stop it any time. Re-running skips finished videos, so you can
  add lines to `sources.txt` later and run it again.
- If most videos fail to resolve, update yt-dlp: `pip install -U yt-dlp`.

## 2. Train

```
python train.py
```

The first run extracts features for every frame on your CPU. That's the
slow part, and the results are cached, so retraining afterwards takes a
minute or two. Use `--aug 0` for about 2x faster extraction at some cost
in robustness. It reports accuracy on held-out YouTube videos the model
never saw.

## 3. Run

Open the game in Firefox, Chrome, Edge or another browser, then start
`FocusFilter.exe` (or `python run.py` in your own environment).

It never asks you to mark anything. It waits until a browser window is on screen,
attaches to it, finds the playing video in it, and keeps following it: moving or resizing the window, fullscreen, theatre mode,
scrolling. The video has to be playing and not covered by another window to be
found. Its own window may lie over the video: it is left out of the picture that is
analysed. If it ever sticks to a wrong area, start it with `.\start.bat --forget`.

It starts by only watching. Ad breaks are blocked once the game itself has been
on steadily for 15 seconds, and it starts over like that for another page or
window. F9 skips the wait.

If the picture freezes during a break (buffering, stream down), the block and the
mute are removed. If the video goes on in the same break, it is blocked again.
After 20 seconds of standing still it looks for the video anew.

It only ever works on an open browser window. When the desktop or another app
is in front of the video, or the browser is minimized or closed, it sits idle:
nothing covered, nothing muted, nothing analysed or saved. It carries on by
itself when the video is visible again. If that happens during an ad break, the
sound comes back while you're away.

During a break the whole video is covered. The player's own buttons still work: move the
mouse to the bottom edge of the video and that strip opens up. Clicks always go through
the painting to the page.

While it's running (the window has buttons for the first two):

- **F8**: pause/resume.
- **F9**: "it's wrong right now". This flips the state immediately and saves
  the last 3 seconds as correction data. Corrections are weighted heavily
  in training, so run `train.py` again now and then.
- **F10**: "record as GAME". Keeps the video shown and saves up to 60 s of
  frames as game corrections.
- **Close the window**: quit. Sound is restored. (Ctrl+C when started from a terminal.)

How it decides:

- **Video**: frozen MobileNetV3 features + a small trained head, up to 8
  frames a second.
- **Audio**: system sound in 1 s chunks, blended in at `--audio-weight` 0.3,
  counting less when the sound is quiet or just crowd noise.
- **Break timing**: a model of how long play stretches and commercial breaks
  usually last. It is extra evidence that nudges the scores, never a veto:
  an obvious ad still blacks out within about a second. On a real broadcast
  (2008) it cut false blackouts from 105 to 50 and raised ads
  covered from 92% to 97% (`python eval_timing.py`). Turn it off with
  `--no-timing`.

Defaults (`--on 0.85 --off 0.35 --window 2 --min-ad 10 --min-game 6`) were
picked with `replay.py --sweep`. If it still blacks out during play, lengthen
`--window`. If it's slow to come back, raise `--off`.

It also labels data by itself while it runs: short ad-like blips during play
are saved as game frames, and odd frames deep inside a break as ad frames
(`data/auto_<date>/`, `data/audio_auto_<date>/`).

Each break shows a different Renaissance painting, with a short note about it.
`paintings.json` lists 612 of them, all public domain, with links to the museums
that own them (National Gallery of Art, The Met, Rijksmuseum, Art Institute of
Chicago, Cleveland Museum of Art). The images are not in the repo: they are downloaded
in the background while it runs, one every few seconds, into `paintings/` (a few
hundred MB). Until the first ones are there, the overlay is black.
`python paintings.py` fetches them all at once. To add your own, put images and a
`credits.json` in `paintings/`: a list of
`{"file": "a.jpg", "title": "...", "artist": "...", "date": "...", "note": "..."}`.

## Models

Trained models are versioned in `models/` (`video_v1.pt`, `video_v2.pt`, ...,
`audio_v1.pt`, ...). `run.py` loads the highest-numbered one of each kind, so
going back to an older model means moving the newer file out of `models/`.
Files in a subfolder such as `models/held_back/` are never loaded.

## Test settings offline

`python replay.py --game GAME.mp4 --ads AD.mp4 --sweep` splices a game and ads
into a fake stream, runs the live logic on it with a model that never saw
those files, and ranks settings by false blackouts per hour.

`python breaks.py score FILE NAME` / `propose NAME` scores a real recorded
broadcast with commercials and proposes break boundaries, with frame sheets
to check them by eye. Verified labels go in `broadcasts/NAME.json`;
`python eval_timing.py` uses them to measure the timing model.

## Optional: record your own labeled games

`python record.py` captures your actual screen while you press F8 at each
commercial break. Even one recorded game gives `train.py` a real-world
accuracy test, and those recordings are weighted 3x in training.

## Notes

Pulling video from YouTube with yt-dlp is against YouTube's terms of
service. Keep the data for personal use.
