"""Turn trained models into the files the live program runs without PyTorch.

    python tools/export_onnx.py                  the newest video and audio model
    python tools/export_onnx.py --video models/video_v3.pt

models/video_vN.pt -> models/video_vN.onnx  (network + normalization + head)
models/audio_vN.pt -> models/audio_vN.onnx  (normalization + head)
Settings in the .pt (version of the preprocessing, live window...) go into the file's
metadata. Each file is compared with PyTorch on random input before it is saved.
Needs: pip install -r requirements.txt
"""
import argparse
import os
import sys

import numpy as np
import onnx
import onnxruntime as ort
import torch

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from common import IMG_SIZE, PREP_VERSION, Embedder, latest_version, make_head  # noqa: E402

OPSET = 18
MAX_DIFF = 1e-4  # probability


class Video(torch.nn.Module):
    """RGB image (1, H, W, 3) uint8 -> ad probability (1,)."""

    def __init__(self, ck):
        super().__init__()
        e = Embedder(ck)
        self.net, self.head = e.net.cpu(), load_head(ck)
        self.register_buffer("mean", torch.from_numpy(e.mean).view(1, 3, 1, 1))
        self.register_buffer("std", torch.from_numpy(e.std).view(1, 3, 1, 1))

    def forward(self, image):
        x = image.permute(0, 3, 1, 2).float() / 255.0
        return torch.sigmoid(self.head(self.net((x - self.mean) / self.std)).squeeze(1))


class Audio(torch.nn.Module):
    """Sound fingerprints (n, dim) from audio.features -> ad probabilities (n,)."""

    def __init__(self, ck):
        super().__init__()
        self.head = load_head(ck)
        self.register_buffer("mu", ck["mu"].float())
        self.register_buffer("sd", ck["sd"].float())

    def forward(self, features):
        return torch.sigmoid(self.head((features - self.mu) / self.sd).squeeze(1))


def load_head(ck):
    head = make_head(ck["dim"])
    head.load_state_dict(ck["head"])
    return head.eval()


def export(model, name, tests, meta, dst, dynamic=None):
    model.eval()
    tmp = dst + ".tmp"
    torch.onnx.export(model, (tests[0],), tmp, input_names=[name], output_names=["p"],
                      opset_version=OPSET, dynamic_shapes=dynamic, dynamo=True, external_data=False)
    m = onnx.load(tmp)
    m.doc_string = ""
    for part in (m.graph, *m.graph.node, *m.graph.value_info, *m.functions):
        part.doc_string = ""
        if hasattr(part, "metadata_props"):  # source file paths of this machine
            del part.metadata_props[:]
    for f in m.functions:
        for n in f.node:
            n.doc_string = ""
            del n.metadata_props[:]
    onnx.helper.set_model_props(m, {k: str(v) for k, v in meta.items()})
    onnx.checker.check_model(m)
    onnx.save(m, tmp)
    try:
        s = ort.InferenceSession(tmp, providers=["CPUExecutionProvider"])
        with torch.inference_mode():
            diff = max(float(np.abs(s.run(None, {name: t.numpy()})[0] - model(t).numpy()).max()) for t in tests)
        del s
        if not diff <= MAX_DIFF:
            sys.exit(f"{os.path.basename(dst)}: differs from PyTorch by {diff:.2g}, not saved.")
        os.replace(tmp, dst)
    finally:
        if os.path.exists(tmp):
            os.remove(tmp)
    print(f"{os.path.basename(dst)}: {os.path.getsize(dst) / 1e6:.1f} MB, "
          f"largest difference from PyTorch {diff:.1g}")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--video", default=latest_version("video"), help="video .pt (default: newest)")
    ap.add_argument("--audio", default=latest_version("audio"), help="audio .pt (default: newest)")
    args = ap.parse_args()
    torch.set_num_threads(int(os.environ.get("FOCUSFILTER_THREADS", 0)) or 2)
    torch.manual_seed(0)

    if args.video:
        ck = torch.load(args.video, map_location="cpu")
        if ck.get("prep") != PREP_VERSION:
            sys.exit(f"{args.video} is from older preprocessing; run train.py first.")
        tests = [torch.randint(0, 256, (1, IMG_SIZE, IMG_SIZE, 3), dtype=torch.uint8) for _ in range(4)]
        export(Video(ck), "image", tests,
               {"kind": "video", "prep": ck["prep"], "dim": ck["dim"],
                "backbone": ck.get("backbone", "mobilenet_v3_large"),
                "source": os.path.basename(args.video)},
               os.path.splitext(args.video)[0] + ".onnx")
    if args.audio:
        ck = torch.load(args.audio, map_location="cpu")
        if ck.get("version") != 2:
            sys.exit(f"{args.audio} is an old model; run audio.py first.")
        tests = [ck["mu"].float() + ck["sd"].float() * torch.randn(n, ck["dim"]) for n in (3, 1, 4)]
        export(Audio(ck), "features", tests,
               {"kind": "audio", "source": os.path.basename(args.audio),
                **{k: ck[k] for k in ("version", "dim", "chunk_s", "span_s", "span_chunks", "recency") if k in ck}},
               os.path.splitext(args.audio)[0] + ".onnx",
               dynamic={"features": {0: torch.export.Dim("n", min=1, max=64)}})


if __name__ == "__main__":
    main()
