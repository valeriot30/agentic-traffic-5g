#!/usr/bin/env python3
"""dApp for the OAI MAC-KPM service model (RAN function 3): records every UL/DL MAC PDU and,
in deploy mode, detects LLM-agent traffic on them.
"""

import csv
import json
import os
import threading
import time
from collections import deque
from pathlib import Path
from typing import override

import asn1tools

from dapp.dapp import DApp
from e3interface.e3_logging import dapp_logger

DEFS = Path(__file__).resolve().parent / "defs"
BSR_TYPES = {1: "short", 2: "short_trunc", 3: "long", 4: "long_trunc"}
HARQ_NONE = 255
PADDING_LCID = 63

CSV_COLUMNS = ["t", "dir", "rnti", "sfn", "slot", "harq", "round", "tbs", "payload", "padding", "sdu_bytes",
               "lcids", "bsr_type", "bsr_bytes", "phr", "parse_error", "batch_seq"]

# camelCase (ASN.1) -> snake_case (protobuf/JSON) field names of MACKPM-PduRecord
_ASN1_FIELDS = {"harqPid": "harq_pid", "harqRound": "harq_round", "sduBytes": "sdu_bytes",
                "lcidMaskLow": "lcid_mask_low", "lcidMaskHigh": "lcid_mask_high", "bsrType": "bsr_type",
                "bsrBytes": "bsr_bytes", "parseError": "parse_error"}


def record_to_row(r: dict, batch_seq: int) -> dict:
    """One decoded PDU record (snake_case keys) -> one CSV row."""
    mask = (r.get("lcid_mask_high", 0) << 32) | r.get("lcid_mask_low", 0)
    has_padding = mask >> PADDING_LCID & 1
    harq = r.get("harq_pid", HARQ_NONE)
    ts = r["timestamp"]
    return {
        "t": f"{ts // 1_000_000_000}.{ts % 1_000_000_000:09d}",  # exact ns, a float would round them
        "dir": "DL" if r.get("direction", 0) else "UL",
        "rnti": f"0x{r.get('rnti', 0):04x}",
        "sfn": r.get("sfn", 0),
        "slot": r.get("slot", 0),
        "harq": "" if harq == HARQ_NONE else harq,
        "round": r.get("harq_round", 0),
        "tbs": r.get("tbs", 0),
        "payload": r.get("payload", 0),
        # as Wireshark counts it: padding bytes after the 1-byte padding subheader
        "padding": r.get("tbs", 0) - r.get("payload", 0) - has_padding,
        "sdu_bytes": r.get("sdu_bytes", 0),
        "lcids": ",".join(f"0x{i:02x}" for i in range(64) if mask >> i & 1),
        "bsr_type": BSR_TYPES.get(r.get("bsr_type"), ""),
        "bsr_bytes": r.get("bsr_bytes", ""),
        "phr": r.get("phr", ""),
        "parse_error": int(bool(r.get("parse_error", False))),
        "batch_seq": batch_seq,
    }


class MacKpmDApp(DApp):
    DAPP_NAME = "MacKpmRecorder"
    DAPP_VERSION = "1.0.0"
    VENDOR = "agents-traffic"
    E3AP_PROTOCOL_VERSION = "1.0.0"

    RAN_FUNCTION_ID = 3
    TELEMETRY_ID = [1]
    CONTROL_ID = []

    # deploy mode: decisions are taken on records up to this long ago, so that the indications
    # of the last instants (period <= 1 ms, plus the gNB ring drain) have arrived
    DEPLOY_LAG_S = 0.05

    def __init__(self, out_dir, link: str = "zmq", transport: str = "ipc", encoding_method: str = "asn1",
                 record: bool = True, detector=None, stride_s: float = 1.0, **kwargs):
        super().__init__(dapp_name=self.DAPP_NAME, dapp_version=self.DAPP_VERSION, vendor=self.VENDOR,
                         e3ap_protocol_version=self.E3AP_PROTOCOL_VERSION, link=link, transport=transport,
                         encoding_method=encoding_method, **kwargs)
        assert record or detector is not None, "nothing to do: record=False and no detector"
        self._init_decoder()
        self.out_dir = Path(out_dir)
        self.out_dir.mkdir(parents=True, exist_ok=True)
        self.csv_path = self.out_dir / "mac_kpm.csv"
        self._file = self._writer = None
        if record:
            new_file = not self.csv_path.exists() or self.csv_path.stat().st_size == 0
            self._file = self.csv_path.open("a", newline="")
            self._writer = csv.DictWriter(self._file, CSV_COLUMNS)
            if new_file:
                self._writer.writeheader()
        self.detector, self.stride_s = detector, stride_s
        self.decisions_path = self.out_dir / "decisions.csv"
        self._next_tick = time.time() + stride_s
        self.decisions = self.agent_decisions = 0
        self.latency_ms = deque(maxlen=100_000)
        self._lock = threading.Lock()
        self.records = self.batches = self.missed_batches = self.bad = self.ring_dropped = 0
        self._last_seq = None
        self._last_report = self._last_flush = time.time()
        (self.out_dir / "mac_kpm.json").write_text(json.dumps({
            "csv": self.csv_path.name if record else None, "columns": CSV_COLUMNS, "encoding": encoding_method,
            "link": link, "transport": transport, "started": time.time(),
            "mode": "deploy" if detector is not None else "dataset",
            "detector": None if detector is None else {"bundle": str(detector.det.bundle), "stride_s": stride_s,
                                                       "decisions": self.decisions_path.name, **detector.det.meta},
        }, indent=1))

    # ---- MAC-KPM SM decoding --------------------------------------------- #

    def _init_decoder(self):
        match self.encoding_method:
            case "asn1":
                self._asn1 = asn1tools.compile_files(str(DEFS / "e3sm_mac_kpm.asn"), codec="per")
            case "protobuf":
                from .defs import e3sm_mac_kpm_pb2
                self._pb2 = e3sm_mac_kpm_pb2
            case "json":
                pass
            case _:
                raise ValueError(f"Unsupported encoding method: {self.encoding_method}")

    def decode_indication(self, data: bytes) -> tuple[int, int, list[dict]]:
        """protocolData -> (batch_seq, dropped_total, records with snake_case keys)."""
        data = bytes(data)
        if self.encoding_method == "asn1":
            msg = self._asn1.decode("MACKPM-Indication", data)
            records = [{_ASN1_FIELDS.get(k, k): v for k, v in r.items()} for r in msg["records"]]
            return msg["batchSeq"], msg["droppedTotal"], records
        if self.encoding_method == "protobuf":
            msg = self._pb2.MACKPMIndication()
            msg.ParseFromString(data)
            records = [{f.name: v for f, v in r.ListFields()} for r in msg.records]
            return msg.batch_seq, msg.dropped_total, records
        msg = json.loads(data)
        return msg["batch_seq"], msg["dropped_total"], msg["records"]

    @override
    def _decode_ran_function_data(self, data_bytes: bytes) -> dict | None:
        if self.encoding_method == "asn1":
            return self._asn1.decode("MACKPM-RanFunctionData", data_bytes)
        if self.encoding_method == "protobuf":
            msg = self._pb2.MACKPMRanFunctionData()
            msg.ParseFromString(data_bytes)
            return {f.name: v for f, v in msg.ListFields()}
        return json.loads(data_bytes)

    # ---- E3AP callbacks -------------------------------------------------- #

    @override
    def _handle_indication(self, dapp_identifier, ran_function_id, data):
        if ran_function_id != self.RAN_FUNCTION_ID:
            return
        try:
            seq, dropped, records = self.decode_indication(data)
        except Exception:
            self.bad += 1
            dapp_logger.exception("[MAC-KPM] undecodable indication")
            return
        if self.detector is not None:
            self.detector.add(records)          # its own lock: the control loop scores meanwhile
        with self._lock:
            if self._writer is not None:
                if self._file.closed:
                    return
                self._writer.writerows(record_to_row(r, seq) for r in records)
            self.records += len(records)
            self.batches += 1
            if self._last_seq is not None and seq > self._last_seq + 1:
                self.missed_batches += seq - self._last_seq - 1
            self._last_seq = seq
            self.ring_dropped = dropped

    @override
    def _handle_xapp_control(self, dapp_identifier: int, data: bytes, sequence_id: int = 0):
        pass  # telemetry-only SM

    # ---- DApp lifecycle -------------------------------------------------- #

    def stats(self) -> str:
        s = (f"{self.records} PDU records in {self.batches} indications, missed indications "
             f"{self.missed_batches}, gNB ring drops {self.ring_dropped}, undecodable {self.bad}")
        if self.detector is not None and self.latency_ms:
            lat = sorted(self.latency_ms)
            s += (f"; {self.decisions} decisions, {self.agent_decisions} agent, latency median "
                  f"{lat[len(lat) // 2]:.1f} ms, max {lat[-1]:.1f} ms")
        return s

    def _deploy_tick(self):
        rows = self.detector.tick(time.time() - self.DEPLOY_LAG_S)
        for r in rows:
            self.decisions += 1
            self.agent_decisions += r["agent"]
            self.latency_ms.append(r["latency_ms"])
            print(f"[DETECT] rnti {r['rnti']} {'AGENT' if r['agent'] else 'other'} score {r['score']:.3f}"
                  f"{' (low activity)' if r['low'] else ''}, {r['data_kB']:.1f} kB in {r['records']} records, "
                  f"{r['latency_ms']:.1f} ms", flush=True)

    @override
    def _control_loop(self):
        now = time.time()
        wake = min(self._last_flush + 1, self._next_tick) if self.detector is not None else self._last_flush + 1
        time.sleep(max(0.0, wake - now))
        if self.detector is not None and time.time() >= self._next_tick:
            while self._next_tick <= time.time():   # a tick that took longer than a stride skips the missed ones
                self._next_tick += self.stride_s
            self._deploy_tick()
        if time.time() - self._last_flush >= 1:
            self._last_flush = time.time()
            with self._lock:
                if self._file is not None and not self._file.closed:
                    self._file.flush()
                    os.fsync(self._file.fileno())
            if self.detector is not None:
                self.detector.flush()
        if time.time() - self._last_report >= 10:
            self._last_report = time.time()
            print(f"[MAC-KPM] {self.stats()}", flush=True)

    @override
    def _stop(self):
        with self._lock:
            if self._file is not None:
                self._file.close()
        if self.detector is not None:
            self.detector.close()
        dapp_logger.info(f"[MAC-KPM] stopped: {self.stats()}")
        print(f"[MAC-KPM] {self.stats()} -> {self.csv_path if self._file is not None else self.decisions_path}",
              flush=True)
