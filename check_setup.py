"""Used by start.ps1: load every library and model run.py needs, and score one
blank frame and some noise. Covers nothing, mutes nothing, captures nothing."""
import sys
import tkinter

import comtypes  # noqa: F401
import mss  # noqa: F401
import numpy as np
import psutil  # noqa: F401
import pynput  # noqa: F401
import soundcard  # noqa: F401
import torch
from PIL import ImageTk  # noqa: F401
from pycaw.pycaw import AudioUtilities  # noqa: F401

import audio
from common import PREP_VERSION, Embedder, Paintings, latest_version, make_head

tkinter.Tcl().eval("info patchlevel")
path = latest_version("video")
ck = torch.load(path, map_location="cpu")
if ck.get("prep") != PREP_VERSION:
    sys.exit(f"{path} doesn't match this version of the code.")
head = make_head(ck["dim"])
head.load_state_dict(ck["head"])
x = torch.from_numpy(Embedder(ck).embed([np.zeros((180, 320, 3), np.uint8)]))
p = torch.sigmoid(head(x)).item()
scorer = audio.load_audio_model()
if scorer is None:
    sys.exit("The audio model didn't load.")
scorer(np.random.default_rng(0).normal(0, 0.05, 4 * audio.SR).astype(np.float32), 0.05)
n = len(Paintings().items)  # optional: the overlay is black without them
if not 0 <= p <= 1:
    sys.exit("The video model is damaged. Download the whole repo again.")
print(f"OK: Python {sys.version.split()[0]}, torch {torch.__version__}, "
      f"video + audio models" + (f", {n} pictures" if n else ""))
