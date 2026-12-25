"""
The big training run: fine-tunes whole image models on every GPU of a rented machine.

    python mega/sweep.py --name NAME --preset mega      (smoke | standard | mega)

What it does, in order. Everything is saved per job in mega/runs/NAME/, so running the
same command again after a crash carries on where it stopped:
  1. sweep   many settings, each scored by 5-fold cross-validation split by whole
             video. The first is "frozen", i.e. how video_v1-v3 were made: the
             number to beat.
  2. seeds   the best few again with other random seeds (is the win real?).
  3. test    winner and "frozen", trained without the locked test videos, scored on them
             ONCE. Those videos (and the bc_* broadcast with real commercials)
             played no part in choosing the winner.
  4. final   winner trained on everything except the broadcast ->
             candidate.pt + report.md. Never goes live by itself.
"""
import argparse
import csv
import json
import os
import queue
import random
import shutil
import subprocess
import sys
import threading
import time
import zlib

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, HERE)
RUNS = os.path.join(HERE, "mega", "runs")
FOLDS = 5
LIVE_WEIGHT = 4.0       # frames from my own live streams (fix_*, auto_*) are drawn more often
SMALL_WIN = 0.003       # a slower model must beat a faster one by this much
MS = {"mobilenet_v3_large": 24, "efficientnet_b0": 37, "efficientnet_b2": 52,
      "convnext_tiny": 100}  # per frame on a laptop, 4 threads

PRESETS = {
    "smoke": dict(backbones=["mobilenet_v3_large"], lrs=[3e-4], regs=["plain"], epochs=1,
                  per_epoch=256, top=1, seeds=[1], folds=2),
    "standard": dict(backbones=["mobilenet_v3_large", "efficientnet_b0"], lrs=[1e-4, 3e-4],
                     regs=["plain", "strong"], epochs=10, per_epoch=40000, top=2, seeds=[1],
                     folds=FOLDS),
    "mega": dict(backbones=list(MS), lrs=[1e-4, 3e-4, 1e-3], regs=["plain", "strong"],
                 epochs=10, per_epoch=70000, top=4, seeds=[1, 2], folds=FOLDS),
}


# ------------------------------------------------------------------ data ---
def load_items():
    """[dict(path, y, group, kind)]. group = one video: never split between
    training and scoring. kind: game | ad | live | broadcast."""
    items, seen = [], set()
    for root in ("data", "data_mega"):
        base = os.path.join(HERE, root)
        for b in sorted(os.listdir(base)) if os.path.isdir(base) else []:
            p = os.path.join(base, b, "labels.csv")
            if b.startswith("audio_") or b.endswith(".partial") or not os.path.exists(p):
                continue
            kind = ("game" if b.startswith("yt_game") else "ad" if b.startswith("yt_ad")
                    else "broadcast" if b.startswith("bc_") else "live")
            with open(p) as f:
                for r in csv.DictReader(f):
                    path = f"{root}/{b}/{r['file']}"
                    if r["label"] in ("game", "ad") and path not in seen:
                        seen.add(path)
                        # live folders of one day come from one stream: one group
                        g = "live_" + b.split("_")[-1] if kind == "live" else b
                        items.append(dict(path=path, y=int(r["label"] == "ad"), group=g, kind=kind))
    return items


def assign(items, folds):
    """group -> 'test', 'broadcast' or a fold number; stable between runs."""
    out = {}
    for kind in ("game", "ad", "live"):
        gs = sorted({i["group"] for i in items if i["kind"] == kind},
                    key=lambda g: zlib.crc32(("split1" + g).encode()))
        n_test = {"game": max(1, round(len(gs) / 6)), "ad": max(1, round(len(gs) / 6)), "live": 0}[kind]
        for k, g in enumerate(gs):
            out[g] = "test" if k < n_test else (k - n_test) % folds
    for i in items:
        if i["kind"] == "broadcast":
            out[i["group"]] = "broadcast"
    return out


class Frames:
    """Torch dataset; index = (item number, draw id). draw id -1 = unaltered."""

    def __init__(self, items, strong=False):
        self.items, self.strong = items, strong

    def __len__(self):
        return len(self.items)

    def __getitem__(self, ij):
        import cv2
        import numpy as np
        import torch

        from common import IMG_SIZE, normalize_frame
        from train import augment
        i, draw = ij
        it = self.items[i]
        img = cv2.imread(os.path.join(HERE, it["path"]))
        if img is None:
            img = np.zeros((180, 320, 3), np.uint8)
        if draw >= 0:
            img = augment(img, f"{it['path']}|{draw}")
            if self.strong:  # cover a random patch: no single logo/scorebug decides
                rng = np.random.default_rng(draw)
                h, w = img.shape[:2]
                ph, pw = int(h * rng.uniform(.1, .4)), int(w * rng.uniform(.1, .4))
                y, x = rng.integers(0, h - ph), rng.integers(0, w - pw)
                img[y:y + ph, x:x + pw] = rng.integers(0, 255, 3)
        x = cv2.resize(normalize_frame(img), (IMG_SIZE, IMG_SIZE), interpolation=cv2.INTER_AREA)
        return torch.from_numpy(x[:, :, ::-1].copy()), it["y"], i


def draw_weights(items):
    """Ads and games equally often; long videos more often than short ones, but
    only by the square root of their length."""
    import collections

    import numpy as np
    n = collections.Counter(i["group"] for i in items)
    w = np.array([(LIVE_WEIGHT if i["kind"] == "live" else 1.0) / n[i["group"]] ** 0.5 for i in items])
    y = np.array([i["y"] for i in items])
    for c in (0, 1):
        w[y == c] /= w[y == c].sum()
    return w / w.sum()


# --------------------------------------------------------------- one job ---
def worker_init(_):
    import cv2
    cv2.setNumThreads(1)


def run_job(job_path):
    """Train one model on some groups, score it on others. Runs in its own process
    with one visible GPU."""
    import numpy as np
    import torch
    import torch.nn as nn

    from common import PREP_VERSION, build_backbone, make_head
    with open(job_path) as f:
        job = json.load(f)
    cfg, out = job["cfg"], job["out"]
    dev = "cuda" if torch.cuda.is_available() else "cpu"
    torch.manual_seed(job["seed"])
    torch.backends.cudnn.benchmark = True
    if dev == "cuda":
        torch.set_float32_matmul_precision("high")
    with open(job["items"]) as f:
        items = json.load(f)
    where = assign(items, job["folds"])
    train = [i for i in items if where[i["group"]] in job["train_on"]]
    score = [i for i in items if where[i["group"]] in job["score_on"]]
    limit = job.get("limit")
    if limit:  # smoke test
        random.Random(0).shuffle(score)
        score = score[:limit]

    net = build_backbone(cfg["backbone"]).to(dev)
    with torch.inference_mode():
        dim = net.eval()(torch.zeros(1, 3, 224, 224, device=dev)).shape[1]
    head = make_head(dim).to(dev)
    model = nn.Sequential(net, head)
    frozen = cfg["frozen"]
    if frozen:
        net.requires_grad_(False)
    params = [{"params": head.parameters(), "lr": 1e-3}]
    if not frozen:
        params.append({"params": net.parameters(), "lr": cfg["lr"]})
    opt = torch.optim.AdamW(params, weight_decay=0.02)
    batch = job["batch"]
    steps = max(1, cfg["epochs"] * cfg["per_epoch"] // batch)
    sched = torch.optim.lr_scheduler.OneCycleLR(
        opt, [p["lr"] for p in params], total_steps=steps + 1, pct_start=0.1)
    ema = {k: v.detach().clone() for k, v in model.state_dict().items()}
    mean = torch.tensor([.485, .456, .406], device=dev).view(1, 3, 1, 1)
    std = torch.tensor([.229, .224, .225], device=dev).view(1, 3, 1, 1)
    amp = dict(device_type=dev, dtype=torch.bfloat16, enabled=dev == "cuda")

    def prep(x):
        return (x.to(dev, non_blocking=True).permute(0, 3, 1, 2).float() / 255 - mean) / std

    def loader(data, idx, strong=False):
        chunks = [idx[k:k + batch] for k in range(0, len(idx), batch)]
        nw = job["loaders"]
        return torch.utils.data.DataLoader(
            Frames(data, strong), batch_sampler=chunks, num_workers=nw, worker_init_fn=worker_init,
            pin_memory=dev == "cuda", **(dict(prefetch_factor=2) if nw else {}))

    rng = np.random.default_rng(job["seed"])
    picks = rng.choice(len(train), steps * batch, p=draw_weights(train))
    base = job["seed"] * 10 ** 9
    t0 = time.time()
    strong = cfg["reg"] == "strong"
    for k, (x, y, _) in enumerate(loader(train, [(int(i), base + n) for n, i in enumerate(picks)], strong)):
        model.train()
        if frozen:
            net.eval()
        x, y = prep(x), y.to(dev).float()
        if strong and not frozen:  # mixup
            lam = float(rng.beta(0.2, 0.2))
            perm = torch.randperm(len(x), device=dev)
            x, y = lam * x + (1 - lam) * x[perm], lam * y + (1 - lam) * y[perm]
        with torch.autocast(**amp):
            z = model(x).squeeze(1)
        # slightly soft targets: keeps scores usable for run.py's thresholds
        loss = nn.functional.binary_cross_entropy_with_logits(z.float(), y * 0.96 + 0.02)
        opt.zero_grad(set_to_none=True)
        loss.backward()
        nn.utils.clip_grad_norm_(model.parameters(), 1.0)
        opt.step()
        sched.step()
        d = min(0.999, (1 + k) / (10 + k))
        with torch.no_grad():
            for name, v in model.state_dict().items():
                if v.is_floating_point():
                    ema[name].lerp_(v, 1 - d)
                else:
                    ema[name].copy_(v)
        if k % 50 == 0 or k == steps - 1:
            rate = (k + 1) * batch / (time.time() - t0)
            print(f"step {k + 1}/{steps} loss {loss.item():.3f} {rate:.0f} img/s", flush=True)
    if not np.isfinite(loss.item()):
        raise SystemExit("training diverged")
    model.load_state_dict(ema)
    model.eval()

    P = np.zeros(len(score), np.float32)
    if score:
        with torch.inference_mode(), torch.autocast(**amp):
            for x, _, i in loader(score, [(n, -1) for n in range(len(score))]):
                P[i.numpy()] = torch.sigmoid(model(prep(x)).squeeze(1).float()).cpu().numpy()
    if job.get("save"):
        half = {n: (v.half() if v.is_floating_point() else v).cpu() for n, v in net.state_dict().items()}
        ck = {"head": {n: v.cpu() for n, v in head.state_dict().items()}, "dim": dim,
              "prep": PREP_VERSION, "backbone": cfg["backbone"], "net": half, "cfg": cfg}
        torch.save(ck, out + ".pt.tmp")
        os.replace(out + ".pt.tmp", out + ".pt")
    np.savez(out + ".tmp.npz", p=P, path=np.array([i["path"] for i in score]))
    os.replace(out + ".tmp.npz", out + ".npz")  # its existence = job done
    print(f"done in {time.time() - t0:.0f} s", flush=True)


# --------------------------------------------------------------- metrics ---
def metrics(results, info):
    """results: {path: ad prob}. Every video counts equally, so one long game
    can't dominate."""
    import collections

    import numpy as np
    vids = collections.defaultdict(list)
    for path, p in results.items():
        i = info[path]
        vids[i["kind"], i["y"], i["group"]].append(p >= 0.5)

    def avg(kinds, y):
        v = [np.mean(x) for (k, yy, _), x in vids.items() if k in kinds and yy == y]
        return float(np.mean(v)) if v else None
    m = dict(ads_caught=avg(("ad",), 1), game_blacked=avg(("game",), 0),
             live_ads_caught=avg(("live",), 1), live_game_blacked=avg(("live",), 0),
             broadcast_ads_caught=avg(("broadcast",), 1),
             broadcast_game_blacked=avg(("broadcast",), 0))
    if m["ads_caught"] is not None and m["game_blacked"] is not None:
        m["error"] = (1 - m["ads_caught"] + m["game_blacked"]) / 2
    return m


def pct(x):
    return "-" if x is None else f"{x:.1%}"


# ---------------------------------------------------------- orchestration ---
class Run:
    def __init__(self, args):
        import torch
        self.args, self.preset = args, PRESETS[args.preset]
        self.dir = os.path.join(RUNS, args.name)
        os.makedirs(os.path.join(self.dir, "jobs"), exist_ok=True)
        self.gpus = list(range(torch.cuda.device_count())) or [None]
        slots = len(self.gpus) * args.per_gpu
        self.loaders = args.loaders if args.loaders is not None else max(2, (os.cpu_count() or 4) // slots - 1)
        if os.path.isdir("/dev/shm"):  # rented containers often have little shared memory
            free_mb = shutil.disk_usage("/dev/shm").free / 1e6
            per_batch = args.batch * 224 * 224 * 3 / 1e6
            self.loaders = max(1, min(self.loaders, int(free_mb * 0.7 / (per_batch * 3 * slots))))
        # the frames in use are fixed when a run starts: more can be uploaded meanwhile
        # (for the next run), and resuming carries on with the same ones
        self.manifest = os.path.join(self.dir, "items.json")
        if not os.path.exists(self.manifest):
            with open(self.manifest + ".tmp", "w") as f:
                json.dump(load_items(), f)
            os.replace(self.manifest + ".tmp", self.manifest)
        with open(self.manifest) as f:
            self.items = json.load(f)
        self.info = {i["path"]: i for i in self.items}
        self.where = assign(self.items, self.preset["folds"])
        self.key = json.dumps(self.preset, sort_keys=True)  # results only count for this preset
        keyfile = os.path.join(self.dir, "preset.txt")
        if os.path.exists(keyfile) and open(keyfile).read() != self.key:
            sys.exit(f"{self.dir} was made with another preset. Use a new --name.")
        with open(keyfile, "w") as f:
            f.write(self.key)
        self.failed = []

    def log(self, msg):
        line = f"[{time.strftime('%H:%M:%S')}] {msg}"
        print(line, flush=True)
        with open(os.path.join(self.dir, "progress.txt"), "a") as f:
            f.write(line + "\n")

    def job(self, cfg, tag, seed, train_on, score_on, save=False):
        out = os.path.join(self.dir, "jobs", f"{cfg['id']}-{tag}-s{seed}")
        return dict(cfg=cfg, out=out, seed=seed, train_on=train_on, score_on=score_on, save=save,
                    items=self.manifest, folds=self.preset["folds"], batch=self.args.batch, loaders=self.loaders,
                    limit=300 if self.args.preset == "smoke" else None)

    def run(self, jobs, title):
        """Run jobs, one process per GPU slot. A failed job is retried once with a
        smaller batch (usually: out of GPU memory), then skipped."""
        todo = [j for j in jobs if not os.path.exists(j["out"] + ".npz")]
        self.log(f"{title}: {len(jobs)} jobs, {len(jobs) - len(todo)} already done")
        q, t0, done, lock = queue.Queue(), time.time(), [0], threading.Lock()
        for j in todo:
            q.put(j)

        def slot(gpu):
            while True:
                try:
                    j = q.get_nowait()
                except queue.Empty:
                    return
                env = dict(os.environ, PYTHONUTF8="1")
                if gpu is not None:
                    env["CUDA_VISIBLE_DEVICES"] = str(gpu)
                for attempt in range(2):
                    jp = j["out"] + ".json"
                    with open(jp, "w") as f:
                        json.dump(j, f)
                    with open(j["out"] + ".log", "a") as lg:
                        rc = subprocess.run([sys.executable, os.path.abspath(__file__), "--job", jp],
                                            stdout=lg, stderr=lg, env=env, cwd=HERE).returncode
                    if rc == 0 and os.path.exists(j["out"] + ".npz"):
                        break
                    j = dict(j, batch=max(16, j["batch"] // 2))
                with lock:
                    done[0] += 1
                    name = os.path.basename(j["out"])
                    if not os.path.exists(j["out"] + ".npz"):
                        self.failed.append(name)
                        self.log(f"  FAILED {name}: see jobs/{name}.log")
                    left = (time.time() - t0) / done[0] * (len(todo) - done[0])
                    self.log(f"  {done[0]}/{len(todo)} {name}  ~{left / 60:.0f} min left in this step")
        ts = [threading.Thread(target=slot, args=(g,)) for g in self.gpus for _ in range(self.args.per_gpu)]
        for t in ts:
            t.start()
        for t in ts:
            t.join()

    def collect(self, jobs):
        import numpy as np
        res = {}
        for j in jobs:
            if not os.path.exists(j["out"] + ".npz"):
                return None  # incomplete settings don't compete
            d = np.load(j["out"] + ".npz")
            res.update(zip(d["path"].tolist(), d["p"].tolist()))
        return metrics(res, self.info)

    def cv_jobs(self, cfg, seed):
        k = self.preset["folds"]
        return [self.job(cfg, f"f{f}", seed, [g for g in range(k) if g != f], [f]) for f in range(k)]


def configs(p):
    base = dict(epochs=p["epochs"], per_epoch=p["per_epoch"])
    out = [dict(base, id="frozen", backbone="mobilenet_v3_large", lr=0, reg="plain", frozen=True,
                epochs=min(5, p["epochs"]))]
    for b in p["backbones"]:
        for lr in p["lrs"]:
            for reg in p["regs"]:
                out.append(dict(base, id=f"{b}-lr{lr:g}-{reg}", backbone=b, lr=lr, reg=reg, frozen=False))
    return out


def pick(table):
    """Lowest error; a slower model has to win by SMALL_WIN per step up in cost."""
    order = {b: n for n, b in enumerate(sorted(MS, key=MS.get))}
    return min(table, key=lambda r: r[1]["error"] + SMALL_WIN * order[r[0]["backbone"]])


def main():
    import numpy as np
    ap = argparse.ArgumentParser()
    ap.add_argument("--name", default="run1")
    ap.add_argument("--preset", choices=PRESETS, default="standard")
    ap.add_argument("--per-gpu", type=int, default=1, help="jobs at once on each GPU")
    ap.add_argument("--batch", type=int, default=128)
    ap.add_argument("--loaders", type=int, help="image loading processes per job (default: all cores shared)")
    ap.add_argument("--job", help=argparse.SUPPRESS)
    args = ap.parse_args()
    if args.job:
        return run_job(args.job)

    r = Run(args)
    p = r.preset
    n = {k: (len({i["group"] for i in r.items if i["kind"] == k}), sum(i["kind"] == k for i in r.items))
         for k in ("game", "ad", "live", "broadcast")}
    r.log(f"{args.name} ({args.preset}) on {len(r.gpus) if r.gpus[0] is not None else 'no'} GPU(s), "
          f"{r.loaders} loaders per job. " + ", ".join(f"{k}: {v[0]} videos {v[1]} frames" for k, v in n.items()))
    if n["game"][0] < p["folds"] + 1 or n["ad"][0] < p["folds"] + 1:
        sys.exit("Not enough videos. Run mega/extract.py and send the data again.")
    from common import build_backbone
    for b in {c["backbone"] for c in configs(p)}:  # download once, not once per job
        build_backbone(b)

    cfgs = configs(p)
    r.run([j for c in cfgs for j in r.cv_jobs(c, 0)], "1/4 sweep")
    table = [(c, m) for c in cfgs if (m := r.collect(r.cv_jobs(c, 0)))]
    tuned = sorted((t for t in table if not t[0]["frozen"]), key=lambda t: t[1]["error"])
    frozen = next((t for t in table if t[0]["frozen"]), None)
    if not tuned or not frozen:
        sys.exit("The sweep failed. Look at mega/runs/" + args.name + "/jobs/*.log")

    top = [c for c, _ in tuned[:p["top"]]]
    r.run([j for c in top for s in p["seeds"] for j in r.cv_jobs(c, s)], "2/4 seeds")
    again = []
    for c in top:
        ms = [m for s in [0] + p["seeds"] if (m := r.collect(r.cv_jobs(c, s)))]
        avg = {k: (float(np.mean([m[k] for m in ms])) if all(m[k] is not None for m in ms) else None) for k in ms[0]}
        avg["spread"] = max(m["error"] for m in ms) - min(m["error"] for m in ms)
        again.append((c, avg))
    win = pick(again)[0]
    r.log(f"winner: {win['id']}")

    allf = list(range(p["folds"]))
    tests = [r.job(c, "test", 0, allf, ["test", "broadcast"]) for c in (frozen[0], win)]
    r.run(tests, "3/4 locked test")
    locked = [r.collect([j]) for j in tests]
    fin = r.job(win, "final", 0, allf + ["test"], ["broadcast"], save=True)
    r.run([fin], "4/4 final model")
    cand = os.path.join(r.dir, "candidate.pt")
    if os.path.exists(fin["out"] + ".pt"):
        shutil.copyfile(fin["out"] + ".pt", cand)

    def row(name, m, extra=""):
        return (f"| {name} | {pct(m.get('error'))} | {pct(m['ads_caught'])} | {pct(m['game_blacked'])} | "
                f"{pct(m['live_ads_caught'])} | {pct(m['live_game_blacked'])} | {extra} |")
    head = ("| Settings | Error | Ads caught | Game blacked | Your streams: ads caught | "
            "Your streams: game blacked | {} |\n|---|---|---|---|---|---|---|")
    L = [f"# {args.name} ({args.preset})", "",
         "Single frames at a 0.5 threshold, every video counting equally. run.py also averages over time, "
         "so live results differ.", "", "## Locked test (videos no model trained on or was chosen with)", "",
         "| Model | Ads caught | Game blacked | Real broadcast: ads caught | Real broadcast: game blacked |",
         "|---|---|---|---|---|"]
    for nme, m in zip(("frozen (today's recipe)", f"**{win['id']}**"), locked):
        L.append(f"| {nme} | " + (" | ".join(pct(m[k]) for k in (
            "ads_caught", "game_blacked", "broadcast_ads_caught", "broadcast_game_blacked")) if m else "failed | | |") + " |")
    L += ["", "## Best few, averaged over seeds", "", head.format("Spread between seeds")]
    L += [row(c["id"], m, pct(m["spread"])) for c, m in sorted(again, key=lambda t: t[1]["error"])]
    L += ["", "## Whole sweep", "", head.format("Laptop ms/frame")]
    L += [row(c["id"], m, str(MS[c["backbone"]])) for c, m in sorted(table, key=lambda t: t[1]["error"])]
    if r.failed:
        L += ["", "Failed jobs: " + ", ".join(sorted(set(r.failed)))]
    L += ["", "candidate.pt is not live. Check it on the laptop first (README in mega/)."]
    with open(os.path.join(r.dir, "report.md"), "w", encoding="utf-8") as f:
        f.write("\n".join(L) + "\n")
    ok = os.path.exists(cand) and all(locked)
    r.log("ALL DONE" if ok else "FINISHED WITH PROBLEMS: final model or test missing")
    print("\n".join(L[:12]))
    sys.exit(0 if ok else 1)


if __name__ == "__main__":
    main()
