# focusfilter

Real-time commercial blocker for live streams on Windows. It watches the video playing
in the browser, and when an ad break starts it blacks out the picture and mutes the sound
until the show is back. Works on live streams, typically reacts in 1 to 2 seconds, and runs
on a laptop CPU.

Python, PyTorch, OpenCV, Win32.

## How it works

![Image, audio and timing models feeding one decision](docs/how-it-works.png)

- **Image model**: frozen MobileNetV3 features with a small trained classifier on top, up to
  8 frames per second.
- **Audio model**: small classifier on 1-second chunks of system audio. Quiet audio and crowd
  noise are weighted down.
- **Timing model**: semi-Markov model of how long play and ad breaks last. Shifts the score
  toward whichever is more likely at that point.
- **Decision**: 2-second average with separate on/off thresholds and minimum durations, so it
  doesn't flicker.

## Implementation notes

**Overlay.** The black window covers the same pixels that are being captured. It is excluded
from screen capture with `SetWindowDisplayAffinity`, so the models still see the stream
underneath and can detect when the show returns.

**Video detection.** No manual setup. The player is located as the largest moving rectangle in
the browser window and tracked through resizing, scrolling and fullscreen.

**Training data.** Labels come from the source: official full-broadcast uploads have the ads
cut out, and commercial compilations are all ads. Corrections made with a hotkey while watching
are saved and weighted higher in the next training run.

**Normalization.** Shows and ads come from sources with different video quality, which a model
can learn instead of the content. Every frame is reduced to the same resolution in training
and live.

**Offline testing.** `replay.py` splices ads into a recorded broadcast and runs the live decision
code on it with models that haven't seen those files. Thresholds were tuned this way.

## Results

| Test | Ads caught | Show blocked |
|---|---|---|
| Simulated streams, 72 min, without timing model | 95.2% | 1.4% |
| Single frames, 5-fold cross-validation by video | 92.9% | 3.8% |
| Full TV broadcast from 2008, 3 hours | 97.2% | 10.2% |

The broadcast test excludes studio segments. The included models are trained on sports
broadcasts; for other content, collect matching data and retrain ([docs/USAGE.md](docs/USAGE.md)).

## Install

Windows 10 (2004) or later. Nothing else has to be installed first.

1. Download [FocusFilter.exe](https://github.com/bmagnos/focus-filter/raw/main/FocusFilter.exe)
   and open it.
2. Click **Install FocusFilter**. It downloads Python, the libraries and the trained models
   (2 to 10 minutes, about 1 GB on disk), then starts.
3. From then on, use the **FocusFilter** icon on the desktop.

The program is not code-signed yet, so Windows shows "Windows protected your PC" the first
time. Choose **More info**, then **Run anyway**. The source is in [launcher/](launcher).

The window shows what it is doing and how to use it. Closing it stops the program. It updates
itself on start and can be removed under Settings > Apps.

See [docs/USAGE.md](docs/USAGE.md) for hotkeys, options and training.

## Layout

| | |
|---|---|
| `run.py` | main program |
| `launcher/`, `start.ps1` | app window, installer, updates |
| `common.py` | capture, overlay, decision logic, timing model |
| `paintings.py`, `paintings.json` | paintings shown during breaks, downloaded from museum sites |
| `train.py`, `audio.py` | model training and evaluation |
| `collect.py`, `mine.py` | dataset collection |
| `replay.py`, `eval_timing.py` | offline tests |
| `mega/` | fine-tuning the full image model on a GPU machine |
| `training/features.npz` | extracted training features (source footage is copyrighted and not included) |
