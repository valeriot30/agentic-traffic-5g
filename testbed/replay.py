"""Replay the traffic of a pcap through the RAN: UL from the UE, DL from the data network.

Only sizes and timing are replayed, between a client in the UE namespace and a server in the data network.

  abs       UDP, packet by packet at the original times, same IP length (used for the dataset)
  reactive  TCP, burst by burst: each burst waits for the previous one of its flow to be received

    python3 replay.py server                                   # in the data network
    python3 replay.py client trace.pcap --server 192.168.70.135 [--mode reactive] [--log out.jsonl]
    sudo ip netns exec ue1 python3 replay.py client ...        # UE namespace: oaitun_ue1 is the only route
    sudo python3 replay.py client ... --iface oaitun_ue1       # oaitun_ue1 in the host namespace
    python3 replay.py show trace.pcap                          # flows/bursts that would be replayed

A MIRAGE JSON capture can be given in place of the pcap.
"""

import argparse
import json
import os
import signal
import socket
import struct
import subprocess
import sys
import threading
import time
from collections import Counter, defaultdict

CTRL_PORT, TCP_PORT, UDP_PORT = 5300, 5301, 5302
IP_UDP_HDR = 28
HDR = struct.Struct("!IIQ")  # flow, packet index, send time [ns]: payload header of abs datagrams


# ---------------------------------------------------------------- pcap -> schedule
# link types of classic pcap files the fast reader understands -> offset of the IP header
_LINK_ETHERNET, _LINK_SLL, _LINK_SLL2, _LINK_RAW = 1, 113, 276, (101, 12, 228)


def _pcap_rows_fast(path, max_t=None):
    """IPv4 TCP/UDP header fields from a classic pcap, without dissecting payloads. Stops after
    max_t seconds from the first packet. None if the file is not a classic pcap it can read."""
    with open(path, "rb") as f:
        head = f.read(24)
        if len(head) < 24:
            return None
        magic = head[:4]
        endian = {b"\xd4\xc3\xb2\xa1": "<", b"\xa1\xb2\xc3\xd4": ">",
                  b"\x4d\x3c\xb2\xa1": "<", b"\xa1\xb2\x3c\x4d": ">"}.get(magic)
        if endian is None:
            return None
        tdiv = 1e9 if magic in (b"\x4d\x3c\xb2\xa1", b"\xa1\xb2\x3c\x4d") else 1e6
        link = struct.unpack(endian + "I", head[20:24])[0] & 0x0FFFFFFF
        if link not in (_LINK_ETHERNET, _LINK_SLL, _LINK_SLL2) + _LINK_RAW:
            return None
        rec = struct.Struct(endian + "IIII")
        rows, t_first = [], None
        while True:
            h = f.read(16)
            if len(h) < 16:
                break
            sec, frac, caplen, _ = rec.unpack(h)
            data = f.read(caplen)
            t = sec + frac / tdiv
            if t_first is None:
                t_first = t
            if max_t is not None and t - t_first > max_t:
                break
            if link == _LINK_ETHERNET:
                off, etype = 14, data[12:14]
                while etype in (b"\x81\x00", b"\x88\xa8") and len(data) >= off + 4:
                    etype, off = data[off + 2:off + 4], off + 4
                if etype != b"\x08\x00":
                    continue
            elif link == _LINK_SLL:
                if data[14:16] != b"\x08\x00":
                    continue
                off = 16
            elif link == _LINK_SLL2:
                if data[0:2] != b"\x08\x00":
                    continue
                off = 20
            else:
                off = 0
            ip = data[off:]
            if len(ip) < 20 or ip[0] >> 4 != 4:
                continue
            ihl, proto = (ip[0] & 0x0F) * 4, ip[9]
            if proto not in (6, 17) or struct.unpack("!H", ip[6:8])[0] & 0x1FFF:
                continue
            iplen = struct.unpack("!H", ip[2:4])[0]
            l4 = ip[ihl:]
            if len(l4) < 4:
                continue
            sport, dport = struct.unpack("!HH", l4[:4])
            if proto == 6:
                payload = iplen - ihl - ((l4[12] >> 4) * 4 if len(l4) > 12 else 20)
            else:
                payload = iplen - IP_UDP_HDR
            rows.append({"t": t, "src": socket.inet_ntoa(ip[12:16]), "dst": socket.inet_ntoa(ip[16:20]),
                         "proto": "tcp" if proto == 6 else "udp", "sport": sport, "dport": dport,
                         "len": iplen, "payload": payload})
        return rows


def _pcap_rows_tshark(path, max_t=None):
    fields = ["frame.time_epoch", "ip.src", "ip.dst", "ip.proto", "ip.len", "tcp.srcport", "tcp.dstport",
              "udp.srcport", "udp.dstport", "tcp.len"]
    display = "ip and (tcp or udp)" + (f" and frame.time_relative <= {max_t}" if max_t else "")
    cmd = ["tshark", "-r", path, "-T", "fields", "-E", "occurrence=f", "-Y", display]
    for f in fields:
        cmd += ["-e", f]
    rows = []
    for line in subprocess.run(cmd, capture_output=True, text=True, check=True).stdout.splitlines():
        t, src, dst, proto, iplen, tsp, tdp, usp, udp_, tlen = (line.split("\t") + [""] * 10)[:10]
        rows.append({"t": float(t), "src": src, "dst": dst, "proto": "tcp" if proto == "6" else "udp",
                     "sport": int(tsp or usp or 0), "dport": int(tdp or udp_ or 0), "len": int(iplen),
                     "payload": int(tlen) if tlen else int(iplen) - IP_UDP_HDR})
    return rows


def _mirage_rows(path, max_t=None):
    """IPv4 TCP/UDP packets of a MIRAGE JSON capture (e.g. MIRAGE-GenAI-2025): one biflow per key
    "src,sport,dst,dport,proto" (src = the device), per-packet fields in packet_data, packet_dir
    0 = upstream. Every packet of the capture is there, pure ACKs included, as in the pcap."""
    with open(path) as f:
        biflows = json.load(f)
    rows = []
    for key, bf in biflows.items():
        src, sport, dst, dport, proto = key.split(",")
        if proto not in ("6", "17") or ":" in src:
            continue
        p = bf["packet_data"]
        for t, d, iplen, payload in zip(p["timestamp"], p["packet_dir"], p["IP_packet_bytes"], p["L4_payload_bytes"]):
            up = d == 0
            rows.append({"t": t, "src": src if up else dst, "dst": dst if up else src,
                         "proto": "tcp" if proto == "6" else "udp", "sport": int(sport if up else dport),
                         "dport": int(dport if up else sport), "len": iplen, "payload": payload})
    rows.sort(key=lambda r: r["t"])
    if max_t is not None and rows:
        rows = [r for r in rows if r["t"] - rows[0]["t"] <= max_t]
    return rows


def read_pcap(path, client_ip=None, max_t=None):
    """(client_ip, flow names, packets) of the IPv4 TCP/UDP traffic of a pcap, or of a MIRAGE JSON
    capture (.json). max_t stops reading max_t seconds after the first packet (the replay never
    needs more than --duration)."""
    if path.lower().endswith(".json"):
        rows = _mirage_rows(path, max_t)
    else:
        rows = _pcap_rows_fast(path, max_t)
        if rows is None:
            rows = _pcap_rows_tshark(path, max_t)
    if not rows:
        sys.exit(f"no TCP/UDP packets in {path}")
    # the client is the address that appears in most packets
    client_ip = client_ip or Counter([r["src"] for r in rows] + [r["dst"] for r in rows]).most_common(1)[0][0]
    t0, flows, packets = rows[0]["t"], {}, []
    for r in rows:
        up = r["src"] == client_ip
        if not up and r["dst"] != client_ip:
            continue
        remote, rport, lport = (r["dst"], r["dport"], r["sport"]) if up else (r["src"], r["sport"], r["dport"])
        key = (r["proto"], remote, rport, lport)
        fid = flows.setdefault(key, len(flows))
        packets.append({"t": r["t"] - t0, "flow": fid, "up": up, "len": r["len"], "payload": r["payload"]})
    names = {fid: f"{p}:{lport}->{remote}:{rport}" for (p, remote, rport, lport), fid in flows.items()}
    return client_ip, names, packets


def load_schedule(pcap, client_ip=None, duration=0, speed=1.0, max_ip_len=0):
    """read_pcap + the client's options: (client_ip, flow names, packets, packets clamped)."""
    client_ip, names, packets = read_pcap(pcap, client_ip, max_t=duration or None)
    if duration:
        packets = [p for p in packets if p["t"] <= duration]
    clamped = 0
    for p in packets:
        p["t"] /= speed
        if max_ip_len and p["len"] > max_ip_len:  # abs: avoid IP fragmentation on the UE tun
            p["len"], clamped = max_ip_len, clamped + 1
    return client_ip, names, packets, clamped


def bursts(packets):
    """Per flow, maximal runs of same-direction packets with payload (pure ACKs dropped)."""
    out = defaultdict(list)
    for p in packets:
        if p["payload"] <= 0:
            continue
        b = out[p["flow"]]
        if b and b[-1]["up"] == p["up"]:
            b[-1]["chunks"].append([round(p["t"] - b[-1]["t"], 6), p["payload"]])
            b[-1]["end"] = p["t"]
        else:
            b.append({"up": p["up"], "t": p["t"], "end": p["t"], "chunks": [[0.0, p["payload"]]]})
    for b in out.values():
        for i, x in enumerate(b):
            x["bytes"] = sum(n for _, n in x["chunks"])
            x["think"] = 0.0 if i == 0 else max(0.0, x["t"] - b[i - 1]["end"])
    return dict(out)


# ---------------------------------------------------------------- helpers
def send_json(sock, obj):
    data = json.dumps(obj).encode()
    sock.sendall(struct.pack("!I", len(data)) + data)


def recv_exact(sock, n):
    buf = bytearray()
    while len(buf) < n:
        chunk = sock.recv(n - len(buf))
        if not chunk:
            raise ConnectionError("peer closed")
        buf += chunk
    return bytes(buf)


def recv_json(sock):
    return json.loads(recv_exact(sock, struct.unpack("!I", recv_exact(sock, 4))[0]))


IFACE = None  # client: --iface binds every socket to this interface (SO_BINDTODEVICE, needs root)


def bound(sock):
    if IFACE:
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_BINDTODEVICE, IFACE.encode())
    return sock


def connect(addr):
    s = bound(socket.socket(socket.AF_INET, socket.SOCK_STREAM))
    s.settimeout(30)
    s.connect(addr)
    s.settimeout(None)
    return s


def sleep_until(t):
    dt = t - time.time()
    if dt > 0:
        time.sleep(dt)


class Log:
    def __init__(self):
        self.events, self.lock = [], threading.Lock()

    def add(self, **e):
        with self.lock:
            self.events.append({"time": time.time(), **e})


def play_flow_tcp(sock, flow_bursts, local_up, log, flow):
    """Reactive TCP replay of one flow; both ends run the same code on their own direction."""
    for i, b in enumerate(flow_bursts):
        if b["up"] == local_up:
            time.sleep(b["think"])
            t = time.time()
            log.add(event="burst_start", flow=flow, burst=i, up=b["up"], bytes=b["bytes"])
            for off, n in b["chunks"]:
                sleep_until(t + off)
                sock.sendall(b"\0" * n)
        else:
            recv_exact(sock, b["bytes"])
            log.add(event="burst_received", flow=flow, burst=i, up=b["up"], bytes=b["bytes"])


def peer_closed(conn):
    """True once the other end closed the control connection (pending data is left unread)."""
    try:
        return conn.recv(1, socket.MSG_PEEK | socket.MSG_DONTWAIT) == b""
    except BlockingIOError:
        return False
    except OSError:
        return True


def play_udp(sock_for, addr_for, packets, local_up, start, log, abort=None):
    """Abs UDP replay: send the local direction's packets at start + t. abort() is polled every
    0.2 s at most; when it returns True the replay stops with ConnectionError."""
    for i, p in enumerate(packets):
        if p["up"] != local_up:
            continue
        if abort is None:
            sleep_until(start + p["t"])
        else:
            while (left := start + p["t"] - time.time()) > 0:
                if abort():
                    raise ConnectionError("client gone: replay aborted")
                time.sleep(min(0.2, left))
        size = max(HDR.size, p["len"] - IP_UDP_HDR)
        payload = HDR.pack(p["flow"], i, time.time_ns()) + b"\0" * (size - HDR.size)
        addr = addr_for(p["flow"])
        if addr is not None:
            sock_for(p["flow"]).sendto(payload, addr)
    log.add(event="udp_sent_all", up=local_up)


def udp_receiver(sock, stop, log, up, on_packet=None):
    sock.settimeout(0.2)
    n = nbytes = 0
    while not stop.is_set():
        try:
            data, addr = sock.recvfrom(65535)
        except socket.timeout:
            continue
        except OSError:
            break
        if on_packet and on_packet(data, addr):
            continue
        n, nbytes = n + 1, nbytes + len(data)
    log.add(event="udp_received", up=up, packets=n, bytes=nbytes)


# ---------------------------------------------------------------- server (data network)
def server(args):
    # no reuse_port: a second (stale) server must fail to bind, not silently share the ports
    tcp = socket.create_server(("0.0.0.0", TCP_PORT))
    udp = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    udp.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    udp.bind(("0.0.0.0", UDP_PORT))
    ctrl = socket.create_server(("0.0.0.0", CTRL_PORT))
    print(f"replay server: control {CTRL_PORT}/tcp, data {TCP_PORT}/tcp {UDP_PORT}/udp", flush=True)
    while True:
        conn, peer = ctrl.accept()
        try:
            serve_session(conn, tcp, udp)
        except Exception as e:
            print(f"session from {peer} failed: {e}", flush=True)
        finally:
            conn.close()


def serve_session(conn, tcp, udp):
    job, log = recv_json(conn), Log()
    if "pcap" in job:  # schedule by reference: same host, read the trace here instead of over the RAN
        _, _, packets, _ = load_schedule(job["pcap"], job["client_ip"], job["duration"], job["speed"], job["max_ip_len"])
        if len(packets) != job["n_packets"]:
            raise ValueError(f"{job['pcap']}: {len(packets)} packets here, {job['n_packets']} at the client")
        if job["mode"] == "reactive":
            job["bursts"] = bursts(packets)
        else:
            job["packets"], job["flows"] = packets, sorted({p["flow"] for p in packets})
    print(f"session: mode={job['mode']} flows={len(job.get('bursts') or job.get('flows', []))}", flush=True)
    if job["mode"] == "reactive":
        flow_bursts = {int(k): v for k, v in job["bursts"].items()}
        send_json(conn, {"ready": True})
        threads = []
        for _ in flow_bursts:
            s, _ = tcp.accept()
            s.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
            flow = struct.unpack("!I", recv_exact(s, 4))[0]
            th = threading.Thread(target=lambda s=s, f=flow: (play_flow_tcp(s, flow_bursts[f], False, log, f), s.close()))
            th.start()
            threads.append(th)
        for th in threads:
            th.join()
    else:
        packets, addrs, stop = job["packets"], {}, threading.Event()
        send_json(conn, {"ready": True})

        def learn(data, addr):  # hello datagrams map each flow to the client's (NATed) address
            if data[:5] == b"HELLO":
                addrs[struct.unpack("!I", data[5:9])[0]] = addr
                return True
            return False

        rx = threading.Thread(target=udp_receiver, args=(udp, stop, log, True, learn))
        rx.start()
        try:
            start = recv_json(conn)["start"]
            # stop as soon as the client dies, or its DL would spill into the next session
            play_udp(lambda f: udp, addrs.get, packets, False, start, log, abort=lambda: peer_closed(conn))
            recv_json(conn)
        finally:
            stop.set()
            rx.join()
    send_json(conn, {"events": log.events})


# ---------------------------------------------------------------- client (UE)
def stage(msg):
    print(f"[replay {time.strftime('%H:%M:%S')}] {msg}", flush=True)


def client(args):
    """Run the replay; on any failure (also SIGTERM from `timeout`) still write --log, with the error."""
    def on_sigterm(signum, frame):
        # ignore further SIGTERMs relayed by the sudo / ip netns wrappers, or the --log would be lost
        signal.signal(signal.SIGTERM, signal.SIG_IGN)
        raise TimeoutError("terminated by SIGTERM (e.g. the timeout around the client)")

    signal.signal(signal.SIGTERM, on_sigterm)
    state = {"log": Log(), "t_begin": None, "client_ip": None, "names": {}, "clamped": 0}
    try:
        _client(args, state)
    except BaseException as e:
        stage(f"FAILED: {e!r}")
        if args.log:
            with open(args.log, "w") as f:
                f.write(json.dumps({"pcap": args.pcap, "mode": args.mode, "client_ip": state["client_ip"],
                                    "duration": args.duration, "flows": state["names"], "t_begin": state["t_begin"],
                                    "error": repr(e)}) + "\n")
                for e_ in state["log"].events:
                    f.write(json.dumps({**e_, "side": "ue"}) + "\n")
        raise


def _client(args, state):
    stage(f"reading {args.pcap}")
    client_ip, names, packets, clamped = load_schedule(args.pcap, args.client_ip, args.duration, args.speed, args.max_ip_len)
    state.update(client_ip=client_ip, names=names, clamped=clamped)
    # send the pcap path, not the schedule, which would cross the RAN and show up in the capture
    ref = {"pcap": os.path.abspath(args.pcap), "client_ip": client_ip, "duration": args.duration,
           "speed": args.speed, "max_ip_len": args.max_ip_len, "n_packets": len(packets)}
    stage(f"{len(packets)} packets, {len(names)} flows, {packets[-1]['t']:.1f} s, client {client_ip}, {clamped} clamped")
    log = state["log"]
    global IFACE
    IFACE = args.iface
    stage(f"connecting to {args.server}:{CTRL_PORT}")
    ctrl = connect((args.server, CTRL_PORT))
    t_begin = state["t_begin"] = time.time()
    stage("connected, sending the schedule" + (" inline" if args.inline_schedule else " by reference"))
    if args.mode == "reactive":
        fb = bursts(packets)
        send_json(ctrl, {"mode": "reactive", "bursts": fb} if args.inline_schedule else {"mode": "reactive", **ref})
        recv_json(ctrl)
        start, threads = time.time() + 0.5, []

        def run(flow, b):
            sleep_until(start + b[0]["t"])
            s = connect((args.server, TCP_PORT))
            s.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
            s.sendall(struct.pack("!I", flow))
            log.add(event="flow_start", flow=flow, name=names[flow])
            play_flow_tcp(s, b, True, log, flow)
            s.close()

        for flow, b in fb.items():
            threads.append(threading.Thread(target=run, args=(flow, b), daemon=True))
            threads[-1].start()
        for th in threads:
            th.join()
    else:
        flows = sorted({p["flow"] for p in packets})
        socks = {}
        for f in flows:
            socks[f] = bound(socket.socket(socket.AF_INET, socket.SOCK_DGRAM))
            socks[f].bind(("0.0.0.0", 0))
        send_json(ctrl, {"mode": "abs", "flows": flows, "packets": packets} if args.inline_schedule else {"mode": "abs", **ref})
        recv_json(ctrl)
        stage("server ready, sending hellos")
        for f in flows:
            for _ in range(3):
                socks[f].sendto(b"HELLO" + struct.pack("!I", f), (args.server, UDP_PORT))
        time.sleep(0.5)
        start, stop = time.time() + 0.5, threading.Event()
        send_json(ctrl, {"start": start})
        stage("replaying")
        # daemon: a failed replay (exception, SIGTERM) must still let the process exit
        rx = [threading.Thread(target=udp_receiver, args=(s, stop, log, False), daemon=True) for s in socks.values()]
        for th in rx:
            th.start()
        server_addr = (args.server, UDP_PORT)
        play_udp(socks.get, lambda f: server_addr, packets, True, start, log)
        sleep_until(start + packets[-1]["t"] + args.tail)
        stop.set()
        for th in rx:
            th.join()
        send_json(ctrl, {"done": True})
    stage("replay done, collecting the server's counters")
    server_events = recv_json(ctrl)["events"]
    ctrl.close()

    ul = sum(p["len"] for p in packets if p["up"])
    dl = sum(p["len"] for p in packets if not p["up"])
    print(f"{args.pcap}: client {client_ip}, {len(names)} flows, {len(packets)} packets "
          f"(UL {ul} B, DL {dl} B, {packets[-1]['t']:.1f} s), replayed in {time.time() - t_begin:.1f} s ({args.mode})"
          + (f", {clamped} packets clamped to {args.max_ip_len} B" if clamped else ""))
    if args.log:
        with open(args.log, "w") as f:
            f.write(json.dumps({"pcap": args.pcap, "mode": args.mode, "speed": args.speed, "client_ip": client_ip,
                                "duration": args.duration, "max_ip_len": args.max_ip_len, "clamped": clamped,
                                "flows": names, "t_begin": t_begin}) + "\n")
            for e in sorted([{**e, "side": "ue"} for e in log.events] +
                            [{**e, "side": "dn"} for e in server_events], key=lambda e: e["time"]):
                f.write(json.dumps(e) + "\n")


def show(args):
    client_ip, names, packets = read_pcap(args.pcap, args.client_ip)
    fb = bursts(packets)
    print(f"client {client_ip}, {len(packets)} packets, {packets[-1]['t']:.1f} s, {len(names)} flows")
    for f, name in names.items():
        b = fb.get(f, [])
        ul = sum(x["bytes"] for x in b if x["up"])
        dl = sum(x["bytes"] for x in b if not x["up"])
        print(f"  {f:3d} {name:45s} bursts {len(b):4d}  UL {ul:9d} B  DL {dl:9d} B")


def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = p.add_subparsers(dest="cmd", required=True)
    srv = sub.add_parser("server")
    srv.add_argument("--port-offset", type=int, default=0,
                     help="add this to the control/TCP/UDP ports: one server per concurrent replay (client: same value)")
    for name in ("client", "show"):
        c = sub.add_parser(name)
        c.add_argument("pcap")
        c.add_argument("--client-ip", help="client address in the pcap (default: most frequent)")
        if name == "client":
            c.add_argument("--port-offset", type=int, default=0, help="as the server's --port-offset")
            c.add_argument("--server", default="192.168.70.135", help="replay server (default: oai-ext-dn)")
            c.add_argument("--iface", help="send through this interface, e.g. oaitun_ue1 when it is not in a "
                                           "network namespace (default: routing table)")
            c.add_argument("--mode", choices=["abs", "reactive"], default="reactive")
            c.add_argument("--speed", type=float, default=1.0, help="time scaling (2 = twice as fast)")
            c.add_argument("--duration", type=float, default=0, help="replay only the first N s of the pcap")
            c.add_argument("--tail", type=float, default=2.0, help="abs: wait for late DL after the last packet [s]")
            c.add_argument("--inline-schedule", action="store_true",
                           help="send the whole schedule over the control connection (server on another host)")
            c.add_argument("--max-ip-len", type=int, default=0,
                           help="abs: cap the IP length of replayed packets, e.g. to the UE MTU (0 = no cap)")
            c.add_argument("--log", help="jsonl of sent/received bursts on both sides (ground truth)")
    args = p.parse_args()
    global CTRL_PORT, TCP_PORT, UDP_PORT
    off = getattr(args, "port_offset", 0)
    CTRL_PORT, TCP_PORT, UDP_PORT = CTRL_PORT + off, TCP_PORT + off, UDP_PORT + off
    {"server": server, "client": client, "show": show}[args.cmd](args)


if __name__ == "__main__":
    main()
