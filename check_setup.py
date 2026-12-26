"""Used by start.ps1 and for testing a build (engine.exe --check-setup): load every
library and model run.py needs, and score one blank frame and some noise. Covers
nothing, mutes nothing, captures nothing."""
import sys


def main():
    import tkinter

    import comtypes  # noqa: F401
    import mss  # noqa: F401
    import numpy as np
    import onnxruntime
    import psutil  # noqa: F401
    import pynput  # noqa: F401
    import soundcard  # noqa: F401
    from PIL import ImageTk  # noqa: F401
    from pycaw.pycaw import AudioUtilities  # noqa: F401

    import audio
    import paintings
    import run  # noqa: F401
    from common import load_video_model

    tkinter.Tcl().eval("info patchlevel")
    video = load_video_model()
    if video is None:
        return "No video model fits this version of the code."
    p = video.score(np.zeros((180, 320, 3), np.uint8))
    scorer = audio.load_audio_model()
    if scorer is None:
        return "The audio model didn't load."
    scorer(np.random.default_rng(0).normal(0, 0.05, 4 * audio.SR).astype(np.float32), 0.05)
    n = len(paintings.load())  # listed; the images themselves come later
    if not 0 <= p <= 1:
        return "The video model is damaged. Download the whole repo again."
    print(f"OK: Python {sys.version.split()[0]}, onnxruntime {onnxruntime.__version__}, "
          f"video + audio models" + (f", {n} pictures" if n else ""))
    return 0


if __name__ == "__main__":
    sys.exit(main())
