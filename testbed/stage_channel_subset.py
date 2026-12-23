"""Stage a subset of the dataset's traces for replay under several radio channels (run_channels.sh).

    PYTHONPATH=. .venv/bin/python stage_channel_subset.py ~/channel_traces_v1 --agent 60 --mirage 60 --android 40

Every trace gets its own directory <NNN>_<kind>_<name>/ with a hard link to the original file (for agents, the
UE-side capture of the live run) and a label.csv with the labels of the original run, so a replayed run keeps its
class and group. manifest.csv lists the selection.

The whole dataset, keeping the names of an earlier staging (run_channels.sh skips the traces already recorded):

    PYTHONPATH=. .venv/bin/python stage_channel_subset.py ~/channel_traces_full --all --include-test \
        --extend ~/channel_traces_v1
"""
import argparse
import csv
import hashlib
import json
import os
import shutil
from pathlib import Path

import numpy as np
import pandas as pd

import traffic_ml as tm

ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
ap.add_argument("out", help="staging directory (must not exist or be empty)")
ap.add_argument("--agent", type=int, default=60)
ap.add_argument("--mirage", type=int, default=60)
ap.add_argument("--android", type=int, default=40)
ap.add_argument("--min-duration", type=float, default=30, help="runs shorter than this [s] are not picked")
ap.add_argument("--exclude", default="gaia-test:gaia_task_271", help="groups left out (as EXCLUDE of the notebook)")
ap.add_argument("--exclude-sessions", default="20261121-084551", help="sessions left out (the dApp deploy test)")
ap.add_argument("--seed", type=int, default=0)
ap.add_argument("--all", action="store_true", help="every eligible run (every agent run, not one per task)")
ap.add_argument("--include-test", action="store_true", help="also the test split")
ap.add_argument("--extend", help="earlier staging directory: its traces are kept under the same names")
args = ap.parse_args()
out = Path(args.out).expanduser()
if out.exists() and any(out.iterdir()):
    raise SystemExit(f"{out} is not empty")

cfg = tm.Config(results=[Path("results"), Path("results_mirage")], window_s=args.min_duration)
runs, _ = tm.load_runs(cfg, require=("mac_kpm.csv",))
runs = runs[(runs.channel == "ideal") & ~runs.group.isin(args.exclude.split(","))
            & ~runs.session.isin(args.exclude_sessions.split(","))]
raw = {}
for root in cfg.results:
    for lab in Path(root).glob("*/labels.csv"):
        for row in csv.DictReader(open(lab)):
            raw[row["run_id"]] = row

# split of every unit (split_v1.csv)
SALT, TEST_FRAC, VAL_FRAC = "v1", 0.2, 0.2
units = pd.read_csv(cfg.results[0] / "split_v1.csv").drop_duplicates("group").set_index("group")


def bucket(key):
    return int(hashlib.md5(f"{SALT}:{key}".encode()).hexdigest()[:8], 16) / 16 ** 8


def split_of(r):
    if r.group in units.index:
        return units.split[r.group]
    u = bucket(r.group if r.is_agent else r.cls)
    return "test" if u < TEST_FRAC else "val" if u < TEST_FRAC + VAL_FRAC else "train"


runs["split"] = [split_of(r) for r in runs.itertuples()]
if not args.include_test:
    runs = runs[runs.split != "test"]
runs["kind"] = np.where(runs.is_agent == 1, "agent",
                        np.where(runs.source.str.startswith("mirage2025genai/"), "mirage", "android"))
rng = np.random.default_rng(args.seed)


def trace_of(r):
    if r.kind == "agent":
        return r.path / "ue_tun.pcap"
    return Path(json.loads((r.path / "replay.json").read_text())["pcap"])


runs["trace"] = [trace_of(r) for r in runs.itertuples()]
runs = runs[runs.trace.map(lambda p: p.exists())]

prev = pd.read_csv(Path(args.extend).expanduser() / "manifest.csv") if args.extend else None
if prev is not None:
    runs = runs[~runs.run_id.isin(prev.run_id)]

pick = []
if args.all:
    args.agent = args.mirage = args.android = 10 ** 9
agent = runs[runs.kind == "agent"].sample(frac=1, random_state=args.seed).drop_duplicates("group")   # one run per task
pick.append((runs[runs.kind == "agent"] if args.all else agent).head(args.agent))
mir = runs[runs.kind == "mirage"]
share = mir.cls.value_counts(normalize=True)
n_cls = (mir.cls.value_counts() if args.all else (share * args.mirage).round().astype(int))
if not args.all:
    n_cls.iloc[0] += args.mirage - n_cls.sum()
pick.append(pd.concat([mir[mir.cls == c].sample(min(n, (mir.cls == c).sum()), random_state=args.seed)
                       for c, n in n_cls.items() if n > 0]))
andr = runs[runs.kind == "android"].sample(frac=1, random_state=args.seed)
first = andr.drop_duplicates("cls")
pick.append(pd.concat([first, andr.drop(first.index)]).head(args.android))
sel = pd.concat(pick).sample(frac=1, random_state=args.seed).reset_index(drop=True)

out.mkdir(parents=True, exist_ok=True)


def link(src, dst):
    try:
        os.link(src, dst)  
    except OSError:
        shutil.copy2(src, dst)


rows = []
if prev is not None:
    src = Path(args.extend).expanduser()
    for r in prev.itertuples():
        (out / r.dir).mkdir()
        for f in (src / r.dir).iterdir():
            link(f, out / r.dir / f.name)
    rows = prev.to_dict("records")
start = len(rows) + 1
for i, r in enumerate(sel.itertuples(), start):
    name = r.run_id.split("/", 1)[1].replace("/", "_").replace(" ", "_")[:60]
    d = out / f"{i:03d}_{r.kind}_{name}"
    d.mkdir()
    link(r.trace, d / r.trace.name)
    lab = raw[r.run_id]
    assert "," not in "".join([lab["class"], lab["source"], lab["group"]]), lab
    (d / "label.csv").write_text(f"{lab['is_agent']},{lab['class']},{lab['source']},{lab['group']}\n")
    rows.append({"dir": d.name, "run_id": r.run_id, "kind": r.kind, "cls": r.cls, "group": r.group,
                 "split": r.split, "duration_s": round(r.duration_s, 1), "trace": str(r.trace)})
man = pd.DataFrame(rows)
man.to_csv(out / "manifest.csv", index=False)
print(man.groupby(["kind", "split"]).size().unstack(fill_value=0).to_string())
print(man.groupby("kind").cls.nunique().rename("classes").to_string())
cap = 120
hours = (np.minimum(man.duration_s, cap) + 25).sum() / 3600
new = man.iloc[start - 1:]
hours_new = (np.minimum(new.duration_s, cap) + 15).sum() / 3600
print(f"{len(man)} traces in {out} ({len(new)} new); about {hours:.1f} h per channel profile with --max-duration "
      f"{cap}, {hours_new:.1f} h for the new ones only")
