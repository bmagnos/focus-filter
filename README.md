# FocusFilter

A browser for live streams on Windows that blocks the commercials. When an ad break starts,
it covers the video with a painting and mutes the sound until the show is back. It looks a
few seconds ahead in the stream, so the cover is there from the first frame of the break. The
detection runs on a laptop CPU: no video or sound leaves the PC.

C#, WebView2, JavaScript, Python, PyTorch, ONNX Runtime, OpenCV.

## Install

Windows 10 (2004) or later, 64-bit.

1. Download [FocusFilter-Setup.exe](https://github.com/bmagnos/focus-filter/releases/latest/download/FocusFilter-Setup.exe)
   and open it. The program is not code-signed yet, so Windows shows "Windows protected your
   PC". Choose **More info**, then **Run anyway**.
2. Click **Install**.
3. Open FocusFilter, go to your stream and press play.

It tells you when there is a new version, and is removed under Settings > Apps. See
[docs/USAGE.md](docs/USAGE.md) for the buttons and keys.

## How it works

![Image, audio and timing models feeding one decision](docs/how-it-works.png)

- **Looking ahead**: streams reach the player in small pieces, several seconds before they are
  shown. Each piece also goes to a second, hidden player that runs about 5 seconds ahead. What
  it shows now is what the viewer sees 5 seconds later.
- **Image model**: MobileNetV3 features with a small trained classifier on top, about 8 frames
  per second.
- **Audio model**: small classifier on 1-second pieces of sound. Quiet audio and crowd noise
  count less.
- **Timing model**: semi-Markov model of how long the show and ad breaks last. Extra evidence
  for whichever is more likely at that point.
- **Decision**: every score is evidence for or against a commercial. Once there is enough of
  it, the program looks back for the moment where the evidence turned, and the browser makes
  the cut on that frame.

## Implementation notes

**Browser.** A small C# window around WebView2, the browser engine that is part of Windows.
uBlock Origin Lite is built in. On top of it, pop-ups, jumps to other sites, downloads and
notification requests are blocked.

**Staying exact.** The hidden player and the visible one share the same clock, the time in the
stream. A cut is a stream time, and it is applied in the callback of the frame that has it.
If the player keeps too little in store to look ahead, it is slowed down a little until it has
enough.

**Two processes.** The detector is a separate Python program without a window. If it stops, the
cover and the mute are removed and it is started again.

**Training data.** Labels come from the source: official full-broadcast uploads have the ads
cut out, and commercial compilations are all ads.

**Normalization.** Shows and ads come from sources with different video quality, which a model
can learn instead of the content. Every frame is reduced to the same resolution in training
and live.

**Setup.** One command builds the setup from source: PyInstaller for the detector, Inno Setup for
the rest, with all downloads pinned. Updates come from GitHub Releases, are checked against a
SHA-256 and keep the old version if anything goes wrong.

## Results

| Test | Ads covered | Show hidden |
|---|---|---|
| Full TV broadcast from 2008, 3 hours, 24 breaks | 98% | 2% |
| Single frames, 5-fold cross-validation by video | 92.9% | 3.8% |

The broadcast was not used for training, but the thresholds were chosen on it. It excludes
studio segments. The included models are trained on sports broadcasts; for other content,
collect matching data and retrain ([docs/USAGE.md](docs/USAGE.md)).

Copy-protected video, as on the big subscription services, is left alone: ads in it are not
blocked.

## Layout

| | |
|---|---|
| `browser/` | the app: window, early look at the stream, clean view, start page |
| `ahead.py` | the detector: scores and decision |
| `common.py`, `audio.py` | models, timing model, training of the audio model |
| `paintings.py`, `paintings.json` | paintings shown during breaks, downloaded from museum sites |
| `packaging/`, `tools/release.ps1` | building the setup, preparing a release |
| `train.py`, `collect.py`, `mine.py` | model training and dataset collection |
| `replay.py`, `eval_timing.py` | offline tests |
| `mega/` | fine-tuning the full image model on a GPU machine |
| `training/features.npz` | extracted training features (source footage is copyrighted and not included) |
| `run.py`, `launcher/`, `start.ps1` | the first version, which covers the video in any browser by watching the screen |

## Included software

The setup contains [uBlock Origin Lite](https://github.com/uBlockOrigin/uBOL-home) (GPLv3,
unmodified) and Microsoft's WebView2 libraries. The licences of these and of the Python
libraries are in the installed folder, under `engine`.
