/*
 * SPDX-License-Identifier: LicenseRef-CSSL-1.0
 */

/**
 * @file mac_kpm_enc.c
 * @brief Encoder for MAC-KPM indications (ASN.1, JSON or protobuf, selected at runtime).
 *
 * The ASN.1 and protobuf paths build the message in static per-record storage
 * (no allocation per indication): the encoder runs on the single SM worker
 * thread. The JSON path uses json-c.
 */
#include "mac_kpm_enc.h"
#include "../../e3_log.h"

#include <inttypes.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#include "../../e3_agent.h" /* e3_get_encoding() */
#include "E3SM_MACKPM-Indication.h"
#include "E3SM_MACKPM-PduRecord.h"
#include "E3SM_MACKPM-RanFunctionData.h"
#include "aper_encoder.h"
#ifdef E3_SM_HAVE_JSON
#include <json-c/json.h>
#endif
#ifdef E3_SM_HAVE_PROTOBUF
#include "e3sm_mac_kpm.pb-c.h"
#endif

/* ---- ASN.1 ---- */

static int enc_indication_asn1(const mac_kpm_pdu_t *records,
                               size_t n,
                               uint32_t batch_seq,
                               uint32_t dropped_total,
                               uint8_t *out_buf,
                               size_t out_buf_size)
{
  static E3SM_MACKPM_PduRecord_t pdus[MAC_KPM_MAX_RECORDS];
  static E3SM_MACKPM_PduRecord_t *ptrs[MAC_KPM_MAX_RECORDS];
  static long bsr_type[MAC_KPM_MAX_RECORDS], phr[MAC_KPM_MAX_RECORDS];
  static unsigned long bsr_bytes[MAC_KPM_MAX_RECORDS];

  for (size_t i = 0; i < n; i++) {
    const mac_kpm_pdu_t *r = &records[i];
    E3SM_MACKPM_PduRecord_t *p = &pdus[i];
    memset(p, 0, sizeof(*p));
    p->timestamp = (long)r->timestamp_ns;
    p->rnti = r->rnti;
    p->sfn = r->sfn;
    p->slot = r->slot;
    p->direction = r->direction;
    p->harqPid = r->harq_pid;
    p->harqRound = r->harq_round;
    p->tbs = r->tbs;
    p->payload = r->payload;
    p->sduBytes = r->sdu_bytes;
    p->lcidMaskLow = (unsigned long)(r->lcid_mask & 0xFFFFFFFFULL);
    p->lcidMaskHigh = (unsigned long)(r->lcid_mask >> 32);
    if (r->bsr_type != MAC_KPM_BSR_NONE) {
      bsr_type[i] = r->bsr_type;
      bsr_bytes[i] = r->bsr_bytes;
      p->bsrType = &bsr_type[i];
      p->bsrBytes = &bsr_bytes[i];
    }
    if (r->phr != MAC_KPM_PHR_NONE) {
      phr[i] = r->phr;
      p->phr = &phr[i];
    }
    p->parseError = r->parse_error;
    ptrs[i] = p;
  }

  E3SM_MACKPM_Indication_t pdu;
  memset(&pdu, 0, sizeof(pdu));
  pdu.batchSeq = batch_seq;
  pdu.droppedTotal = dropped_total;
  /* Alias the static array: nothing to free after encoding. */
  pdu.records.list.array = ptrs;
  pdu.records.list.count = (int)n;
  pdu.records.list.size = (int)n;

  asn_enc_rval_t er = aper_encode_to_buffer(&asn_DEF_E3SM_MACKPM_Indication, NULL, &pdu, out_buf, out_buf_size);
  if (er.encoded == -1) {
    MKPM_LOG_E("APER encode failed at %s\n", er.failed_type ? er.failed_type->name : "?");
    return -1;
  }
  /* aper_encode_to_buffer returns BITS — ceiling-divide to bytes. */
  const size_t bytes = (size_t)((er.encoded + 7) / 8);
  return bytes > out_buf_size ? -1 : (int)bytes;
}

/* ---- JSON ---- */

#ifdef E3_SM_HAVE_JSON
static int enc_indication_json(const mac_kpm_pdu_t *records,
                               size_t n,
                               uint32_t batch_seq,
                               uint32_t dropped_total,
                               uint8_t *out_buf,
                               size_t out_buf_size)
{
  struct json_object *root = json_object_new_object();
  struct json_object *list = json_object_new_array_ext((int)n);
  if (!root || !list) {
    json_object_put(root);
    json_object_put(list);
    return -1;
  }
  json_object_object_add(root, "batch_seq", json_object_new_uint64(batch_seq));
  json_object_object_add(root, "dropped_total", json_object_new_uint64(dropped_total));
  for (size_t i = 0; i < n; i++) {
    const mac_kpm_pdu_t *r = &records[i];
    struct json_object *o = json_object_new_object();
    json_object_object_add(o, "timestamp", json_object_new_int64((int64_t)r->timestamp_ns));
    json_object_object_add(o, "rnti", json_object_new_uint64(r->rnti));
    json_object_object_add(o, "sfn", json_object_new_uint64(r->sfn));
    json_object_object_add(o, "slot", json_object_new_uint64(r->slot));
    json_object_object_add(o, "direction", json_object_new_uint64(r->direction));
    json_object_object_add(o, "harq_pid", json_object_new_uint64(r->harq_pid));
    json_object_object_add(o, "harq_round", json_object_new_uint64(r->harq_round));
    json_object_object_add(o, "tbs", json_object_new_uint64(r->tbs));
    json_object_object_add(o, "payload", json_object_new_uint64(r->payload));
    json_object_object_add(o, "sdu_bytes", json_object_new_uint64(r->sdu_bytes));
    json_object_object_add(o, "lcid_mask_low", json_object_new_uint64(r->lcid_mask & 0xFFFFFFFFULL));
    json_object_object_add(o, "lcid_mask_high", json_object_new_uint64(r->lcid_mask >> 32));
    if (r->bsr_type != MAC_KPM_BSR_NONE) {
      json_object_object_add(o, "bsr_type", json_object_new_uint64(r->bsr_type));
      json_object_object_add(o, "bsr_bytes", json_object_new_uint64(r->bsr_bytes));
    }
    if (r->phr != MAC_KPM_PHR_NONE)
      json_object_object_add(o, "phr", json_object_new_uint64(r->phr));
    if (r->parse_error)
      json_object_object_add(o, "parse_error", json_object_new_boolean(1));
    json_object_array_add(list, o);
  }
  json_object_object_add(root, "records", list);

  size_t len = 0;
  const char *text = json_object_to_json_string_length(root, JSON_C_TO_STRING_PLAIN, &len);
  if (!text || len >= out_buf_size) {
    json_object_put(root);
    return -1;
  }
  memcpy(out_buf, text, len);
  json_object_put(root);
  return (int)len;
}
#endif

/* ---- Protobuf ---- */

#ifdef E3_SM_HAVE_PROTOBUF
static int enc_indication_protobuf(const mac_kpm_pdu_t *records,
                                   size_t n,
                                   uint32_t batch_seq,
                                   uint32_t dropped_total,
                                   uint8_t *out_buf,
                                   size_t out_buf_size)
{
  static E3sm__Mackpm__V1__MACKPMPduRecord pdus[MAC_KPM_MAX_RECORDS];
  static E3sm__Mackpm__V1__MACKPMPduRecord *ptrs[MAC_KPM_MAX_RECORDS];

  for (size_t i = 0; i < n; i++) {
    const mac_kpm_pdu_t *r = &records[i];
    E3sm__Mackpm__V1__MACKPMPduRecord *p = &pdus[i];
    e3sm__mackpm__v1__mackpmpdu_record__init(p);
    p->has_timestamp = 1;
    p->timestamp = (int64_t)r->timestamp_ns;
    p->has_rnti = 1;
    p->rnti = r->rnti;
    p->has_sfn = 1;
    p->sfn = r->sfn;
    p->has_slot = 1;
    p->slot = r->slot;
    p->has_direction = 1;
    p->direction = r->direction;
    p->has_harq_pid = 1;
    p->harq_pid = r->harq_pid;
    p->has_harq_round = 1;
    p->harq_round = r->harq_round;
    p->has_tbs = 1;
    p->tbs = r->tbs;
    p->has_payload = 1;
    p->payload = r->payload;
    p->has_sdu_bytes = 1;
    p->sdu_bytes = r->sdu_bytes;
    p->has_lcid_mask_low = 1;
    p->lcid_mask_low = (uint32_t)(r->lcid_mask & 0xFFFFFFFFULL);
    p->has_lcid_mask_high = 1;
    p->lcid_mask_high = (uint32_t)(r->lcid_mask >> 32);
    if (r->bsr_type != MAC_KPM_BSR_NONE) {
      p->has_bsr_type = 1;
      p->bsr_type = r->bsr_type;
      p->has_bsr_bytes = 1;
      p->bsr_bytes = r->bsr_bytes;
    }
    if (r->phr != MAC_KPM_PHR_NONE) {
      p->has_phr = 1;
      p->phr = r->phr;
    }
    if (r->parse_error) {
      p->has_parse_error = 1;
      p->parse_error = 1;
    }
    ptrs[i] = p;
  }

  E3sm__Mackpm__V1__MACKPMIndication pdu = E3SM__MACKPM__V1__MACKPMINDICATION__INIT;
  pdu.has_batch_seq = 1;
  pdu.batch_seq = batch_seq;
  pdu.has_dropped_total = 1;
  pdu.dropped_total = dropped_total;
  pdu.n_records = n;
  pdu.records = ptrs;

  size_t sz = e3sm__mackpm__v1__mackpmindication__get_packed_size(&pdu);
  if (sz > out_buf_size)
    return -1;
  e3sm__mackpm__v1__mackpmindication__pack(&pdu, out_buf);
  return (int)sz;
}
#endif

int mac_kpm_enc_indication(const mac_kpm_pdu_t *records,
                           size_t n_records,
                           uint32_t batch_seq,
                           uint32_t dropped_total,
                           uint8_t *out_buf,
                           size_t out_buf_size)
{
  if ((!records && n_records > 0) || n_records > MAC_KPM_MAX_RECORDS || !out_buf || out_buf_size == 0)
    return -1;

  switch (e3_get_encoding()) {
    case E3_ENCODING_ASN1:
      return enc_indication_asn1(records, n_records, batch_seq, dropped_total, out_buf, out_buf_size);
    case E3_ENCODING_PROTOBUF:
#ifdef E3_SM_HAVE_PROTOBUF
      return enc_indication_protobuf(records, n_records, batch_seq, dropped_total, out_buf, out_buf_size);
#else
      MKPM_LOG_E("protobuf encoding not compiled in\n");
      return -1;
#endif
    default:
#ifdef E3_SM_HAVE_JSON
      return enc_indication_json(records, n_records, batch_seq, dropped_total, out_buf, out_buf_size);
#else
      MKPM_LOG_E("JSON encoding not compiled in (json-c missing at build time)\n");
      return -1;
#endif
  }
}

int mac_kpm_enc_ran_function_data(const char *name,
                                  int version,
                                  const char *description,
                                  uint8_t **encoded_data,
                                  size_t *encoded_size)
{
  if (!name || !description || !encoded_data || !encoded_size)
    return -1;
  *encoded_data = NULL;
  *encoded_size = 0;

  if (e3_get_encoding() == E3_ENCODING_ASN1) {
    E3SM_MACKPM_RanFunctionData_t rf;
    memset(&rf, 0, sizeof(rf));
    rf.name.buf = (uint8_t *)name; /* aliased: rf is never freed */
    rf.name.size = (int)strlen(name);
    rf.version = version;
    rf.description.buf = (uint8_t *)description;
    rf.description.size = (int)strlen(description);

    uint8_t buffer[256];
    asn_enc_rval_t r = aper_encode_to_buffer(&asn_DEF_E3SM_MACKPM_RanFunctionData, NULL, &rf, buffer, sizeof(buffer));
    if (r.encoded == -1)
      return -1;
    *encoded_size = (size_t)((r.encoded + 7) / 8);
    *encoded_data = malloc(*encoded_size);
    if (!*encoded_data) {
      *encoded_size = 0;
      return -1;
    }
    memcpy(*encoded_data, buffer, *encoded_size);
    return 0;
  }

  if (e3_get_encoding() == E3_ENCODING_PROTOBUF) {
#ifdef E3_SM_HAVE_PROTOBUF
    E3sm__Mackpm__V1__MACKPMRanFunctionData rf = E3SM__MACKPM__V1__MACKPMRAN_FUNCTION_DATA__INIT;
    rf.has_name = 1;
    rf.name.data = (uint8_t *)name;
    rf.name.len = strlen(name);
    rf.has_version = 1;
    rf.version = (uint32_t)version;
    rf.has_description = 1;
    rf.description.data = (uint8_t *)description;
    rf.description.len = strlen(description);
    size_t sz = e3sm__mackpm__v1__mackpmran_function_data__get_packed_size(&rf);
    *encoded_data = malloc(sz);
    if (!*encoded_data)
      return -1;
    e3sm__mackpm__v1__mackpmran_function_data__pack(&rf, *encoded_data);
    *encoded_size = sz;
    return 0;
#else
    MKPM_LOG_E("protobuf encoding not compiled in\n");
    return -1;
#endif
  }

#ifdef E3_SM_HAVE_JSON
  struct json_object *root = json_object_new_object();
  if (!root)
    return -1;
  json_object_object_add(root, "name", json_object_new_string(name));
  json_object_object_add(root, "version", json_object_new_int(version));
  json_object_object_add(root, "description", json_object_new_string(description));
  size_t len = 0;
  const char *text = json_object_to_json_string_length(root, JSON_C_TO_STRING_PLAIN, &len);
  *encoded_data = text ? malloc(len) : NULL;
  if (!*encoded_data) {
    json_object_put(root);
    return -1;
  }
  memcpy(*encoded_data, text, len);
  *encoded_size = len;
  json_object_put(root);
  return 0;
#else
  MKPM_LOG_E("JSON encoding not compiled in (json-c missing at build time)\n");
  return -1;
#endif
}
