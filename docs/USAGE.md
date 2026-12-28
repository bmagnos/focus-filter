# Using FocusFilter

How to install, use and retrain it. For what it is and how it works, see the
[README](../README.md).

## Install

Download [FocusFilter-Setup.exe](https://github.com/bmagnos/focus-filter/releases/latest/download/FocusFilter-Setup.exe),
open it and click **Install**. The download is about 55 MB, and it takes about 200 MB once
installed. It needs no administrator rights and nothing else has to be installed first.

- The file is not code-signed, so Windows shows "Windows protected your PC" the first time:
  choose **More info**, then **Run anyway**.
- Windows 10 on some PCs lacks WebView2, the browser engine from Microsoft. The setup then
  gets it from Microsoft.
- Windows "N" editions first need the Media Feature Pack (Settings > Apps > Optional
  features). The setup says so if it's missing.
- **Updates**: a blue bar at the top says when there is a new version. **Update** installs it and
  opens FocusFilter again. Nothing is installed without that click.
- **Older versions**, from before there was a setup, move to this one by themselves the next time
  they are started. Corrections and paintings are kept.
- **Remove it** under Settings > Apps > FocusFilter. It asks whether to keep your saved sites,
  sign-ins and paintings.

## Watch something

Type an address on the start page and press play. The dot next to the address says what is
going on:

| | |
|---|---|
| Getting ready | the video was found. It only watches until the show has been on for 15 seconds |
| On | commercials will be blocked |
| Ad blocked | a break is covered and muted |
| Can't block here | this player gives no early look at the stream |
| Protected video | copy-protected, so it is left alone |

| Button | Key | |
|---|---|---|
| Wrong | F9 | it's wrong right now: covers or uncovers at once, and trusts you for 15 seconds |
| Pause | F8 | stop blocking, and go on |
| Clean view | F10 | only the video. Move the mouse to the top for the toolbar |
| Full screen | F11 | the player's own button works too |
| Eraser | | click things on the page to remove them. They stay away on that site |
| Star | | keep this site on the start page |

- The sound is used from your first click on the page. Before that, only the picture is.
- A live stream may be moved back a few seconds, or run slightly slower for a while, to get
  enough of it in store.
- Pop-ups, jumps to other sites and downloads are blocked. A bar says so, and has a button to
  open the page anyway.
- During a break, the player's own buttons at the bottom of the video still work.

Each break shows a different Renaissance painting with a short note about it. `paintings.json`
lists 612 of them, all public domain, with links to the museums that own them (National
Gallery of Art, The Met, Rijksmuseum, Art Institute of Chicago, Cleveland Museum of Art). They are
downloaded in the background, one every few seconds, a few hundred MB in all.

Your files are in `%USERPROFILE%\.focusfilter\user`: saved sites, sign-ins, paintings, and
`browser-log.txt` with what happened since the last start. None of it is uploaded.

## Build it

See [packaging/README.md](../packaging/README.md) for the setup and [RELEASING.md](RELEASING.md)
for a release. Sections 1 and 2 are only for retraining. They need Python 3.13 with
`pip install -r requirements.txt`. The trained models are in the repo, the training footage isn't.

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

Then run `python tools/export_onnx.py`: the app uses the `.onnx` files.

## The first version: `run.py`

It watches the screen instead of the stream, and covers the video in Firefox, Chrome, Edge or
another browser. It reacts 1 to 2 seconds after a break starts. It runs from a clone, after
`pip install -r requirements-run.txt`.

Open the stream in a browser, then start `python run.py`. It needs Windows 10 version 2004 or
newer, so the overlay can be hidden from screen capture.

It never asks you to mark anything. It waits until a browser window is on screen,
attaches to it, finds the playing video in it, and keeps following it: moving or resizing the window, fullscreen, theatre mode,
scrolling. The video has to be playing and not covered by another window to be
found. If it ever sticks to a wrong area, start it with `--forget`.

It starts by only watching. Ad breaks are blocked once the show itself has been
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

While it's running:

- **F8**: pause/resume.
- **F9**: "it's wrong right now". This flips the state immediately and saves
  the last 3 seconds as correction data. Corrections are weighted heavily
  in training, so run `train.py` again now and then.
- **F10**: "record as GAME". Keeps the video shown and saves up to 60 s of
  frames as game corrections.
- **Ctrl+C**: quit. Sound is restored.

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

To add your own, put images and a
`credits.json` in `paintings/`: a list of
`{"file": "a.jpg", "title": "...", "artist": "...", "date": "...", "note": "..."}`.

## Models

Trained models are versioned in `models/` (`video_v1.pt`, `video_v2.pt`, ...,
`audio_v1.pt`, ...). The app loads the highest-numbered `.onnx` of each kind, so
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
