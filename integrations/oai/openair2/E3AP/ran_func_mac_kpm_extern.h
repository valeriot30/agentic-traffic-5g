/*
 * SPDX-License-Identifier: LicenseRef-CSSL-1.0
 *
 * The seam between the gNB MAC and the MAC-KPM RAN function: the only symbols
 * the scheduler calls. The MAC calls a tap for every UL PDU it decodes and every
 * DL PDU it sends; the tap parses the subheaders and queues one mac_kpm_pdu_t
 * for the MAC-KPM SM. While no dApp is subscribed, a tap costs one atomic load.
 */
#ifndef RAN_FUNC_MAC_KPM_EXTERN_H
#define RAN_FUNC_MAC_KPM_EXTERN_H

#include <stdbool.h>
#include <stdint.h>

#include "openair2/E3AP/ran_func_mac_kpm_types.h"

bool nr_mac_kpm_tap_enabled(void);

/* UL: from nr_process_mac_pdu(), i.e. a PDU that passed CRC. harq_pid < 0 = none. */
void nr_mac_kpm_tap_ul(uint16_t rnti, int frame, int slot, int harq_pid, int harq_round, const uint8_t *pdu, uint32_t len);

/* DL: from generate_dl_mac_pdu(), new transmissions and retransmissions. */
void nr_mac_kpm_tap_dl(uint16_t rnti, int frame, int slot, int harq_pid, int harq_round, const uint8_t *tb, uint32_t tbs);

#endif /* RAN_FUNC_MAC_KPM_EXTERN_H */
