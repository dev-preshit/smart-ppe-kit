// NVS glue for last_counter (Arduino only). The pure logic is in src/hub_persist.*, src/hub_pipeline.*.
#pragma once
#include <Arduino.h>
#include <Preferences.h>
#include "src/hub_pipeline.h"
#include "src/hub_persist.h"
#include "ppe_prov.h"
#include "hub_uplink_task.h"

// S6 provisioning data (FR-41), same namespace. Keys: vest, key (32 bytes), ssid, pass, gw_ip (4 bytes), gw_port, token,
// hb_s, margin_s. Secrets (key, pass, token) are never printed: show reports only whether they are set.
struct HubProvData {
  uint8_t vest;                 // 0 = not set
  bool has_key;
  uint8_t key[32];
  char ssid[PPE_PROV_SSID_MAX + 1];
  bool has_pass;
  bool has_gw;
  uint8_t ip[4];
  uint16_t port;
  bool has_token;
  bool has_hb, has_margin;
  uint32_t hb_s, margin_s;
};

// Preferences namespace "ppehub", keys lc1..lc5 (one uint32 per node, spec 6.2).
class HubNvsStore : public HubStore {
 public:
  bool begin();                                   // false = NVS not usable: registry stays disabled
  HubStoreResult read_last_counter(uint8_t node_id, uint32_t* value) override;
  bool write_last_counter(uint8_t node_id, uint32_t value) override;
  bool is_open() const { return open_; }
  // Non-critical parameters (S6 provisions them): HEARTBEAT_S and OFFLINE_MARGIN_S. found=false when absent (defaults apply).
  // false = NVS read error (X-03): the caller retries once and then continues with the compile-time defaults.
  // S6: each of the two keys is read on its own; a missing one keeps its default (360 / 60). found = at least one present.
  bool read_params(uint32_t* heartbeat_s, uint32_t* margin_s, bool* found);
  // S6 provisioning. read_prov never fails on a missing key (fields stay unset); false = NVS not open.
  bool read_prov(HubProvData* d);
  // S7: Wi-Fi and gateway fields for the uplink task (pass and token included: never printed). false = NVS not open.
  bool read_uplink(HubUplinkCfg* c);
  bool write_field(const ppe_prov_cmd_t& c);   // one validated field (PPE_PROV_SET); false = NVS write failed
  bool zero_last_counter(uint8_t node_id);    // reset-counter: lcN = 0 at once (the persist queue also gets a reset item)
  bool erase_all();                            // factory-reset: every key of the namespace (provisioning, registry, params)
 private:
  Preferences prefs_;
  bool open_ = false;
};

struct HubPersistStats {          // measured around every NVS write (brief story 2, TC-72)
  volatile uint32_t writes;       // writes attempted
  volatile uint32_t last_us, max_us;
  volatile uint64_t sum_us;
  volatile uint32_t queue_dropped;   // enqueue failed because the writer queue was full
};

bool hub_persist_start(HubNvsStore* store);                    // queue + low-priority writer task
void hub_persist_enqueue(uint8_t node_id, uint32_t counter);   // non-blocking, safe from the rx task
void hub_persist_reset(uint8_t node_id);                       // reset-counter: FIFO after every earlier accepted packet
const HubPersistStats& hub_persist_stats();
unsigned hub_persist_pending();
uint32_t hub_persist_writes_failed();

#ifdef PPE_TEST_HOOKS
void hub_nvs_force_write_fail(uint32_t n);     // the next n writes fail (TC-30 fault nvs-write)
void hub_nvs_force_params_fail(bool on);       // read_params fails until the next boot clears it (TC-30 fault nvs-read)
#endif
