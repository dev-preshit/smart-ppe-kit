// S7 uplink glue (Arduino): the buffer lock, the Wi-Fi + HTTP task, the serial lines. Logic is in src/hub_uplink.*.
// Lock order: the pipeline lock may be held while the uplink lock is taken (generation order = hub_seq order); the
// uplink task takes only the uplink lock and never holds it during Wi-Fi or HTTP calls (FR-53).
#pragma once
#include <stddef.h>
#include <stdint.h>
#include "src/hub_uplink.h"
#include "ppe_prov.h"

struct HubUplinkCfg {          // from NVS (S6 prov fields). pass and token are never printed.
  char ssid[PPE_PROV_SSID_MAX + 1];
  char pass[PPE_PROV_PASS_MAX + 1];
  char token[PPE_PROV_TOKEN_MAX + 1];
  uint8_t ip[4];
  uint16_t port;
  bool has_gw;
};

void hub_uplink_init();                                  // the buffer lock; before the first message (HUB_BOOT)
// Called with the pipeline lock held: moves the step's messages into the buffer (hub_uplink_collect). out/seqs get
// copies for print; returns the number moved.
uint32_t hub_uplink_collect_locked(HubPipeline& p, const HubResult* r, uint32_t now_ms, HubMsg* out, uint32_t* seqs, uint32_t max);
uint32_t hub_uplink_push_status_locked(const HubStatusSnap& s, uint8_t vest_id, uint32_t now_ms);   // U-08
void hub_uplink_print(const HubMsg* m, const uint32_t* seqs, uint32_t n);   // one "MSG ... hub_seq=N" line each, after the locks
// BUG-011: queues one finished line (max 223 bytes) for the printer task; never waits for the serial port. A line that
// does not fit is counted and reported in a later "MSGLOG dropped=N" line.
void hub_uplink_print_text(const char* s, size_t len);
// Starts the Wi-Fi + HTTP task (priority 1, below every hub task). cfg is copied; fw = identity text for HUB_BOOT.
void hub_uplink_start(const HubUplinkCfg& cfg, const char* fw);
void hub_uplink_print_state();                           // "UPLINK ..." line (dump)
