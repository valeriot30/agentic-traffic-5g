<!-- SPDX-License-Identifier: CC-BY-4.0 -->

# MAC-KPM service model (RAN Function ID = 3)

The MAC-KPM SM streams one record per MAC PDU of the cell to dApps: every UL PDU
the gNB decodes and every DL PDU it sends, retransmissions included. A record
carries timing, RNTI, SFN/slot, HARQ process and round, TBS, payload and SDU
bytes, the LCIDs present, and for UL the BSR and PHR MAC CEs. **It never carries
the PDU bytes**: with `nea0` they would expose user traffic, and sizes and timing
are what the SM is for.

It is telemetry-only (telemetry ID 1, no control identifiers). The wire encoding
(ASN.1, JSON or Protocol Buffers) is selected at runtime with
`E3Configuration.encoding`; the three are field-for-field equivalent.

## Data path

<p align="center">
  <img src="../../../../../../docs/sm_design.png" alt="MAC-KPM data path: UL and DL taps write per-PDU records into a ring buffer, read by the E3 SM and streamed to the dApp" width="520">
</p>

## Record fields (`MACKPM-PduRecord`)

| field | meaning |
|---|---|
| `timestamp` | CLOCK_REALTIME [ns] when the MAC handled the PDU |
| `rnti`, `sfn`, `slot`, `direction` | 0 = UL, 1 = DL |
| `harqPid`, `harqRound` | 255 = no HARQ process (Msg3); round 0 = new transmission |
| `tbs`, `payload`, `sduBytes` | TB size; bytes before the padding subheader; MAC SDU bytes on LCIDs 1..32 |
| `lcidMaskLow`, `lcidMaskHigh` | bit n = LCID n present (High: LCIDs 32..63, bit 31 = padding) |
| `bsrType`, `bsrBytes` | UL BSR CE: short/long (truncated), buffer size from 38.321 Tables 6.1.3.1-1/-2 summed over LCGs |
| `phr` | UL single-entry PHR, PH field |
| `parseError` | unknown subheader: `payload` and the masks cover the parsed part only |

`payload` excludes the 1-byte padding subheader; Wireshark's `mac-nr` counts it,
so `tbs - padding` from Wireshark equals `payload + 1` when padding is present.

## Files

| File | Purpose |
|------|---------|
| `mac_kpm_sm.c` / `mac_kpm_sm.h` | SM descriptor, worker vtable (drain, batch, emit) |
| `mac_kpm_enc.c` / `mac_kpm_enc.h` | Encode the indication and the RAN-function data (encoding selected at runtime) |
| `ran_func_mac_kpm_stub.c` | Fallbacks for binaries that do not link the MAC |
| `MESSAGES/ASN1/V1/e3sm_mac_kpm.asn` | ASN.1 message definitions |
| `MESSAGES/PROTO/V1/e3sm_mac_kpm.proto` | Protocol Buffers message definitions |
| `../../ran_func_mac_kpm.c` | MAC taps, subheader parsing, ring |
| `../../ran_func_mac_kpm_extern.h` | What the scheduler calls |
| `../../ran_func_mac_kpm_types.h` | Record type and the SM's read API |

The matching dApp is `dApp-library/src/mac_kpm` (`examples/mac_kpm_recorder.py`).
