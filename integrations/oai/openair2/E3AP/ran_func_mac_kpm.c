/*
 * SPDX-License-Identifier: LicenseRef-CSSL-1.0
 */

/**
 * @file ran_func_mac_kpm.c
 * @brief MAC half of the MAC-KPM RAN function (see ran_func_mac_kpm_extern.h).
 *
 * The taps run in the MAC threads (UL decode, DL scheduler): they walk the
 * subheaders of the PDU (38.321 6.1.2, Tables 6.2.1-1/-2) and push one record
 * into a ring the MAC-KPM SM worker drains. Two producers and one consumer at a
 * few thousand records per second at most, so a mutex-guarded ring is enough.
 */
#include "ran_func_mac_kpm_extern.h"

#include <pthread.h>
#include <stdatomic.h>
#include <string.h>
#include <time.h>

#include "LAYER2/NR_MAC_COMMON/nr_mac.h"
#include "LAYER2/NR_MAC_COMMON/nr_mac_common.h"

#define MAC_KPM_RING_SIZE 16384u /* ~0.9 MB; seconds of a busy UE */

#define LEN_VARIABLE -1 /* subheader carries an L field */
#define LEN_UNKNOWN -2 /* not handled: stop parsing */

static struct {
  pthread_mutex_t lock;
  pthread_cond_t cond;
  bool cond_ready;
  uint64_t head, tail; /* records written / read */
  uint32_t dropped;
  uint64_t shutdown_seq;
  mac_kpm_pdu_t ring[MAC_KPM_RING_SIZE];
} g_ring = {.lock = PTHREAD_MUTEX_INITIALIZER};

static atomic_bool g_enabled = ATOMIC_VAR_INIT(false);

/* ---- Subheader lengths ---- */

static int ul_ce_len(uint8_t lcid)
{
  if (lcid >= UL_SCH_LCID_SRB1 && lcid <= UL_SCH_LCID_DTCH + 28)
    return LEN_VARIABLE;
  switch (lcid) {
    case UL_SCH_LCID_CCCH_64_BITS:
    case UL_SCH_LCID_CCCH_64_BITS_REDCAP:
      return 8;
    case UL_SCH_LCID_CCCH_48_BITS:
    case UL_SCH_LCID_CCCH_48_BITS_REDCAP:
      return 6;
    case UL_SCH_LCID_LBT_FAILURE_4_OCT:
      return 4;
    case UL_SCH_LCID_TIMING_ADVANCE_REPORT:
    case UL_SCH_LCID_RECOMMENDED_BITRATE_QUERY:
    case UL_SCH_LCID_SINGLE_ENTRY_PHR:
    case UL_SCH_LCID_C_RNTI:
      return 2;
    case UL_SCH_LCID_LBT_FAILURE_1_OCT:
    case UL_SCH_LCID_S_TRUNCATED_BSR:
    case UL_SCH_LCID_S_BSR:
      return 1;
    case UL_SCH_LCID_CONFIGURED_GRANT_CONFIRMATION:
      return 0;
    case UL_SCH_LCID_TRUNCATED_SIDELINK_BSR:
    case UL_SCH_LCID_SIDELINK_BSR:
    case UL_SCH_LCID_BFR:
    case UL_SCH_LCID_TRUNCATED_BFR:
    case UL_SCH_LCID_MULTI_ENTRY_PHR_4_OCT:
    case UL_SCH_LCID_MULTI_ENTRY_PHR_1_OCT:
    case UL_SCH_LCID_L_TRUNCATED_BSR:
    case UL_SCH_LCID_L_BSR:
      return LEN_VARIABLE;
    default:
      return LEN_UNKNOWN;
  }
}

static int dl_ce_len(uint8_t lcid)
{
  if (lcid <= DL_SCH_LCID_DTCH + 28)
    return LEN_VARIABLE;
  switch (lcid) {
    case DL_SCH_LCID_CON_RES_ID:
      return 6;
    case DL_SCH_LCID_SCell_ACT_4_OCT:
      return 4;
    case DL_SCH_LCID_PUCCH_SPATIAL_RELATION_ACT:
      return 3;
    case DL_SCH_LCID_RECOMMENDED_BITRATE:
    case DL_SCH_LCID_SP_ZP_CSI_RS_RES_SET_ACT:
    case DL_SCH_LCID_SP_CSI_REP_PUCCH_ACT:
    case DL_SCH_LCID_TCI_STATE_IND_UE_SPEC_PDCCH:
      return 2;
    case DL_SCH_LCID_DUPLICATION_ACT:
    case DL_SCH_LCID_SCell_ACT_1_OCT:
    case DL_SCH_LCID_TA_COMMAND:
      return 1;
    case DL_SCH_LCID_L_DRX:
    case DL_SCH_LCID_DRX:
      return 0;
    case DL_SCH_LCID_SP_SRS_ACTIVATION:
    case DL_SCH_LCID_TCI_STATE_ACT_UE_SPEC_PDSCH:
    case DL_SCH_LCID_APERIODIC_CSI_TRI_STATE_SUBSEL:
    case DL_SCH_LCID_SP_CSI_RS_CSI_IM_RES_SET_ACT:
      return LEN_VARIABLE;
    default:
      return LEN_UNKNOWN;
  }
}

/* ---- Record ---- */

static void parse_pdu(mac_kpm_pdu_t *r, const uint8_t *p, uint32_t len)
{
  const bool ul = r->direction == MAC_KPM_DIR_UL;
  uint32_t off = 0;
  while (off < len) {
    const uint8_t lcid = p[off] & 0x3F;
    r->lcid_mask |= 1ULL << lcid;
    if (lcid == UL_SCH_LCID_PADDING) /* same value in DL: the rest is padding */
      break;

    const int fixed = ul ? ul_ce_len(lcid) : dl_ce_len(lcid);
    uint32_t hdr = 1, l = 0;
    if (fixed == LEN_VARIABLE) {
      hdr = (p[off] & 0x40) ? 3 : 2;
      if (off + hdr > len)
        break;
      l = hdr == 3 ? ((uint32_t)p[off + 1] << 8) | p[off + 2] : p[off + 1];
    } else if (fixed >= 0) {
      l = (uint32_t)fixed;
    } else {
      break;
    }
    if (off + hdr + l > len)
      break;

    const uint8_t *ce = p + off + hdr;
    if (lcid >= 1 && lcid <= 32) {
      r->sdu_bytes += l;
    } else if (ul && (lcid == UL_SCH_LCID_S_BSR || lcid == UL_SCH_LCID_S_TRUNCATED_BSR)) {
      r->bsr_type = lcid == UL_SCH_LCID_S_BSR ? MAC_KPM_BSR_SHORT : MAC_KPM_BSR_SHORT_TRUNC;
      r->bsr_bytes = get_short_bsr_value(ce[0] & 0x1F);
    } else if (ul && (lcid == UL_SCH_LCID_L_BSR || lcid == UL_SCH_LCID_L_TRUNCATED_BSR) && l >= 1) {
      /* LCG bitmap, then one buffer-size octet per reported LCG */
      r->bsr_type = lcid == UL_SCH_LCID_L_BSR ? MAC_KPM_BSR_LONG : MAC_KPM_BSR_LONG_TRUNC;
      r->bsr_bytes = 0;
      for (uint32_t i = 1; i < l; i++)
        r->bsr_bytes += get_long_bsr_value(ce[i]);
    } else if (ul && lcid == UL_SCH_LCID_SINGLE_ENTRY_PHR) {
      r->phr = ce[0] & 0x3F;
    }
    off += hdr + l;
  }
  r->payload = off;
  if (off < len && !(r->lcid_mask >> UL_SCH_LCID_PADDING & 1))
    r->parse_error = true; /* stopped before the end without reaching the padding */
}

static void push(uint8_t direction, uint16_t rnti, int frame, int slot, int harq_pid, int harq_round, const uint8_t *p, uint32_t len)
{
  struct timespec ts;
  clock_gettime(CLOCK_REALTIME, &ts);
  mac_kpm_pdu_t r = {
      .timestamp_ns = (uint64_t)ts.tv_sec * 1000000000ULL + (uint64_t)ts.tv_nsec,
      .tbs = len,
      .rnti = rnti,
      .sfn = (uint16_t)frame,
      .slot = (uint16_t)slot,
      .direction = direction,
      .harq_pid = harq_pid < 0 ? MAC_KPM_HARQ_NONE : (uint8_t)harq_pid,
      .harq_round = (uint8_t)harq_round,
      .phr = MAC_KPM_PHR_NONE,
  };
  if (p && len > 0)
    parse_pdu(&r, p, len);

  pthread_mutex_lock(&g_ring.lock);
  if (g_ring.head - g_ring.tail >= MAC_KPM_RING_SIZE) {
    g_ring.dropped++;
  } else {
    g_ring.ring[g_ring.head % MAC_KPM_RING_SIZE] = r;
    g_ring.head++;
    if (g_ring.cond_ready)
      pthread_cond_signal(&g_ring.cond);
  }
  pthread_mutex_unlock(&g_ring.lock);
}

/* ---- MAC side ---- */

bool nr_mac_kpm_tap_enabled(void)
{
  return atomic_load_explicit(&g_enabled, memory_order_relaxed);
}

void nr_mac_kpm_tap_ul(uint16_t rnti, int frame, int slot, int harq_pid, int harq_round, const uint8_t *pdu, uint32_t len)
{
  push(MAC_KPM_DIR_UL, rnti, frame, slot, harq_pid, harq_round, pdu, len);
}

void nr_mac_kpm_tap_dl(uint16_t rnti, int frame, int slot, int harq_pid, int harq_round, const uint8_t *tb, uint32_t tbs)
{
  push(MAC_KPM_DIR_DL, rnti, frame, slot, harq_pid, harq_round, tb, tbs);
}

/* ---- SM side ---- */
static void ensure_cond(void)
{
  if (g_ring.cond_ready)
    return;
  pthread_condattr_t attr;
  pthread_condattr_init(&attr);
  pthread_condattr_setclock(&attr, CLOCK_MONOTONIC);
  pthread_cond_init(&g_ring.cond, &attr);
  pthread_condattr_destroy(&attr);
  g_ring.cond_ready = true;
}

void nr_mac_kpm_set_enabled(bool enabled)
{
  pthread_mutex_lock(&g_ring.lock);
  ensure_cond();
  g_ring.tail = g_ring.head;
  g_ring.dropped = 0;
  atomic_store(&g_enabled, enabled);
  pthread_mutex_unlock(&g_ring.lock);
}

size_t nr_mac_kpm_drain(mac_kpm_pdu_t *out, size_t max, uint64_t wait_ns, uint32_t *dropped_total)
{
  pthread_mutex_lock(&g_ring.lock);
  ensure_cond();
  const uint64_t seq = g_ring.shutdown_seq;
  if (g_ring.head == g_ring.tail && wait_ns > 0) {
    struct timespec deadline;
    clock_gettime(CLOCK_MONOTONIC, &deadline);
    if (wait_ns != UINT64_MAX) {
      deadline.tv_sec += (time_t)(wait_ns / 1000000000ULL);
      deadline.tv_nsec += (long)(wait_ns % 1000000000ULL);
      if (deadline.tv_nsec >= 1000000000L) {
        deadline.tv_sec++;
        deadline.tv_nsec -= 1000000000L;
      }
    }
    while (g_ring.head == g_ring.tail && g_ring.shutdown_seq == seq) {
      if (wait_ns == UINT64_MAX)
        pthread_cond_wait(&g_ring.cond, &g_ring.lock);
      else if (pthread_cond_timedwait(&g_ring.cond, &g_ring.lock, &deadline) != 0)
        break;
    }
  }
  size_t n = 0;
  while (n < max && g_ring.tail < g_ring.head)
    out[n++] = g_ring.ring[g_ring.tail++ % MAC_KPM_RING_SIZE];
  if (dropped_total)
    *dropped_total = g_ring.dropped;
  pthread_mutex_unlock(&g_ring.lock);
  return n;
}

void nr_mac_kpm_signal_shutdown(void)
{
  pthread_mutex_lock(&g_ring.lock);
  ensure_cond();
  g_ring.shutdown_seq++;
  pthread_cond_broadcast(&g_ring.cond);
  pthread_mutex_unlock(&g_ring.lock);
}
