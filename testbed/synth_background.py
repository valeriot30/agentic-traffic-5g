"""Synthetic background traffic, one pcap per staged trace, for start.sh --background-dir.
"""

import argparse
import json
import struct
import zlib
from pathlib import Path

import numpy as np

AGENT_UL_KBPS = 2.0                 # mean UL rate of the agent runs (median over runs, first 120 s)
MTU = 1400                          # largest IP packet generated (start.sh caps at UE_MTU = 1440 anyway)
ACK = 52                            # IP length of a pure ACK
CLIENT, SERVER = "10.200.0.2", "203.0.113.{}"   # placeholders: replay.py keeps only sizes, times, flows


def schedule(rng, a):
    """(t, up, ip_len, flow) rows of one background trace, t in s from 0, sorted."""
    mean_gap = burst_ul_kb(a) / (a.rho * AGENT_UL_KBPS)          # s: bursts per s = UL rate / UL kB per burst
    xm = pareto_scale(mean_gap, a.alpha, a.max_gap)              # Pareto scale whose capped mean is mean_gap
    rows = [(0.0, True, 80, 0)]                                  # t = 0 anchor: replay.py starts at the first packet
    t, n = rng.uniform(0, mean_gap), 0
    while t < a.duration:
        flow = int(rng.integers(a.flows))
        ul = min(rng.lognormal(np.log(a.ul_med * 1e3), a.ul_sigma), a.max_burst_kb * 1e3)
        dl = min(rng.lognormal(np.log(a.ul_med * a.dl_ratio * 1e3), a.dl_sigma), a.max_burst_kb * 1e3)
        rows += packets(t, ul, True, flow, a.pkt_gap)
        t_dl = t + a.rtt + rng.exponential(a.think)              # server time before the response
        rows += packets(t_dl, dl, False, flow, a.pkt_gap)
        n += 1
        t += min(xm * (1 + rng.pareto(a.alpha)), a.max_gap)      # Pareto (Lomax + xm), capped
    rows = [r for r in rows if r[0] < a.duration]
    rows.sort(key=lambda r: r[0])
    return rows, n


def burst_ul_kb(a):
    """Expected UL kB of one burst: the request plus the ACKs of the response (as counted at the RAN)."""
    req = a.ul_med * np.exp(a.ul_sigma ** 2 / 2)
    resp = a.ul_med * a.dl_ratio * np.exp(a.dl_sigma ** 2 / 2)
    return req + ACK / 1e3 * (resp * 1e3 / MTU / 2 + 1)


def pareto_scale(mean, alpha, cap):
    """xm such that E[min(X, cap)] = mean for X Pareto(xm, alpha): alpha xm/(alpha-1) - xm^alpha cap^(1-alpha)/(alpha-1)."""
    f = lambda xm: alpha * xm / (alpha - 1) - xm ** alpha * cap ** (1 - alpha) / (alpha - 1) - mean
    lo, hi = 1e-6, min(cap, mean * (alpha - 1) / alpha * 2)
    for _ in range(100):
        mid = (lo + hi) / 2
        lo, hi = (mid, hi) if f(mid) < 0 else (lo, mid)
    return (lo + hi) / 2


def packets(t, size, up, flow, gap):
    """size bytes as MTU packets every gap s, plus an ACK the other way every second data packet."""
    out, k = [], int(np.ceil(size / MTU))
    for j in range(k):
        out.append((t + j * gap, up, int(max(ACK, min(MTU, size - j * MTU))), flow))
        if j % 2 == 1 or j == k - 1:
            out.append((t + j * gap + 0.001, not up, ACK, flow))
    return out


def write_pcap(path, rows):
    """Classic pcap, LINKTYPE_RAW (101), IPv4 + UDP headers only (caplen 28, orig len = IP length)."""
    ip_c = bytes(map(int, CLIENT.split(".")))
    with open(path, "wb") as f:
        f.write(struct.pack("<IHHiIII", 0xA1B2C3D4, 2, 4, 0, 0, 65535, 101))
        for t, up, ln, flow in rows:
            ip_s = bytes(map(int, SERVER.format(10 + flow).split(".")))
            lport, rport = 40000 + flow, 443
            src, dst, sp, dp = (ip_c, ip_s, lport, rport) if up else (ip_s, ip_c, rport, lport)
            ip = struct.pack("!BBHHHBBH4s4s", 0x45, 0, ln, 0, 0, 64, 17, 0, src, dst)
            udp = struct.pack("!HHHH", sp, dp, ln - 20, 0)
            sec = int(t)
            f.write(struct.pack("<IIII", sec, int(round((t - sec) * 1e6)), 28, ln) + ip + udp)


def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--stage", type=Path, required=True, help="staged traces (stage_channel_subset.py): one dir each")
    p.add_argument("--out", type=Path, required=True)
    p.add_argument("--rho", type=float, required=True, help="background UL rate / agent UL rate (2.0 kB/s)")
    p.add_argument("--seed", type=int, default=0, help="level seed, combined with each trace name")
    p.add_argument("--duration", type=float, default=140, help="s: max-duration 120 + lead + tail")
    p.add_argument("--alpha", type=float, default=1.5, help="Pareto shape of the gaps (1 < alpha; 1.5: heavy tail)")
    p.add_argument("--max-gap", type=float, default=30, help="s, cap of a gap")
    p.add_argument("--ul-med", type=float, default=1.5, help="kB, median UL request")
    p.add_argument("--ul-sigma", type=float, default=1.0)
    p.add_argument("--dl-ratio", type=float, default=4.0, help="median DL response / median UL request")
    p.add_argument("--dl-sigma", type=float, default=1.2)
    p.add_argument("--max-burst-kb", type=float, default=500, help="kB, cap of one request/response")
    p.add_argument("--flows", type=int, default=4, help="background apps (one UDP flow each)")
    p.add_argument("--rtt", type=float, default=0.05, help="s before the response")
    p.add_argument("--think", type=float, default=0.1, help="s, mean extra server time (exponential)")
    p.add_argument("--pkt-gap", type=float, default=0.002, help="s between the packets of a burst")
    a = p.parse_args()
    assert a.alpha > 1 and a.rho > 0
    traces = sorted(d.name for d in a.stage.iterdir() if d.is_dir() and (d / "label.csv").exists())
    if not traces:
        raise SystemExit(f"no staged traces (dirs with label.csv) in {a.stage}")
    if a.out.resolve().is_relative_to(a.stage.resolve()):
        raise SystemExit("--out must be outside --stage: start.sh would replay the background pcaps as traces")
    a.out.mkdir(parents=True, exist_ok=True)
    summary = ["trace,seed,bursts,ul_kB,dl_kB,ul_kBps,dl_kBps"]
    for name in traces:
        seed = zlib.crc32(f"{a.seed}:{name}".encode())
        rows, n = schedule(np.random.default_rng(seed), a)
        write_pcap(a.out / f"{name}.pcap", rows)
        ul = sum(r[2] for r in rows if r[1]) / 1e3
        dl = sum(r[2] for r in rows if not r[1]) / 1e3
        summary.append(f"{name},{seed},{n},{ul:.1f},{dl:.1f},{ul / a.duration:.2f},{dl / a.duration:.2f}")
    (a.out / "summary.csv").write_text("\n".join(summary) + "\n")
    (a.out / "params.json").write_text(json.dumps({**{k: (str(v) if isinstance(v, Path) else v)
                                                     for k, v in vars(a).items()},
                                                  "agent_ul_kBps": AGENT_UL_KBPS, "traces": len(traces)}, indent=1))
    rates = np.array([[float(x) for x in l.split(",")[5:7]] for l in summary[1:]])
    print(f"{len(traces)} backgrounds in {a.out}: rho {a.rho}, target UL {a.rho * AGENT_UL_KBPS:.2f} kB/s; "
          f"UL kB/s mean {rates[:, 0].mean():.2f}, median {np.median(rates[:, 0]):.2f} [p10 {np.quantile(rates[:, 0], .1):.2f}, "
          f"p90 {np.quantile(rates[:, 0], .9):.2f}], DL kB/s median {np.median(rates[:, 1]):.2f}")


if __name__ == "__main__":
    main()
