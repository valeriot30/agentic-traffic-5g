# Testbed

Runs the traffic sources on the OAI UE and records the gNB view. `start.sh` starts a fresh gNB and UE per run
and moves the UE interface into its own network namespace, so all traffic crosses the RAN.

## Setup

- OAI and the dApp library built with [`../integrations`](../integrations), cloned next to this repository.
- Core network: `docker compose -f ../oai-cn5g/docker-compose.yaml up -d`.
- `uv sync`, then download GAIA (gated): `uv run hf download gaia-benchmark/GAIA --repo-type dataset --local-dir GAIA`.

## Agent runs

```bash
sudo ./start.sh --split test --first 0 --count 50 --level all --mac-kpm
```

## Replay

```bash
PYTHONPATH=../ml python stage_channel_subset.py ~/traces --all --include-test
sudo ./run_channels.sh "chanmod_ctrl atten_9 atten_12" --replay-dir ~/traces --max-duration 120 --mac-kpm

# with synthetic background
python synth_background.py --stage ~/traces --rho 1 --out ~/bg/rho1
sudo CHANNEL_RESULTS=results_bg/rho1 ./run_channels.sh chanmod_ctrl --replay-dir ~/traces --max-duration 120 \
     --mac-kpm --background-dir ~/bg/rho1
```

## Output

Each run writes `mac_kpm.csv` (one row per MAC PDU), the gNB and UE captures and its metadata; each session
writes `labels.csv`.
