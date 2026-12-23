#!/usr/bin/env python3
"""
Record the gNB's MAC PDUs through the MAC-KPM service model (RAN function 3) and,
in deploy mode, detect LLM-agent traffic on them.

The gNB must be built with E3 (MAC-KPM SM included) and its E3Configuration
link/transport/encoding must match the options below.

Modes:
    dataset  record every PDU record to <out>/mac_kpm.csv (the default)
    deploy   also score the last --window of every RNTI every --stride seconds with a
             detector exported by agent_gaia/export_detector.py (--model), decisions
             to <out>/decisions.csv; --no-record keeps only the decisions

Usage:
    python examples/mac_kpm_recorder.py --out /tmp/mac_run1
    python examples/mac_kpm_recorder.py --out /tmp/mac_run1 --timed 60 --period-us 1000
    python examples/mac_kpm_recorder.py --mode deploy --model ../agent_gaia/models/xgb_mac_30 --out /tmp/mac_run1
"""

import argparse
import os
import sys
import threading
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

from mac_kpm import MacKpmDApp


def make_detector(args):
    """agent_gaia's OnlineDetector (mac_kpm_detector.py, which needs traffic_ml.py next to it)."""
    agent_gaia = Path(args.agent_gaia).resolve()
    if not (agent_gaia / "mac_kpm_detector.py").exists():
        sys.exit(f"[ERROR] no mac_kpm_detector.py in {agent_gaia} (--agent-gaia)")
    sys.path.insert(0, str(agent_gaia))
    from mac_kpm_detector import Detector, OnlineDetector
    det = Detector(args.model, threads=args.threads)
    return OnlineDetector(det, out_csv=Path(args.out) / "decisions.csv")


def main(args):
    detector = make_detector(args) if args.mode == "deploy" else None
    dapp = MacKpmDApp(out_dir=args.out, link=args.link, transport=args.transport, encoding_method=args.encoding,
                      record=not args.no_record, detector=detector, stride_s=args.stride)

    ok, setup_response = dapp.setup_connection()
    if not ok:
        raise RuntimeError("[ERROR] RAN refused Setup or a connection error happened")
    functions = {rf["ranFunctionIdentifier"]: rf for rf in setup_response["ranFunctionList"]}
    rf = functions.get(MacKpmDApp.RAN_FUNCTION_ID)
    if rf is None:
        dapp.stop()
        sys.exit(f"[ERROR] the gNB does not offer RAN function {MacKpmDApp.RAN_FUNCTION_ID} (MAC-KPM SM); "
                 f"available: {sorted(functions)}")
    print(f"[INFO] MAC-KPM SM: {dapp.decode_ran_function_data(rf.get('ranFunctionData'))}")

    dapp.send_subscription_request(periodicity=args.period_us or None)
    if not dapp.e3_interface.wait_for_subscription_result(MacKpmDApp.RAN_FUNCTION_ID, timeout=5.0):
        dapp.stop()
        sys.exit("[FATAL] the gNB did not accept the MAC-KPM subscription")
    if not args.no_record:
        print(f"[INFO] recording to {dapp.csv_path}", flush=True)
    if detector is not None:
        detector.started_at = time.time()
        m = detector.det.meta
        print(f"[INFO] deploying {m['model']} ({m['kind']}, {m['window_s']} s windows, threshold "
              f"{m['threshold']:.4f}) every {args.stride:g} s, decisions to {dapp.decisions_path}", flush=True)

    # ---- Optional timer -------------------------------------------------- #
    if args.timed:
        threading.Thread(target=lambda: (time.sleep(args.timed), dapp.stop_event.set()), daemon=True).start()

    # ---- Main loop ------------------------------------------------------- #
    dapp.control_loop()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--out", required=True, help="output directory (mac_kpm.csv, mac_kpm.json, decisions.csv)")
    parser.add_argument("--mode", default="dataset", choices=["dataset", "deploy"])
    parser.add_argument("--model", help="deploy: detector bundle (agent_gaia/export_detector.py --out)")
    parser.add_argument("--agent-gaia", default=os.environ.get(
        "AGENT_GAIA", str(Path(__file__).resolve().parent.parent.parent / "agent_gaia")),
        help="deploy: directory with mac_kpm_detector.py and traffic_ml.py (default: $AGENT_GAIA, ../agent_gaia)")
    parser.add_argument("--stride", type=float, default=1.0, help="deploy: one decision per RNTI every S seconds")
    parser.add_argument("--threads", type=int, default=1, help="deploy: CPU threads of the model")
    parser.add_argument("--no-record", action="store_true", help="deploy: do not write mac_kpm.csv")
    parser.add_argument("--link", default="zmq", choices=["zmq", "posix"])
    parser.add_argument("--transport", default="ipc", choices=["ipc", "tcp", "sctp"])
    parser.add_argument("--encoding", default="asn1", choices=["asn1", "json", "protobuf"],
                        help="must match E3Configuration.encoding of the gNB")
    parser.add_argument("--period-us", type=int, default=1000, choices=range(0, 1001), metavar="0..1000",
                        help="one indication every N microseconds, at most 1000 (0 = one per drain of the gNB ring)")
    parser.add_argument("--timed", type=int, default=0, help="stop after N seconds (0 = until Ctrl-C)")
    args = parser.parse_args()
    if args.mode == "deploy" and not args.model:
        parser.error("--mode deploy needs --model")
    if args.no_record and args.mode != "deploy":
        parser.error("--no-record only in deploy mode")
    main(args)
