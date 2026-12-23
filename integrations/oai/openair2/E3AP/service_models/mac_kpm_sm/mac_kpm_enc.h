/*
 * SPDX-License-Identifier: LicenseRef-CSSL-1.0
 */

/**
 * @file mac_kpm_enc.h
 * @brief Encoder for the MAC-KPM indication payload and RAN-function data.
 *
 * Single entry points for the three wire formats: ASN.1 (APER), JSON or
 * protobuf is selected at runtime from the config file (E3Configuration.encoding)
 * inside the implementation. The three are field-for-field equivalent; the
 * schemas are MESSAGES/ASN1/V1/e3sm_mac_kpm.asn and MESSAGES/PROTO/V1/e3sm_mac_kpm.proto.
 */
#ifndef MAC_KPM_ENC_H
#define MAC_KPM_ENC_H

#include <stddef.h>
#include <stdint.h>

#include "openair2/E3AP/ran_func_mac_kpm_types.h"

#ifdef __cplusplus
extern "C" {
#endif

/* Upper bound on records per indication */
#define MAC_KPM_MAX_RECORDS 1024


int mac_kpm_enc_indication(const mac_kpm_pdu_t *records,
                           size_t n_records,
                           uint32_t batch_seq,
                           uint32_t dropped_total,
                           uint8_t *out_buf,
                           size_t out_buf_size);


int mac_kpm_enc_ran_function_data(const char *name,
                                  int version,
                                  const char *description,
                                  uint8_t **encoded_data,
                                  size_t *encoded_size);

#ifdef __cplusplus
}
#endif

#endif /* MAC_KPM_ENC_H */
