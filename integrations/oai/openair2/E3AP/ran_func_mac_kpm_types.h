/*
 * SPDX-License-Identifier: LicenseRef-CSSL-1.0
 *
 * Dependency-free MAC-KPM data types AND the consumer accessor API of the
 * MAC-KPM RAN function, so the MAC-KPM SM can include it without any MAC header.
 */
#ifndef RAN_FUNC_MAC_KPM_TYPES_H
#define RAN_FUNC_MAC_KPM_TYPES_H

#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>

#define MAC_KPM_DIR_UL 0
#define MAC_KPM_DIR_DL 1

/* bsr_type */
#define MAC_KPM_BSR_NONE 0
#define MAC_KPM_BSR_SHORT 1
#define MAC_KPM_BSR_SHORT_TRUNC 2
#define MAC_KPM_BSR_LONG 3
#define MAC_KPM_BSR_LONG_TRUNC 4

#define MAC_KPM_HARQ_NONE 0xff
#define MAC_KPM_PHR_NONE 0xff

// record for the dApp 
typedef struct {
  uint64_t timestamp_ns; /* CLOCK_REALTIME when the MAC handled the PDU */
  uint64_t lcid_mask; /* bit n set = a subPDU with LCID n (63 = padding) */
  uint32_t tbs; /* transport block size [B] */
  uint32_t payload; /* bytes before the padding subheader */
  uint32_t sdu_bytes; /* MAC SDU bytes on LCIDs 1..32 */
  uint32_t bsr_bytes; /* UL: buffer size of the BSR CE, summed over LCGs */
  uint16_t rnti;
  uint16_t sfn;
  uint16_t slot;
  uint8_t direction; /* MAC_KPM_DIR_* */
  uint8_t harq_pid; /* MAC_KPM_HARQ_NONE when the PDU has no HARQ process */
  uint8_t harq_round; /* 0 = new transmission */
  uint8_t bsr_type; /* MAC_KPM_BSR_* */
  uint8_t phr; /* UL single-entry PHR, PH field 0..63; MAC_KPM_PHR_NONE = absent */
  bool parse_error; /* unknown subheader: payload/lcid_mask cover the parsed part */
} mac_kpm_pdu_t;

void nr_mac_kpm_set_enabled(bool enabled);

size_t nr_mac_kpm_drain(mac_kpm_pdu_t *out, size_t max, uint64_t wait_ns, uint32_t *dropped_total);

void nr_mac_kpm_signal_shutdown(void);

#endif /* RAN_FUNC_MAC_KPM_TYPES_H */
