/*
 * SPDX-License-Identifier: LicenseRef-CSSL-1.0
 *
 * Fallback definitions for the MAC tap accessors the MAC-KPM SM calls.
 * The strong definitions are in ../../ran_func_mac_kpm.c, which needs the gNB
 * MAC and is therefore linked into L2_NR (see openair2/E3AP/CMakeLists.txt).
 * Binaries without a MAC (the PHY simulators) resolve these instead: no dApp
 * can subscribe there, and the stubs only keep the link step happy.
 */
#include "openair2/E3AP/ran_func_mac_kpm_types.h"

__attribute__((weak)) void nr_mac_kpm_set_enabled(bool enabled)
{
  (void)enabled;
}

__attribute__((weak)) size_t nr_mac_kpm_drain(mac_kpm_pdu_t *out, size_t max, uint64_t wait_ns, uint32_t *dropped_total)
{
  (void)out;
  (void)max;
  (void)wait_ns;
  if (dropped_total)
    *dropped_total = 0;
  return 0;
}

__attribute__((weak)) void nr_mac_kpm_signal_shutdown(void)
{
}
