/*
 * SPDX-License-Identifier: LicenseRef-CSSL-1.0
 */

/**
 * @file mac_kpm_sm.h
 * @brief MAC-KPM Service Model (RAN Function ID 3): one record per MAC PDU.
 *
 * Statistics for the SM that dApps subscribe to. Each indication is a batch of
 * MACKPM-PduRecord (e3sm_mac_kpm.asn): timing, RNTI, HARQ, TBS, payload and SDU
 * bytes, LCIDs, BSR and PHR of every UL and DL MAC PDU of the cell. The records
 * travel inline in the indication; there is no shared memory.
 */
#ifndef MAC_KPM_SM_H
#define MAC_KPM_SM_H

#include <libe3/c_api.h>
#include <stdint.h>

#include "openair2/E3AP/config/e3_config.h"

/** RAN-function (on-wire) ID, single-sourced from e3_config.h */
#define MAC_KPM_SM_RAN_FUNCTION_ID E3_SM_ID_MAC_KPM

#define MAC_KPM_TID_PDU_RECORDS 1u

/** Build a libe3 SM descriptor for the MAC-KPM SM. */
e3_c_service_model_desc_t *create_mac_kpm_sm_model(void);

/** Store the SM handle so the worker thread can emit indications via it. */
void mac_kpm_sm_set_handle(e3_service_model_handle_t *sm_handle);

void mac_kpm_sm_set_period_us(uint32_t period_us);

#endif /* MAC_KPM_SM_H */
