# Big training run on a rented GPU machine

Instead of training a small layer on top of a fixed image model (`train.py`), this
fine-tunes whole image models, compares 25 settings, and tests the winner on videos
that played no part in choosing it.

## 1. Rent a machine
- Linux with **NVIDIA GPUs** and SSH access. Driver **580 or newer** (CUDA 13).
- **Lots of CPU cores: 16 or more per GPU.** Preparing images is the slow part, so a
  machine with few cores leaves its GPUs waiting.
- 24 GB of memory per GPU is plenty. 64 GB+ system memory, 50 GB disk.
- 4 to 8 mid-range GPUs beat one top-end GPU: the 168 jobs run side by side.
- On vast.ai: use the PyTorch template with SSH, **60 GB container disk** (the default 16 GB is too
  small; set it before renting), and check that
  "Max CUDA" is 13.2 or higher.

## 2. Run it (PowerShell, in the focusfilter folder)
Add `-Port` and `-Key` if your machine needs them.

    .\mega\remote.ps1 send   -To user@host
    .\mega\remote.ps1 start  -To user@host -Preset standard -Name first
    .\mega\remote.ps1 status -To user@host
    .\mega\remote.ps1 fetch  -To user@host -Name first

`start` installs everything, tests every step in miniature, then does the real run. The
laptop can be off meanwhile. If it stops, run `start` again: finished jobs are kept.
Do `standard` (58 jobs) first; if its report looks right, run `-Preset mega -Name big`
on the same machine. **Shut the machine down after fetching.**

## 3. Read the report, then try the model
Results land in `mega/runs/<name>/`. In `report.md`, compare the winner with "frozen"
(today's recipe) in the locked test, above all in the two real broadcast columns. If it
isn't clearly better there, keep the current model.

    python run.py --model mega/runs/big/candidate.pt     try it live, changes nothing
    python replay.py ... --sweep                         thresholds may need retuning

To make it the live model, copy it to `models/video_v<next number>.pt`.

## More data
The run can only learn from the variety it is given: 24 games and about 180 ad videos.
More games (other networks, seasons, night/snow) help more than a longer run. Put them in
the games folder (official uploads with the commercials cut out), then:

    python mega/extract.py --local-games DIR --local-ads DIR --broadcast broadcasts/tv_2008.json

Known limits: the same commercial can appear in two ad compilations, so ad scores are a
little optimistic; the real broadcast is one 2008 game. Sound (`audio.py`) trains in
minutes on the laptop and isn't part of this.
