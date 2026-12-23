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
| `integrations/` | Patches for OpenAirInterface and the dApp library |
| `oai-cn5g/` | OAI 5G core network and LLM backend (docker compose) |
| `testbed/` | Scripts to run the agent (smolagents on GAIA) and replay traces through the gNB, with background traffic and channel models |
| `ml/` | Feature extraction, training and evaluation of the classifiers (XGBoost, MLP, CNN, Transformer), detector export |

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
