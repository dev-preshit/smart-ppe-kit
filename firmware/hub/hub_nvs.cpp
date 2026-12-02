#include "hub_nvs.h"
#include "esp_timer.h"

static const char* const kNs = "ppehub";
static const char* const kKeys[HUB_NODE_SLOTS + 1] = {"", "lc1", "lc2", "lc3", "lc4", "lc5"};

#ifdef PPE_TEST_HOOKS
static volatile uint32_t g_force_write_fail = 0;
static volatile bool g_force_params_fail = false;
void hub_nvs_force_write_fail(uint32_t n) { g_force_write_fail = n; }
void hub_nvs_force_params_fail(bool on) { g_force_params_fail = on; }
#endif

bool HubNvsStore::begin() {
  open_ = prefs_.begin(kNs, false);   // read/write so the namespace exists on first boot
  return open_;
}

HubStoreResult HubNvsStore::read_last_counter(uint8_t node_id, uint32_t* value) {
  if (!open_ || node_id < 1 || node_id > HUB_NODE_SLOTS) return HUB_STORE_ERROR;
  if (!prefs_.isKey(kKeys[node_id])) return HUB_STORE_NOT_FOUND;
  *value = prefs_.getUInt(kKeys[node_id], 0);
  return HUB_STORE_OK;
}

bool HubNvsStore::read_params(uint32_t* heartbeat_s, uint32_t* margin_s, bool* found) {
  *found = false;
#ifdef PPE_TEST_HOOKS
  if (g_force_params_fail) return false;
#endif
  if (!open_) return false;
  *heartbeat_s = HUB_HEARTBEAT_S_DEFAULT;
  *margin_s = HUB_MARGIN_S_DEFAULT;
  if (prefs_.isKey("hb_s")) { *heartbeat_s = prefs_.getUInt("hb_s", 0); *found = true; }
  if (prefs_.isKey("margin_s")) { *margin_s = prefs_.getUInt("margin_s", 0); *found = true; }
  return true;
}

bool HubNvsStore::read_uplink(HubUplinkCfg* c) {
  memset(c, 0, sizeof *c);
  if (!open_) return false;
  if (prefs_.isKey("ssid")) prefs_.getString("ssid", c->ssid, sizeof c->ssid);
  if (prefs_.isKey("pass")) prefs_.getString("pass", c->pass, sizeof c->pass);
  if (prefs_.isKey("token")) prefs_.getString("token", c->token, sizeof c->token);
  c->has_gw = prefs_.isKey("gw_ip") && prefs_.isKey("gw_port") && prefs_.getBytes("gw_ip", c->ip, 4) == 4;
  if (c->has_gw) c->port = prefs_.getUShort("gw_port", 0);
  if (c->has_gw && c->port == 0) c->has_gw = false;
  return true;
}

bool HubNvsStore::read_prov(HubProvData* d) {
  memset(d, 0, sizeof *d);
  if (!open_) return false;
  d->vest = prefs_.getUChar("vest", 0);
  d->has_key = prefs_.isKey("key") && prefs_.getBytesLength("key") == sizeof d->key &&
               prefs_.getBytes("key", d->key, sizeof d->key) == sizeof d->key;   // never printed or logged
  if (!d->has_key) memset(d->key, 0, sizeof d->key);
  if (prefs_.isKey("ssid")) prefs_.getString("ssid", d->ssid, sizeof d->ssid);
  d->has_pass = prefs_.isKey("pass");
  d->has_gw = prefs_.isKey("gw_ip") && prefs_.isKey("gw_port") && prefs_.getBytes("gw_ip", d->ip, 4) == 4;
  if (d->has_gw) d->port = prefs_.getUShort("gw_port", 0);
  d->has_token = prefs_.isKey("token");
  d->has_hb = prefs_.isKey("hb_s");
  d->has_margin = prefs_.isKey("margin_s");
  d->hb_s = d->has_hb ? prefs_.getUInt("hb_s", 0) : HUB_HEARTBEAT_S_DEFAULT;
  d->margin_s = d->has_margin ? prefs_.getUInt("margin_s", 0) : HUB_MARGIN_S_DEFAULT;
  return true;
}

bool HubNvsStore::write_field(const ppe_prov_cmd_t& c) {
  if (!open_ || c.kind != PPE_PROV_SET) return false;
  switch (c.field) {
    case PPE_F_VEST:   return prefs_.putUChar("vest", (uint8_t)c.num) == 1;
    case PPE_F_KEY:    return prefs_.putBytes("key", c.key, PPE_KEY_LEN) == PPE_KEY_LEN;
    case PPE_F_SSID:   return prefs_.putString("ssid", c.text) == strlen(c.text);
    case PPE_F_PASS:   return prefs_.putString("pass", c.text) == strlen(c.text);
    case PPE_F_TOKEN:  return prefs_.putString("token", c.text) == strlen(c.text);
    case PPE_F_GW:     return prefs_.putBytes("gw_ip", c.ip, 4) == 4 && prefs_.putUShort("gw_port", c.port) == 2;
    case PPE_F_HB:     return prefs_.putUInt("hb_s", c.num) == sizeof(uint32_t);
    case PPE_F_MARGIN: return prefs_.putUInt("margin_s", c.num) == sizeof(uint32_t);
    default: return false;
  }
}

bool HubNvsStore::zero_last_counter(uint8_t node_id) {
  if (!open_ || node_id < 1 || node_id > HUB_NODE_SLOTS) return false;
  return prefs_.putUInt(kKeys[node_id], 0) == sizeof(uint32_t);
}

bool HubNvsStore::erase_all() {
  if (!open_) return false;
  return prefs_.clear();
}

bool HubNvsStore::write_last_counter(uint8_t node_id, uint32_t value) {
#ifdef PPE_TEST_HOOKS
  if (g_force_write_fail > 0) { g_force_write_fail = g_force_write_fail - 1; return false; }
#endif
  if (!open_ || node_id < 1 || node_id > HUB_NODE_SLOTS) return false;
  return prefs_.putUInt(kKeys[node_id], value) == sizeof(uint32_t);   // putUInt commits
}

struct PersistItem { uint8_t node_id; uint8_t reset; uint32_t counter; };   // reset = 1: reset-counter (FR-43)
static QueueHandle_t g_pq = nullptr;
static HubPersist g_persist;
static HubNvsStore* g_store = nullptr;
static HubPersistStats g_stats;

static void persist_task(void*) {
  PersistItem it;
  for (;;) {
    if (xQueueReceive(g_pq, &it, portMAX_DELAY) != pdTRUE) continue;
    if (it.reset) g_persist.reset(it.node_id); else g_persist.note(it.node_id, it.counter);
    while (xQueueReceive(g_pq, &it, 0) == pdTRUE) {     // coalesce, in queue order
      if (it.reset) g_persist.reset(it.node_id); else g_persist.note(it.node_id, it.counter);
    }
    uint8_t n; uint32_t c;
    while (g_persist.next(&n, &c)) {
      uint64_t t0 = esp_timer_get_time();
      bool ok = g_store->write_last_counter(n, c);
      uint32_t dt = (uint32_t)(esp_timer_get_time() - t0);
      g_stats.writes = g_stats.writes + 1;
      g_stats.last_us = dt;
      if (dt > g_stats.max_us) g_stats.max_us = dt;
      g_stats.sum_us = g_stats.sum_us + dt;
      g_persist.done(n, c, ok);
    }
  }
}

bool hub_persist_start(HubNvsStore* store) {
  g_store = store;
  g_pq = xQueueCreate(HUB_PERSIST_QUEUE_DEPTH, sizeof(PersistItem));
  if (!g_pq) return false;
  // Priority 1 = lowest above idle: never delays the BLE host or the rx task (brief story 2).
  return xTaskCreate(persist_task, "ppe_persist", 4096, nullptr, 1, nullptr) == pdPASS;
}

void hub_persist_enqueue(uint8_t node_id, uint32_t counter) {
  PersistItem it = {node_id, 0, counter};
  if (!g_pq || xQueueSend(g_pq, &it, 0) != pdTRUE) g_stats.queue_dropped = g_stats.queue_dropped + 1;
}

void hub_persist_reset(uint8_t node_id) {
  PersistItem it = {node_id, 1, 0};
  if (!g_pq || xQueueSend(g_pq, &it, pdMS_TO_TICKS(100)) != pdTRUE) g_stats.queue_dropped = g_stats.queue_dropped + 1;
}

const HubPersistStats& hub_persist_stats() { return g_stats; }
unsigned hub_persist_pending() { return g_persist.pending() + (g_pq ? (unsigned)uxQueueMessagesWaiting(g_pq) : 0u); }
uint32_t hub_persist_writes_failed() { return g_persist.writes_failed(); }
