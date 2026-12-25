# focusfilter

Real-time commercial blocker for football streams on Windows. It watches the video playing
in the browser, and when an ad break starts it blacks out the picture and mutes the sound
until the game is back. Works on live streams, typically reacts in 1 to 2 seconds, and runs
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
underneath and can detect when the game returns.

**Video detection.** No manual setup. The player is located as the largest moving rectangle in
the browser window and tracked through resizing, scrolling and fullscreen.

**Training data.** Labels come from the source: official full-game uploads have the ads cut
out, and commercial compilations are all ads. Corrections made with a hotkey during a game are
saved and weighted higher in the next training run.

**Normalization.** Games and ads come from sources with different video quality, which a model
can learn instead of the content. Every frame is reduced to the same resolution in training
and live.

**Offline testing.** `replay.py` splices ads into a recorded game and runs the live decision
code on it with models that haven't seen those files. Thresholds were tuned this way.

## Results

| Test | Ads caught | Game blocked |
|---|---|---|
| Simulated streams, 72 min, without timing model | 95.2% | 1.4% |
| Single frames, 5-fold cross-validation by video | 92.9% | 3.8% |
| Single frames with the field visible | | 0.3% |
| 2008 Super Bowl TV broadcast, full pipeline | 97.2% | 10.2% |

The broadcast test excludes pregame, halftime and postgame.

## Install

Requires Windows 10 2004 or later.

```
git clone --depth 1 https://github.com/bmagnos/focus-filter
```

Run `FocusFilter.exe`. The first start downloads Python and the dependencies (5 to 10 minutes)
and adds a desktop shortcut. Trained models are included.

See [docs/USAGE.md](docs/USAGE.md) for hotkeys, options and training.

## Layout

| | |
|---|---|
| `run.py` | main program |
| `common.py` | capture, overlay, decision logic, timing model |
| `train.py`, `audio.py` | model training and evaluation |
| `collect.py`, `mine.py` | dataset collection |
| `replay.py`, `eval_timing.py` | offline tests |
| `mega/` | fine-tuning the full image model on a GPU machine |
| `training/features.npz` | extracted training features (source footage is copyrighted and not included) |
