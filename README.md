# focusfilter

Blocks the commercials when I'm watching football in a browser. When an ad break starts
it blacks out the video and mutes the sound, usually within a second or two, and when the
game is back it puts everything back. I use it on live streams and it works really well.

It runs in real time on a normal Windows laptop with no GPU. Written in Python with PyTorch
and OpenCV.

## How it works

![How it works: the image, audio and timing models feed one decision](docs/how-it-works.png)

It grabs the video area of the browser window up to 8 times a second and runs each frame
through MobileNetV3, which is pretrained and which I left frozen. I only trained a small
network on top of it that says "game" or "ad". That kept training fast enough to do on my
laptop.

There's a second small model that listens to the audio. It gets less say when things are
quiet or it's just crowd noise, since that doesn't tell you much.

The two scores get mixed together and then adjusted by a timing model, which knows roughly
how long the game and the ad breaks usually go for (a break one minute after the last one
is unlikely, ten minutes after is not). Then it averages over 2 seconds before switching,
otherwise the screen would flicker on and off.

## The interesting parts

**Getting training data without labeling it.** The full games the leagues upload have the
ads cut out, so every frame in those is "game", and every frame in a commercial compilation
is "ad". That gave me thousands of labeled frames without doing it by hand.

**Covering the video while still watching it.** The black window sits right on top of the
thing I'm capturing, so normally the model would just see black. Windows has a setting that
hides a window from screen capture (`SetWindowDisplayAffinity`), so the model sees through
it and can tell when the game comes back.

**Finding the video on the page.** There's nothing to set up. It looks for the biggest
rectangle that's moving, and follows it when you resize, scroll or go fullscreen.

**Not letting the model cheat.** The games and the ads came from different kinds of videos,
so a model can do well by looking at how sharp the picture is instead of what's in it.
Every frame gets shrunk to the same low resolution first so it has to look at the content.

**Testing without waiting for a live game.** `replay.py` splices ads into a recorded game
and runs the real decision code on it. I used that to pick the settings.

## Results

| | Ads caught | Game blocked by mistake |
|---|---|---|
| Fake streams made from games + ads (72 min) | 95.2% | 1.4% |
| Single frames, on videos it wasn't trained on | 92.9% | 3.8% |

When the field is on screen it almost never gets it wrong (0.3% of frames). The harder
shots are the crowd and the sideline, which is what the audio and timing models help with.

I also ran it on the original TV broadcast of the 2008 Super Bowl, which looks pretty
different from a modern stream. Not counting pregame and halftime, it caught 97.2% of the ads and blocked 10.2% of the game.

Next I want to train the whole image model instead of just the last part, on about 235,000
frames. The code for that is in [`mega/`](mega/README.md).

## Running it

You need Windows 10 (2004 or later) or Windows 11.

```
git clone --depth 1 https://github.com/bmagnos/focus-filter
```

Then double-click `FocusFilter.exe`. The first time it downloads Python and the libraries,
which takes 5 to 10 minutes. After that it just starts. Hotkeys and options are in
[docs/USAGE.md](docs/USAGE.md).

The trained models are included. The videos I trained on aren't, because they're
copyrighted, but the numbers the image model got from them are in `training/features.npz`.

## Files

- `run.py` is the program itself
- `common.py` has the screen capture, the overlay and the decision logic
- `train.py` and `audio.py` train the two models
- `collect.py` and `mine.py` build the dataset
- `replay.py` and `eval_timing.py` are for testing
