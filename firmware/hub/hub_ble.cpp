#include "hub_ble.h"
#include <NimBLEDevice.h>
#include "esp_timer.h"
#include "esp_system.h"
#include "hub_nvs.h"
#include "hub_motor_out.h"
#include "esp_task_wdt.h"
#include "src/hub_scan_supervisor.h"
#include "src/hub_msg.h"
#include "hub_uplink_task.h"
#ifdef PPE_TEST_HOOKS
#include "src/hub_dump.h"
#endif

// NimBLE host sync state. ble_hs_synced() is a C function inside the NimBLE host; NimBLEDevice::m_synced is private.
extern "C" int ble_hs_synced(void);

// HCI advertising report event type for ADV_NONCONN_IND (NimBLE hci_common.h: BLE_HCI_ADV_RPT_EVTYPE_NONCONN_IND).
// NimBLE-Arduino 2.5.1 without CONFIG_BT_NIMBLE_EXT_ADV (the default) hands the legacy event type to getAdvType().
static const uint8_t kEvtNonconnInd = 3;

struct RxEntry {
  uint64_t us;                  // esp_timer at callback entry (carried to the processing task, P-01)
  uint8_t  len;
  uint8_t  nonconn;
  uint8_t  data[HUB_RX_ADV_MAX];
};

static HubPipeline g_pipe;
static SemaphoreHandle_t g_pipe_mx = nullptr;
static QueueHandle_t g_rxq = nullptr;
static volatile uint32_t g_queue_full = 0, g_queue_max = 0;
static HubRxStats g_rx;
static HubScanSupervisor g_sup;

// ---- hub messages: S7 moves them into the uplink buffer under the pipeline lock (hub_seq in generation order, FR-50)
// and prints one serial line each (with hub_seq) after the lock is released (serial output takes milliseconds and holding
// the lock made the receive task wait, bench finding 2026-10-20).
struct MsgBatch { HubMsg m[HUB_UPLINK_COLLECT_MAX]; uint32_t seq[HUB_UPLINK_COLLECT_MAX]; uint32_t n; };
static void collect_locked(const HubResult* r, uint32_t now_ms, MsgBatch* b) {   // caller holds g_pipe_mx
  const uint32_t n = hub_uplink_collect_locked(g_pipe, r, now_ms, b->m, b->seq, HUB_UPLINK_COLLECT_MAX);
  b->n = n < HUB_UPLINK_COLLECT_MAX ? n : HUB_UPLINK_COLLECT_MAX;
}
static void emit_pending() {
  static MsgBatch b;                     // only from setup() and the serial handler (loop task)
  xSemaphoreTake(g_pipe_mx, portMAX_DELAY);
  collect_locked(nullptr, (uint32_t)(esp_timer_get_time() / 1000), &b);
  xSemaphoreGive(g_pipe_mx);
  hub_uplink_print(b.m, b.seq, b.n);
}
static volatile uint32_t g_scan_end_reason = 0, g_scan_end_count = 0;
#ifdef PPE_TEST_HOOKS
static volatile bool g_rxlog = false;          // default off (manager decision: keep it off during TC-72)
static volatile bool g_time = true;            // time stamp on every accepted packet
static volatile uint8_t g_forced_fail = 0;     // stall n: the next n restart attempts fail
#endif

RTC_NOINIT_ATTR static uint32_t g_rtc_magic;
RTC_NOINIT_ATTR static uint32_t g_rtc_fault;
static const uint32_t kRtcMagic = 0x50504530u;   // "PPE0"
static const uint32_t kFaultScanStall = 1;
#ifdef PPE_TEST_HOOKS
RTC_NOINIT_ATTR static uint32_t g_rtc_force_magic;
RTC_NOINIT_ATTR static uint32_t g_rtc_force;
static const uint32_t kForceMagic = 0x50464F31u;   // \"PFO1\"
#endif

// ---- BLE callback: copy and queue, nothing else (state machine P-01) -----------------------------------------
class RxScanCb : public NimBLEScanCallbacks {
 public:
  void onResult(const NimBLEAdvertisedDevice* d) override {
    RxEntry e;
    e.us = (uint64_t)esp_timer_get_time();
    const std::vector<uint8_t>& pl = d->getPayload();
    size_t n = pl.size();
    if (n > HUB_RX_ADV_MAX) n = HUB_RX_ADV_MAX;       // never 21, so the pipeline drops it as drop_len
    e.len = (uint8_t)n;
    e.nonconn = (d->getAdvType() == kEvtNonconnInd) ? 1 : 0;
    if (n) memcpy(e.data, pl.data(), n);
    if (xQueueSend(g_rxq, &e, 0) != pdTRUE) { g_queue_full = g_queue_full + 1; return; }
    UBaseType_t fill = uxQueueMessagesWaiting(g_rxq);
    if (fill > g_queue_max) g_queue_max = fill;
  }
  void onScanEnd(const NimBLEScanResults&, int reason) override {   // also fires when the host re-syncs
    g_scan_end_reason = (uint32_t)reason;
    g_scan_end_count = g_scan_end_count + 1;
  }
};
static RxScanCb g_cb;

// ---- processing -----------------------------------------------------------------------------------------------
static void log_result(const RxEntry& e, const HubResult& r, uint32_t now_ms) {
  (void)e;
#ifdef PPE_TEST_HOOKS
  if (g_time && r.verdict == HUB_V_ACCEPT) {   // BUG-011: formatted here (t_us read now), printed by the printer task
    char al[200];
    const int k = snprintf(al, sizeof al, "ACC t_ms=%lu t_us=%llu node=%u ctr=%lu state=%u batt=%u flags=0x%02X missed=%lu prev=%s now=%s\n",
                           (unsigned long)now_ms, (unsigned long long)esp_timer_get_time(), r.node_id, (unsigned long)r.counter, r.state,
                           r.battery, r.flags, (unsigned long)r.missed, hub_node_state_name(r.prev_state), r.state ? "WORN" : "NOT_WORN");
    if (k > 0) hub_uplink_print_text(al, (size_t)k < sizeof al ? (size_t)k : sizeof al - 1);
  }
#endif
  if (r.verdict == HUB_V_REPLAY && r.anomaly_report)
    Serial.printf("ANOMALY t_ms=%lu node=%u received=%lu last=%lu\n", (unsigned long)now_ms, r.node_id,
                  (unsigned long)r.counter, (unsigned long)r.last_counter);
}

static void process_entry(const RxEntry& e) {
#ifdef PPE_TEST_HOOKS
  if (g_rxlog) {          // before filtering, duplicates included; timestamp comes from the queue entry (P-01)
    char hex[2 * HUB_RX_ADV_MAX + 1];
    for (uint8_t i = 0; i < e.len; i++) snprintf(hex + 2 * i, 3, "%02x", e.data[i]);
    hex[2 * e.len] = 0;
    Serial.printf("RX,%llu,%s\n", (unsigned long long)e.us, hex);
  }
#endif
  uint32_t now_ms = (uint32_t)(esp_timer_get_time() / 1000);
  static MsgBatch batch;                 // rx task only
  xSemaphoreTake(g_pipe_mx, portMAX_DELAY);
  HubResult r = g_pipe.process(e.data, e.len, e.nonconn != 0, now_ms);
  const bool alert = g_pipe.alert_active();
  collect_locked(&r, now_ms, &batch);    // S7: PACKET (+ NODE_REBOOT), COUNTER_ANOMALY, then COMPLIANCE, in hub_seq order
  xSemaphoreGive(g_pipe_mx);
#ifdef PPE_TEST_HOOKS
  if (r.verdict == HUB_V_ACCEPT) hub_marker_pulse();                           // bench marker: the accepted-packet point
#endif
  if (r.verdict == HUB_V_ACCEPT) hub_motor_set_alert(alert);                  // X-R1: node FSM, compliance, then the motor decision
  if (r.verdict == HUB_V_ACCEPT) hub_persist_enqueue(r.node_id, r.counter);   // after dispatch, never inline
  uint32_t dt = (uint32_t)((uint64_t)esp_timer_get_time() - e.us);            // callback entry -> dispatched
  g_rx.count = g_rx.count + 1;
  g_rx.last_us = dt;
  if (dt > g_rx.max_us) g_rx.max_us = dt;
  if (dt > 10000u) g_rx.over_10ms = g_rx.over_10ms + 1;
  g_rx.sum_us = g_rx.sum_us + dt;
  log_result(e, r, now_ms);
  hub_uplink_print(batch.m, batch.seq, batch.n);      // serial lines after the timing above (TC-72)
}

// ---- offline tick (FR-27, spec 8.2): evaluated every HUB_TICK_MS, independent of the scan and of Wi-Fi ----------
static void tick_task(void*) {
  esp_task_wdt_add(NULL);                              // X-02
  uint32_t reported_write_fails = 0;
  static MsgBatch batch;                               // tick task only
  uint32_t next_status_ms = (uint32_t)(esp_timer_get_time() / 1000) + HUB_STATUS_PERIOD_MS;   // U-08: every 60 s from start
  TickType_t last = xTaskGetTickCount();
  for (;;) {
    vTaskDelayUntil(&last, pdMS_TO_TICKS(HUB_TICK_MS));
    esp_task_wdt_reset();
    xSemaphoreTake(g_pipe_mx, portMAX_DELAY);
    const uint32_t now_ms = (uint32_t)(esp_timer_get_time() / 1000);   // clock read inside the lock: no packet can be stamped after it
    g_pipe.tick(now_ms);
    for (uint32_t n = hub_motor_take_guard_trips(); n > 0; n--) g_pipe.note_fault(HUB_FAULT_GUARD, now_ms);   // M-05 -> HUB_FAULT (GUARD)
    const uint32_t wf = hub_persist_writes_failed();                                  // X-05: counted, RAM counters stay authoritative
    if (wf > reported_write_fails) { reported_write_fails = wf; g_pipe.note_fault(HUB_FAULT_NVS_WRITE, now_ms); }
    const bool alert = g_pipe.alert_active();
    collect_locked(nullptr, now_ms, &batch);           // NODE_OFFLINE, COMPLIANCE, HUB_FAULT
    uint32_t status_seq = 0;
    const bool status_now = (int32_t)(now_ms - next_status_ms) >= 0;
    if (status_now) {                                  // FR-54 / U-08: content taken now, independent of the Wi-Fi state
      static HubStatusSnap snap;
      hub_status_snapshot(g_pipe, now_ms, &snap);
      status_seq = hub_uplink_push_status_locked(snap, g_pipe.vest_id(), now_ms);
      next_status_ms += HUB_STATUS_PERIOD_MS;          // fixed 60 s grid, no drift from the tick
    }
    xSemaphoreGive(g_pipe_mx);
    hub_motor_set_alert(alert);                        // OFFLINE starts the alert, a node that recovered stops it
    hub_uplink_print(batch.m, batch.seq, batch.n);
    if (status_now) {                                  // BUG-011: through the printer task, in order with the other MSG lines
      char sl[80];
      const int k = snprintf(sl, sizeof sl, "MSG msg_type=HUB_STATUS vest_id=%u t_ms=%lu hub_seq=%lu\r\n", (unsigned)g_pipe.vest_id(),
                             (unsigned long)now_ms, (unsigned long)status_seq);
      if (k > 0) hub_uplink_print_text(sl, (size_t)k < sizeof sl ? (size_t)k : sizeof sl - 1);
    }
    if (status_now) Serial.printf("HEAP free=%lu min=%lu t_ms=%lu\r\n", (unsigned long)esp_get_free_heap_size(),   // NFR-08, SC-11
                                  (unsigned long)esp_get_minimum_free_heap_size(), (unsigned long)now_ms);
  }
}

static void rx_task(void*) {
  RxEntry e;
  for (;;) {
    if (xQueueReceive(g_rxq, &e, portMAX_DELAY) == pdTRUE) process_entry(e);
  }
}

// ---- scan supervisor (FR-21) --------------------------------------------------------------------------------
static bool scan_healthy() {
  return NimBLEDevice::getScan()->isScanning() && ble_hs_synced() != 0;
}

static bool scan_restart() {
#ifdef PPE_TEST_HOOKS
  if (g_forced_fail > 0) { g_forced_fail = g_forced_fail - 1; Serial.println("PPE_HOOK stall: restart attempt forced to fail"); return false; }
#endif
  NimBLEScan* s = NimBLEDevice::getScan();
  s->stop();
  bool ok = s->start(0, false, true);
  return ok && s->isScanning();
}

static void supervisor_task(void*) {
  TickType_t last = xTaskGetTickCount();
  for (;;) {
    vTaskDelayUntil(&last, pdMS_TO_TICKS(HUB_SCAN_POLL_MS));
    uint32_t now_ms = (uint32_t)(esp_timer_get_time() / 1000);
    bool healthy = scan_healthy();
    HubScanTick t = g_sup.tick(now_ms, healthy, hub_ble_adv_seen());
    if (t.quiet_hit) {
      xSemaphoreTake(g_pipe_mx, portMAX_DELAY);
      g_pipe.note_scan_quiet();
      xSemaphoreGive(g_pipe_mx);
      Serial.printf("SCAN quiet_60s t_ms=%lu (informational)\n", (unsigned long)now_ms);
    }
    if (t.action == HUB_SCAN_RESTART) {
      Serial.printf("SCAN restart #%lu t_ms=%lu synced=%d scanning=%d\n", (unsigned long)g_sup.restarts(),
                    (unsigned long)now_ms, ble_hs_synced() != 0, NimBLEDevice::getScan()->isScanning());
      bool ok = scan_restart();
      g_sup.restart_done((uint32_t)(esp_timer_get_time() / 1000), ok);
      Serial.printf("SCAN restart result=%s fails=%lu\n", ok ? "ok" : "failed", (unsigned long)g_sup.consecutive_fails());
    } else if (t.action == HUB_SCAN_REBOOT) {
      Serial.printf("SCAN reboot t_ms=%lu after %lu failed restarts\n", (unsigned long)now_ms,
                    (unsigned long)g_sup.consecutive_fails());
      Serial.flush();
      hub_motor_safe_off();            // M-08: output low before the restart
      g_rtc_magic = kRtcMagic;
      g_rtc_fault = kFaultScanStall;   // reported as HUB_FAULT (SCAN_STALL) after HUB_BOOT (X-07)
      delay(50);
      ESP.restart();
    }
  }
}

// ---- start ------------------------------------------------------------------------------------------------------
bool hub_ble_start(uint8_t vest_id, const uint8_t* key32, HubStore* store, bool params_ok) {
  uint8_t rtc_fault = 0;                               // X-07: the fault the previous run stored before it rebooted the chip
  if (g_rtc_magic == kRtcMagic) {
    rtc_fault = (uint8_t)g_rtc_fault;
    Serial.printf("BOOT previous run ended with fault code %lu (1 = scan stall reboot)\n", (unsigned long)g_rtc_fault);
    g_rtc_magic = 0;
  }
  const esp_reset_reason_t rr = esp_reset_reason();
  const bool wdt_reset = (rr == ESP_RST_TASK_WDT || rr == ESP_RST_INT_WDT || rr == ESP_RST_WDT);
  Serial.printf("BOOT reset_reason=%d\n", (int)rr);
  esp_task_wdt_config_t wcfg = {};                     // B-05: task watchdog started; a miss panics and resets (reason TASK_WDT)
  wcfg.timeout_ms = HUB_TWDT_MS; wcfg.idle_core_mask = 0; wcfg.trigger_panic = true;
  if (esp_task_wdt_reconfigure(&wcfg) != ESP_OK) esp_task_wdt_init(&wcfg);
  g_pipe_mx = xSemaphoreCreateMutex();
  g_rxq = xQueueCreate(HUB_RX_QUEUE_DEPTH, sizeof(RxEntry));
  if (!g_pipe_mx || !g_rxq) { Serial.println("ERROR queue or mutex allocation failed"); return false; }

  const bool key_ok = (key32 != nullptr);
  if (!(key_ok ? g_pipe.init(vest_id, key32) : g_pipe.init_no_key(vest_id))) { Serial.println("ERROR pipeline init refused"); return false; }
  bool reg = g_pipe.load_registry(store, (uint32_t)(esp_timer_get_time() / 1000));
  Serial.printf("BOOT registry_ok=%d accept_enabled=%d vest=0x%02X\n", reg, g_pipe.accept_enabled(), vest_id);
  for (uint8_t i = 1; i <= HUB_NODE_SLOTS; i++)
    Serial.printf("BOOT node %u last_counter=%lu state=%s\n", i, (unsigned long)g_pipe.node(i).last_counter,
                  hub_node_state_name(g_pipe.node(i).state));

  const uint32_t boot_ms = (uint32_t)(esp_timer_get_time() / 1000);
  hub_uplink_init();                                   // S7: the buffer exists before HUB_BOOT (hub_seq 0)
  g_pipe.note_boot((uint32_t)rr, boot_ms);              // B-05: HUB_BOOT first, then the faults of this start in the B-05 order
  HubBootInfo bi = {rtc_fault, wdt_reset, key_ok, reg, params_ok};
  uint8_t faults[4];
  for (uint32_t i = 0, n = hub_boot_faults(bi, faults); i < n; i++) g_pipe.note_fault(faults[i], boot_ms);
  emit_pending();                                      // HUB_BOOT and the fault lines go out at once (NO_KEY within 2 s of boot, B-04)
  if (!key_ok) hub_motor_set_key_fault(true);          // B-05c: the KEY_FAULT pattern from the first millisecond of the motor task
  hub_motor_start();                                   // motor task and the independent guard (output stays low until an alert)
  xTaskCreate(rx_task, "ppe_rx", 6144, nullptr, 10, nullptr);
  xTaskCreate(tick_task, "ppe_tick", 4096, nullptr, 4, nullptr);

  NimBLEDevice::init("");
  NimBLEScan* scan = NimBLEDevice::getScan();
  scan->setScanCallbacks(&g_cb, true);        // wantDuplicates: duplicate filtering OFF (S-01, TC-24 needs the copies)
  scan->setActiveScan(false);                 // passive: ADV_NONCONN_IND needs no scan response
  scan->setInterval(HUB_SCAN_INTERVAL_MS);
  scan->setWindow(HUB_SCAN_WINDOW_MS);
  scan->setMaxResults(0);                     // keep no result list, callbacks only
  bool ok = scan->start(0, false, true);      // duration 0 = scan until stopped
  g_sup.start((uint32_t)(esp_timer_get_time() / 1000), 0);
  Serial.printf("BOOT scan started=%d interval=%u ms window=%u ms\n", ok, (unsigned)HUB_SCAN_INTERVAL_MS, (unsigned)HUB_SCAN_WINDOW_MS);
  xTaskCreate(supervisor_task, "ppe_sup", 4096, nullptr, 3, nullptr);
  return ok;
}

void hub_apply_params(uint32_t heartbeat_s, uint32_t margin_s) {
  xSemaphoreTake(g_pipe_mx, portMAX_DELAY);
  const bool ok = g_pipe.set_offline_timing(heartbeat_s, margin_s);   // out of bounds: refused, the defaults stay
  xSemaphoreGive(g_pipe_mx);
  Serial.printf("BOOT params heartbeat_s=%lu margin_s=%lu %s\n", (unsigned long)heartbeat_s, (unsigned long)margin_s, ok ? "applied" : "REFUSED(out of bounds)");
}

bool hub_reset_counter(uint8_t node_id) {
  if (!g_pipe_mx) return false;
  xSemaphoreTake(g_pipe_mx, portMAX_DELAY);
  const bool ok = g_pipe.reset_counter(node_id, (uint32_t)(esp_timer_get_time() / 1000));
  // Queued under the lock: a packet accepted before the reset queued its value earlier (FIFO), one accepted after it
  // queues its value later, so NVS never ends lower than RAM.
  if (ok) for (uint8_t id = 1; id <= HUB_NODE_SLOTS; id++) if (!node_id || id == node_id) hub_persist_reset(id);
  xSemaphoreGive(g_pipe_mx);
  if (!ok) return false;
  emit_pending();                                      // MSG msg_type=COUNTER_RESET
  return true;
}

HubPipeline& hub_pipeline() { return g_pipe; }
void hub_pipeline_lock() { xSemaphoreTake(g_pipe_mx, portMAX_DELAY); }
void hub_pipeline_unlock() { xSemaphoreGive(g_pipe_mx); }
const HubRxStats& hub_rx_stats() { return g_rx; }
uint32_t hub_ble_queue_full() { return g_queue_full; }
uint32_t hub_ble_queue_fill() { return g_rxq ? (uint32_t)uxQueueMessagesWaiting(g_rxq) : 0; }
uint32_t hub_ble_queue_max_fill() { return g_queue_max; }
uint32_t hub_ble_adv_seen() { return g_pipe.global().rx_total + g_queue_full; }
uint32_t hub_ble_scan_restarts() { return g_sup.restarts(); }
uint32_t hub_ble_scan_consecutive_fails() { return g_sup.consecutive_fails(); }

#ifdef PPE_TEST_HOOKS
bool hub_hook_inject(const uint8_t* adv, size_t len) {
  if (!g_rxq || len > HUB_RX_ADV_MAX) return false;
  RxEntry e;
  e.us = (uint64_t)esp_timer_get_time();
  e.len = (uint8_t)len;
  e.nonconn = 1;                                   // injected packets look like ADV_NONCONN_IND
  if (len) memcpy(e.data, adv, len);
  if (xQueueSend(g_rxq, &e, 0) != pdTRUE) { g_queue_full = g_queue_full + 1; return false; }
  UBaseType_t fill = uxQueueMessagesWaiting(g_rxq);
  if (fill > g_queue_max) g_queue_max = fill;
  return true;
}

void hub_hook_stall(uint8_t n) {
  g_forced_fail = n;
  NimBLEDevice::getScan()->stop();                 // a real stall: no advertisements until a restart works
  Serial.printf("PPE_HOOK stall %u t_ms=%lu scan stopped\n", n, (unsigned long)(esp_timer_get_time() / 1000));
}

static void dump_emit(void*, const char* line) { Serial.println(line); }

void hub_hook_dump() {
  HubDumpExtra x;
  memset(&x, 0, sizeof x);
  const HubPersistStats& ps = hub_persist_stats();
  x.now_ms = (uint32_t)(esp_timer_get_time() / 1000);
  x.queue_fill = hub_ble_queue_fill(); x.queue_depth = HUB_RX_QUEUE_DEPTH;
  x.queue_max_fill = g_queue_max; x.queue_full = g_queue_full;
  x.persist_pending = hub_persist_pending(); x.persist_writes = ps.writes; x.persist_write_fails = hub_persist_writes_failed();
  x.persist_dropped = ps.queue_dropped; x.persist_last_us = ps.last_us; x.persist_max_us = ps.max_us;
  x.persist_avg_us = ps.writes ? (uint32_t)(ps.sum_us / ps.writes) : 0;
  x.proc_count = g_rx.count; x.proc_last_us = g_rx.last_us; x.proc_max_us = g_rx.max_us; x.proc_over_10ms = g_rx.over_10ms;
  x.proc_avg_us = g_rx.count ? (uint32_t)(g_rx.sum_us / g_rx.count) : 0;
  x.scan_restarts = g_sup.restarts(); x.scan_consecutive_fails = g_sup.consecutive_fails();
  // Copy the pipeline under the lock, print after releasing it. Serial output takes milliseconds, and holding the
  // lock during it made the receive task wait and inflated the processing time (bench finding, 2026-10-20).
  HubPipeline snap;
  xSemaphoreTake(g_pipe_mx, portMAX_DELAY);
  snap = g_pipe;
  xSemaphoreGive(g_pipe_mx);
  hub_dump_emit(snap, x, dump_emit, nullptr);
  hub_uplink_print_state();
}

static void set_timing(bool margin, uint32_t v) {
  xSemaphoreTake(g_pipe_mx, portMAX_DELAY);
  uint32_t hb = g_pipe.heartbeat_s(), mg = g_pipe.margin_s();
  if (margin) mg = v; else hb = v;
  bool ok = g_pipe.set_offline_timing(hb, mg);
  hb = g_pipe.heartbeat_s(); mg = g_pipe.margin_s();
  uint32_t to = g_pipe.offline_timeout_s();
  xSemaphoreGive(g_pipe_mx);
  Serial.printf("PPE_HOOK set %s %lu %s heartbeat_s=%lu margin_s=%lu offline_timeout_s=%lu t_ms=%lu\n", margin ? "margin" : "heartbeat",
                (unsigned long)v, ok ? "ok" : "REFUSED(out of bounds: heartbeat 60..3600, margin 0..300)", (unsigned long)hb,
                (unsigned long)mg, (unsigned long)to, (unsigned long)(esp_timer_get_time() / 1000));
}
void hub_hook_set_margin(uint32_t s) { set_timing(true, s); }
void hub_hook_set_heartbeat(uint32_t s) { set_timing(false, s); }

static void restart_with_force(uint32_t flag, const char* what) {
  Serial.printf("PPE_HOOK fault %s: restarting, the next start takes the fault path (one shot) t_ms=%lu\n", what,
                (unsigned long)(esp_timer_get_time() / 1000));
  Serial.flush();
  hub_motor_safe_off();                                // M-08
  g_rtc_force = flag;
  g_rtc_force_magic = kForceMagic;
  delay(50);
  ESP.restart();
}

static void wdt_fault_task(void*) {                    // subscribes to the task watchdog and never feeds it
  esp_task_wdt_add(NULL);
  Serial.printf("PPE_HOOK fault wdt: a task stopped feeding the watchdog, reset in about %lu ms t_ms=%lu\n", (unsigned long)HUB_TWDT_MS,
                (unsigned long)(esp_timer_get_time() / 1000));
  for (;;) vTaskDelay(pdMS_TO_TICKS(1000));
}

void hub_hook_fault(uint8_t which) {
  switch (which) {
    case 1: xTaskCreate(wdt_fault_task, "ppe_wdtf", 3072, nullptr, 2, nullptr); break;
    case 2: restart_with_force(HUB_FORCE_PARAMS, "nvs-read"); break;
    case 3: {
      hub_nvs_force_write_fail(1);
      xSemaphoreTake(g_pipe_mx, portMAX_DELAY);
      const uint32_t c = g_pipe.node(1).last_counter;
      xSemaphoreGive(g_pipe_mx);
      hub_persist_enqueue(1, c);                       // one write of an unchanged value: it fails, X-05 counts it and reports NVS_WRITE
      Serial.printf("PPE_HOOK fault nvs-write: the next NVS write fails t_ms=%lu\n", (unsigned long)(esp_timer_get_time() / 1000));
      break;
    }
    case 4: restart_with_force(HUB_FORCE_REGISTRY, "registry"); break;
    case 5: restart_with_force(HUB_FORCE_NO_KEY, "key"); break;
    case 6:
      hub_motor_fault_guard();
      Serial.printf("PPE_HOOK fault guard: while the motor is ON the pattern task stalls for 1.5 s (needs an active alert) t_ms=%lu\n",
                    (unsigned long)(esp_timer_get_time() / 1000));
      break;
    default: break;
  }
}

uint32_t hub_take_boot_forces() {
  uint32_t f = (g_rtc_force_magic == kForceMagic) ? g_rtc_force : 0;
  g_rtc_force_magic = 0;
  g_rtc_force = 0;
  return f;
}

void hub_hook_time_now() {
  Serial.printf("PPE_HOOK time t_ms=%lu t_us=%llu\n", (unsigned long)(esp_timer_get_time() / 1000), (unsigned long long)esp_timer_get_time());
}
void hub_hook_set_time(bool on) { g_time = on; Serial.printf("PPE_HOOK time %s\n", on ? "on" : "off"); }
void hub_hook_set_rxlog(bool on) { g_rxlog = on; Serial.printf("PPE_HOOK rxlog %s\n", on ? "on" : "off"); }
#endif
