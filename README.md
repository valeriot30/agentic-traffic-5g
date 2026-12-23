# Are You an Agent? MAC-Layer Detection of LLM-Agent Traffic with O-RAN dApps

Code for the paper *"Are You an Agent? MAC-Layer Detection of LLM-Agent Traffic with O-RAN dApps"*
(V. Triolo, E. Paolini, L. Valcarenghi, Scuola Superiore Sant'Anna).

<p align="center">
  <img src="docs/agent_detection_scene.svg" alt="A dApp at the gNB detects LLM-agent traffic from MAC-layer activity" width="420">
</p>

We detect LLM-agent traffic inside the RAN from MAC-layer metadata only. A custom E3 service model in
OpenAirInterface streams one record per MAC PDU to an O-RAN dApp, which classifies each UE as agent or
non-agent in real time.

## Contents

| Directory | Content |
|---|---|
| `integrations/` | E3 MAC-KPM service model for OpenAirInterface and MAC-KPM dApp, patches and the source code |
| `oai-cn5g/` | OAI 5G core network and LLM backend (docker compose) |
| `testbed/` | Scripts to run the agent (smolagents on GAIA) and replay traces through the gNB, with background traffic and channel models |
| `ml/` | Feature extraction, training and evaluation of the classifiers (XGBoost, MLP, CNN, Transformer), detector export |

## Applying the patches

Clone OpenAirInterface and the dApp library next to this repository, at the commits the patches are based on,
and apply the patches:

```bash

git clone https://github.com/duranta-project/openairinterface5g.git
cd openairinterface5g && git checkout 3ee895378d
git apply ../agentic-traffic-5g/integrations/oai/*.patch
cd cmake_targets && ./build_oai -I && ./build_oai -w SIMU --ninja --gNB --nrUE --build-e3 --cmake-opt -DE2_AGENT=OFF
cd ../..

git clone https://github.com/wineslab/dApp-library.git
cd dApp-library && git checkout 44d4d16
git apply ../agentic-traffic-5g/integrations/dapp-library/0001-mac-kpm-dapp.patch
python3 -m venv venv && venv/bin/pip install -e .
cd ..
```

The OAI build requires [libe3](https://github.com/wineslab/libe3) 0.2.x. See [`integrations/README.md`](integrations/README.md)
for details and for checking that the MAC taps are linked.

## Quick start

1. Build OpenAirInterface and the dApp library with the patches in `integrations/` (see [`integrations/README.md`](integrations/README.md)).
2. Start the core network: `cd oai-cn5g && docker compose up -d`.
3. Collect runs with `testbed/start.sh` (see [`testbed/README.md`](testbed/README.md)).
4. Train and evaluate the classifiers with the code in `ml/`.

## Data

Agent traces are generated with this testbed. Human chatbot sessions come from MIRAGE-GenAI-2025 and Android traces from Bayat et al.; both must be obtained from their original sources.

## Citation

```bibtex
@inproceedings{triolo2027agent,
  title     = {Are You an Agent? {MAC}-Layer Detection of {LLM}-Agent Traffic with {O-RAN} dApps},
  author    = {Triolo, Valerio and Paolini, Emilio and Valcarenghi, Luca},
  booktitle = {IEEE International Conference on High Performance Switching and Routing (HPSR)},
  year      = {2027}
}
```

## Acknowledgments

This work is supported by the Chips JU (EU HORIZON-JU-IA, grant No. 101140087, SMARTY). Results were obtained
using the Chameleon testbed supported by the National Science Foundation.
