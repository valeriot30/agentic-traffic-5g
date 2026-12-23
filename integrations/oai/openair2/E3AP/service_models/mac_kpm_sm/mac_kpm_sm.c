/*
 * SPDX-License-Identifier: LicenseRef-CSSL-1.0
 */

/**
 * @file mac_kpm_sm.c
 * @brief MAC-KPM SM: drains the MAC tap ring and emits record batches (RF=3).
 *
 * MAC-KPM-specific parts to the shared worker: where the
 * records come from (the ring of ran_func_mac_kpm.c), how they are batched and
 * encoded, and the SM descriptor. Records are sent inline
 */
#include "mac_kpm_sm.h"
#include "../../e3_log.h"
#include "mac_kpm_enc.h"
#include "../../e3_agent.h"
#include "openair2/E3AP/ran_func_mac_kpm_types.h"

#include <inttypes.h>
#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>
#include <string.h>
#include <time.h>

#include "../e3_sm_worker.h"

#define MAC_KPM_DEFAULT_PERIOD_US 0u

#define MAC_KPM_ENCODE_BUF_SIZE (MAC_KPM_MAX_RECORDS * 512)

typedef struct {
  size_t n;
  uint32_t dropped_total;
  mac_kpm_pdu_t records[MAC_KPM_MAX_RECORDS];
} mac_kpm_batch_t;

static bool mkpm_wait_and_fetch(void *iteration_buffer, uint64_t wait_ns, uint64_t *caller_sequence);
static bool mkpm_emit(void *iteration_buffer, uint64_t batch_count);
static void mkpm_on_start(void);
static void mkpm_on_stop(void);

static mac_kpm_batch_t g_batch;

static const e3_sm_worker_vtable_t g_mkpm_vtable = {
    .ran_function_id = MAC_KPM_SM_RAN_FUNCTION_ID,
    .log_tag = "MAC-KPM-SM",
    .iteration_buffer = &g_batch,
    .wait_and_fetch = mkpm_wait_and_fetch,
    .emit = mkpm_emit,
    .signal_shutdown = nr_mac_kpm_signal_shutdown,
    .on_start = mkpm_on_start,
    .on_stop = mkpm_on_stop,
    .on_destroy = NULL,
};

static e3_sm_worker_t g_mkpm_worker = E3_SM_WORKER_INITIALIZER(&g_mkpm_vtable, MAC_KPM_DEFAULT_PERIOD_US);

/* ---- Worker-thread vtable hooks ---- */

/* Append what the taps queued since the last call; unlike the snapshot SMs
 * (latest wins), every record is kept until emitted. With a full batch, stop
 * draining (the ring keeps the rest) and sleep out the period instead of
 * spinning; in on-data mode the worker emits right away. */
static bool mkpm_wait_and_fetch(void *iteration_buffer, uint64_t wait_ns, uint64_t *caller_sequence)
{
  (void)caller_sequence;
  mac_kpm_batch_t *b = (mac_kpm_batch_t *)iteration_buffer;
  if (b->n == MAC_KPM_MAX_RECORDS) {
    if (wait_ns != UINT64_MAX && wait_ns > 0) {
      const uint64_t ns = wait_ns < 1000000ULL ? wait_ns : 1000000ULL;
      struct timespec ts = {.tv_sec = 0, .tv_nsec = (long)ns};
      nanosleep(&ts, NULL);
    }
    return true;
  }
  const size_t got = nr_mac_kpm_drain(b->records + b->n, MAC_KPM_MAX_RECORDS - b->n, wait_ns, &b->dropped_total);
  b->n += got;
  return got > 0;
}

static bool mkpm_emit(void *iteration_buffer, uint64_t batch_count)
{
  mac_kpm_batch_t *b = (mac_kpm_batch_t *)iteration_buffer;
  if (b->n == 0)
    return true;

  static uint8_t encoded[MAC_KPM_ENCODE_BUF_SIZE];
  const int len = mac_kpm_enc_indication(b->records, b->n, (uint32_t)batch_count, b->dropped_total, encoded, sizeof(encoded));

  size_t num_dapps = 0, num_sent = 0;
  uint32_t *subscribers = e3_agent_get_ran_function_subscribers(e3.agent, MAC_KPM_SM_RAN_FUNCTION_ID, &num_dapps);
  if (len < 0) {
    static bool warned = false;
    if (!warned) {
      warned = true;
      MKPM_LOG_E("indication encode failed (%zu records); batch dropped, subsequent failures silent\n", b->n);
    }
  } else {
    for (size_t i = 0; i < num_dapps; i++)
      num_sent += e3_sm_worker_emit_to_dapp(&g_mkpm_worker, subscribers[i], encoded, (size_t)len);
  }
  e3_agent_free_uint32_array(subscribers);

  if (batch_count == 1 || (batch_count % 1000) == 0)
    MKPM_LOG_I("batch %" PRIu64 ": %zu records, %d B, sent to %zu/%zu dApps, ring drops %u\n",
               batch_count,
               b->n,
               len,
               num_sent,
               num_dapps,
               b->dropped_total);
  b->n = 0;
  return true;
}

static void mkpm_on_start(void)
{
  g_batch.n = 0;
  nr_mac_kpm_set_enabled(true);
}

static void mkpm_on_stop(void)
{
  nr_mac_kpm_set_enabled(false);
  g_batch.n = 0;
}

/* ---- Public API ---- */

void mac_kpm_sm_set_handle(e3_service_model_handle_t *sm_handle)
{
  e3_sm_worker_set_handle(&g_mkpm_worker, sm_handle);
}

void mac_kpm_sm_set_period_us(uint32_t period_us)
{
  e3_sm_worker_set_period_us(&g_mkpm_worker, period_us);
}

/* ---- libe3 callbacks ---- */

static e3_error_t mkpm_sm_init(void *user_data)
{
  (void)user_data;
  return e3_sm_worker_init(&g_mkpm_worker);
}
static void mkpm_sm_destroy(void *user_data)
{
  (void)user_data;
  e3_sm_worker_destroy(&g_mkpm_worker);
}
static e3_error_t mkpm_sm_start(void *user_data)
{
  (void)user_data;
  return e3_sm_worker_start(&g_mkpm_worker);
}
static void mkpm_sm_stop(void *user_data)
{
  (void)user_data;
  e3_sm_worker_stop(&g_mkpm_worker);
}
static int mkpm_sm_is_running(void *user_data)
{
  (void)user_data;
  return e3_sm_worker_is_running(&g_mkpm_worker) ? 1 : 0;
}

/* This SM is telemetry-only: no controls. An unset sm_process_control makes
 * libe3 reply with a negative ack. */

/* ---- Descriptor ---- */

#define MAC_KPM_RF_NAME "MAC-KPM"
#define MAC_KPM_RF_VERSION 1
#define MAC_KPM_RF_DESCRIPTION "MAC-KPM SM: one record per UL/DL MAC PDU."

e3_c_service_model_desc_t *create_mac_kpm_sm_model(void)
{
  static const uint32_t telemetry_ids[] = {MAC_KPM_TID_PDU_RECORDS};

  /* Built once and cached; the E3-SetupResponse needs a non-empty
   * ranFunctionData per advertised function. */
  static uint8_t *ran_function_data = NULL;
  static size_t ran_function_data_len = 0;
  if (!ran_function_data
      && mac_kpm_enc_ran_function_data(MAC_KPM_RF_NAME,
                                       MAC_KPM_RF_VERSION,
                                       MAC_KPM_RF_DESCRIPTION,
                                       &ran_function_data,
                                       &ran_function_data_len)
             != 0) {
    MKPM_LOG_E("failed to encode RAN function data; not registering the SM\n");
    return NULL;
  }

  static e3_c_service_model_desc_t desc;
  memset(&desc, 0, sizeof(desc));
  desc.name = MAC_KPM_RF_NAME;
  desc.version = MAC_KPM_RF_VERSION;
  desc.ran_function_id = MAC_KPM_SM_RAN_FUNCTION_ID;
  desc.telemetry_ids = telemetry_ids;
  desc.telemetry_ids_len = sizeof(telemetry_ids) / sizeof(telemetry_ids[0]);
  desc.control_ids = NULL;
  desc.control_ids_len = 0;
  desc.ran_function_data = ran_function_data;
  desc.ran_function_data_len = ran_function_data_len;
  desc.sm_init = mkpm_sm_init;
  desc.sm_destroy = mkpm_sm_destroy;
  desc.sm_start = mkpm_sm_start;
  desc.sm_stop = mkpm_sm_stop;
  desc.sm_is_running = mkpm_sm_is_running;
  desc.sm_process_control = NULL;
  desc.sm_context = &g_mkpm_worker;
  return &desc;
}
