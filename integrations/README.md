# Changes to third-party code

The testbed runs on two upstream projects that are not part of this repository. These patches add
the MAC-KPM E3 service model (gNB side) and the dApp that records it and, in deploy mode, detects
LLM-agent traffic on it.

| patch | applies to | content |
|---|---|---|
| `oai/0001-e3-mac-kpm-service-model.patch` | [duranta-project/openairinterface5g](https://github.com/duranta-project/openairinterface5g) `develop` at `3ee895378d` | MAC-KPM service model (RAN function 3): `openair2/E3AP/service_models/mac_kpm_sm/`, MAC taps in `ran_func_mac_kpm.c`, UL/DL hooks in `gNB_scheduler_{ul,dl}sch.c`, registration in the E3 agent |
| `oai/0002-gnb-usrpb210-e3-config.patch` | same | `E3Configuration` (zmq/ipc) in `gnb.sa.band78.fr1.106PRB.usrpb210.conf` |
| `dapp-library/0001-mac-kpm-dapp.patch` | [wineslab/dApp-library](https://github.com/wineslab/dApp-library) at `44d4d16` | `src/mac_kpm/` (decoder + CSV recorder, ASN.1/protobuf/JSON, deploy-mode hook for a detector), `examples/mac_kpm_recorder.py` (`--mode dataset\|deploy`), protobuf stub regeneration |

## Source code

The new files added by the patches are also included as plain sources, at the same paths as in the
upstream trees, so they can be browsed without applying the patches. The patches remain the way to
build: they also contain the small changes to upstream files (CMake, E3 agent registration, scheduler hooks).

```
oai/openair2/E3AP/
  ran_func_mac_kpm.c                 MAC taps: parse each UL/DL MAC PDU into a record, push it to the ring
  ran_func_mac_kpm_types.h           per-PDU record (mac_kpm_pdu_t)
  ran_func_mac_kpm_extern.h          tap entry points called by the MAC scheduler
  service_models/mac_kpm_sm/
    mac_kpm_sm.c, mac_kpm_sm.h       E3 service model (RAN function 3): subscription, ring drain, indications
    mac_kpm_enc.c, mac_kpm_enc.h     encoding of the record batches (ASN.1 APER, JSON or Protocol Buffers, chosen at runtime)
    ran_func_mac_kpm_stub.c          weak stubs for binaries without the gNB MAC (e.g., PHY simulators)
    MESSAGES/                        ASN.1 and protobuf definitions of the messages, and their CMake
    README.md                        design of the service model: data path, record fields, encodings

dapp-library/
  src/mac_kpm/mac_kpm_dapp.py        dApp: subscribes to MAC-KPM, decodes records, writes mac_kpm.csv,
                                     feeds the online detector in deploy mode
  src/mac_kpm/defs/                  ASN.1 and protobuf definitions, generated protobuf stub
  examples/mac_kpm_recorder.py       entry point (--mode dataset|deploy)
```

The plain sources and the patches come from the same patched trees: after editing them, regenerate the
patches (see the end of this file) and copy the new files here again.

## Apply

```bash
# next to this repository (start.sh expects ../openairinterface5g and ../dApp-library from agent_gaia)
git clone https://github.com/duranta-project/openairinterface5g.git
cd openairinterface5g && git checkout 3ee895378d
git apply ../agentic-traffic-5g/integrations/oai/0001-e3-mac-kpm-service-model.patch
git apply ../agentic-traffic-5g/integrations/oai/0002-gnb-usrpb210-e3-config.patch
cd cmake_targets && ./build_oai -I && ./build_oai -w SIMU --ninja --gNB --nrUE --build-e3 --cmake-opt -DE2_AGENT=OFF
nm ran_build/build/nr-softmodem | grep -E " T nr_mac_kpm_(drain|tap_ul|tap_dl)"   # 3 lines: taps linked
cd ../..

git clone https://github.com/wineslab/dApp-library.git
cd dApp-library && git checkout 44d4d16
git apply ../agentic-traffic-5g/integrations/dapp-library/0001-mac-kpm-dapp.patch
python3 -m venv venv && venv/bin/pip install -e .
```

The OAI build needs libe3 0.2.x installed (wineslab/libe3, `./build_libe3 --all-encodings --install`).
If the sources are copied around instead of cloned, refresh their timestamps (`tar xzmf`, or `touch`)
before building: ninja skips files that look older than their objects, and the MAC taps silently fall
back to the weak stubs.

## dApp modes

- **dataset** (default): every MAC PDU record to `<out>/mac_kpm.csv`, as before.
- **deploy**: the dApp also loads a detector exported by `agent_gaia/export_detector.py` and, every
  `--stride` seconds, scores the last window of every RNTI with it (`agent_gaia/mac_kpm_detector.py`,
  the same feature code as training); decisions go to `<out>/decisions.csv` (score, agent flag,
  low-activity flag, latency). `--no-record` keeps only the decisions.

```bash
# agent_gaia (its own venv): train on train + validation, threshold at 1% FPR of the out-of-fold scores
PYTHONPATH=. .venv/bin/python export_detector.py --kind xgb --window 30 --out models/xgb_mac_30
PYTHONPATH=. .venv/bin/python export_detector.py --kind trf --window 30 --out models/trf_bsr_30
PYTHONPATH=. .venv/bin/python samples/_work/test_detector.py models/xgb_mac_30   # online == offline, no RAN

# the dApp venv needs the model library: xgboost (kind xgb) or torch, CPU build (kind trf)
venv/bin/pip install xgboost
venv/bin/pip install torch --index-url https://download.pytorch.org/whl/cpu

python examples/mac_kpm_recorder.py --mode deploy --model ../agent_gaia/models/xgb_mac_30 --out /tmp/run1
sudo ./start.sh ... --dapp-model models/xgb_mac_30        # from agent_gaia: deploy mode in every run
```

## Regenerate the patches

The patched trees above, after edits:

```bash
cd openairinterface5g && git add -N openair2/E3AP && git diff 3ee895378d -- openair2/E3AP openair2/LAYER2 \
    > ../agentic-traffic-5g/integrations/oai/0001-e3-mac-kpm-service-model.patch
cd ../dApp-library && git add -N src/mac_kpm examples/mac_kpm_recorder.py && git diff 44d4d16 -- src/mac_kpm \
    examples/mac_kpm_recorder.py tools/regen_proto.sh > ../agentic-traffic-5g/integrations/dapp-library/0001-mac-kpm-dapp.patch
```
