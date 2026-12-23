"""What each radio channel profile actually produced, per run and per profile: the gNB's own statistics
(gnb.log.gz: PUSCH/PUCCH SNR, BLER, MCS, HARQ rounds) and the MAC-KPM records (mac_kpm.csv: share of HARQ
retransmissions, TBS of the data PDUs). Run it on the calibration sessions to pick the profiles:

    .venv/bin/python channel_report.py results_cal                  # every session below the directory
    .venv/bin/python channel_report.py results_channel results      # channel profiles vs the ideal dataset

"""
import gzip
import json
import re
import sys
from pathlib import Path

import numpy as np
import pandas as pd

import traffic_ml as tm

DL = re.compile(r"dlsch_rounds ([\d/]+), dlsch_errors (\d+).*?\(SNR ([-\d.]+)[+-][\d.]+\).*?BLER ([\d.]+) MCS \(\d\) (\d+)")
UL = re.compile(r"ulsch_rounds ([\d/]+), ulsch_errors (\d+).*?BLER ([\d.]+) MCS \(\d\) (\d+).*?SNR ([-\d.]+)")
PH = re.compile(r"PH (-?\d+) dB PCMAX (-?\d+) dBm, average RSRP (-?\d+)")   # power headroom, RSRP the UE reports


def gnb_stats(path):
    """Per direction: last HARQ rounds and errors, max MCS, mean BLER and SNR over the periodic stat lines."""
    dl, ul, ph = [], [], []
    with gzip.open(path, "rt", errors="replace") as f:
        for line in f:
            if m := DL.search(line):
                dl.append((m[1], int(m[2]), float(m[3]), float(m[4]), int(m[5])))
            elif m := UL.search(line):
                ul.append((m[1], int(m[2]), float(m[5]), float(m[3]), int(m[4])))
            elif m := PH.search(line):
                ph.append((int(m[1]), int(m[3])))
    out = {"ph_db": np.mean([p[0] for p in ph]), "rsrp_dbm": np.mean([p[1] for p in ph])} if ph else {}
    for name, rows in (("dl", dl), ("ul", ul)):
        if not rows:
            continue
        rounds = [int(x) for x in rows[-1][0].split("/")]
        out.update({f"{name}_tx": rounds[0], f"{name}_retx_share": sum(rounds[1:]) / max(rounds[0], 1),
                    f"{name}_errors": rows[-1][1], f"{name}_snr": np.mean([r[2] for r in rows]),
                    f"{name}_bler": np.mean([r[3] for r in rows]), f"{name}_mcs_max": max(r[4] for r in rows)})
    return out


def kpm_stats(path):
    m = pd.read_csv(path, usecols=["dir", "round", "tbs", "sdu_bytes", "lcids"])
    data = m.lcids.map(tm.has_drb)
    out = {"records": len(m), "kpm_retx_share": (m["round"] > 0).mean()}
    for d in ("UL", "DL"):
        sel = data & (m.dir == d) & (m["round"] == 0)
        out[f"{d.lower()}_data_kB"] = m.sdu_bytes[sel].sum() / 1e3
        out[f"{d.lower()}_tbs_mean"] = m.tbs[sel].mean() if sel.any() else np.nan
    return out


rows = []
for root in sys.argv[1:] or ["results_channel"]:
    for sj in sorted(Path(root).rglob("session.json")):
        s = json.loads(sj.read_text())
        channel = s.get("channel", "ideal")
        for run in sorted(p for p in sj.parent.iterdir() if (p / "mac_kpm.csv").exists()):
            r = {"channel": channel, "session": sj.parent.name, "run": run.name}
            if (run / "gnb.log.gz").exists():
                r.update(gnb_stats(run / "gnb.log.gz"))
            r.update(kpm_stats(run / "mac_kpm.csv"))
            rows.append(r)
if not rows:
    sys.exit("no runs with mac_kpm.csv below " + " ".join(sys.argv[1:]))
R = pd.DataFrame(rows)
pd.set_option("display.width", 220)
cols = [c for c in ["channel", "run", "ul_snr", "dl_snr", "ph_db", "rsrp_dbm", "dl_bler", "ul_bler", "dl_mcs_max", "ul_mcs_max",
                    "dl_retx_share", "ul_retx_share", "kpm_retx_share", "dl_tbs_mean", "ul_tbs_mean",
                    "dl_data_kB", "ul_data_kB"] if c in R]
print(R[cols].round(3).to_string(index=False))
print("\nper channel (mean over runs; dl_snr = PUCCH SNR at the gNB, ul_snr = PUSCH SNR):")
print(R.groupby("channel")[[c for c in cols if c not in ("channel", "run")]].mean().round(3).to_string())
