// S7 uplink (FR-50..FR-54, NFR-07; protocol spec 10, 10.1, 10.2; state machines 2.7 W-01..W-06, 2.8 U-01..U-08).
// Pure C++, no Arduino, no RTOS: the glue (hub_uplink_task.cpp) adds the locks, Wi-Fi and HTTP.
//   - hub_result_msgs: PACKET / NODE_REBOOT / COUNTER_ANOMALY from a pipeline result (the S5 pipeline is unchanged)
//   - hub_status_snapshot: HUB_STATUS content taken at generation time (V12-08)
//   - HubUplinkQueue: 100 messages in hub_seq order, drop oldest, one waiting HUB_STATUS (superseded), in-flight head
//   - HubBackoff, HubUplinkSender (U-02..U-07), HubWifiFsm (W-01..W-06)
//   - hub_uplink_json: one JSON object per message (tools/schema/uplink.schema.json)
#pragma once
#include <stddef.h>
#include <stdint.h>
#include "hub_config.h"
#include "hub_msg.h"
#include "hub_pipeline.h"

#define HUB_UPLINK_DEPTH            100u     // FR-52, AS-12
#define HUB_STATUS_PERIOD_MS        60000u   // FR-54, U-08
#define HUB_HTTP_TIMEOUT_MS         2000u    // AS-16
#define HUB_RETRY_FIRST_MS          1000u    // AS-16, U-04: 1 s doubling, cap 30 s, reset on success
#define HUB_RETRY_CAP_MS            30000u
#define HUB_WIFI_FIRST_MS           5000u    // AS-16, W-04: 5 s doubling, cap 30 s
#define HUB_WIFI_CAP_MS             30000u
#define HUB_WIFI_CONNECT_TIMEOUT_MS 10000u   // W-04
#define HUB_UPLINK_JSON_MAX         1536u    // a HUB_STATUS is about 1.1 kB
#define HUB_UPLINK_TOKEN_HEADER     "X-PPE-Token"   // AS-09 names no header; S7 choice (S7_STATUS)
#define HUB_UPLINK_PATH             "/uplink"

// ---- messages from a pipeline result (spec 10.1: a BOOT=1 packet gives PACKET then NODE_REBOOT) -------------------
// ACCEPT -> PACKET (+ NODE_REBOOT when the flags carry BOOT). REPLAY with anomaly_report -> COUNTER_ANOMALY (rate limit
// of spec 6.2 is the pipeline's). Anything else -> none. Returns the number written to out (0..2).
uint32_t hub_result_msgs(const HubResult& r, uint8_t vest_id, uint32_t now_ms, HubMsg out[2]);

// ---- HUB_STATUS content (spec 10.1, 9.3) ---------------------------------------------------------------------------
struct HubStatusNode { uint8_t state, battery, flags; uint32_t last_seen_age_s; };
struct HubStatusSnap {
  uint32_t uptime_s;
  HubStatusNode nodes[HUB_NODE_SLOTS];       // index 0 = node 1
  HubGlobalCounters g;
  HubNodeCounters c[HUB_NODE_SLOTS];         // index 0 = node 1
  uint32_t buffer_fill, dropped, superseded; // filled by HubUplinkQueue::push_status at generation time (V12-08)
};
// uptime_s = now_ms / 1000 (the hub clock starts at boot). The queue fields are left 0.
void hub_status_snapshot(const HubPipeline& p, uint32_t now_ms, HubStatusSnap* out);

// ---- the buffer (U-01, U-01b, U-01c, U-02, U-03, U-04) -------------------------------------------------------------
struct HubUplinkItem {
  HubMsg m;
  uint32_t seq;          // hub_seq: 0 at boot (HUB_BOOT is pushed first), +1 per generated message
  HubStatusSnap st;      // valid when m.type == HUB_MSG_HUB_STATUS
};

class HubUplinkQueue {
 public:
  HubUplinkQueue();
  void reset();
  // U-01 / U-01b: assigns the next hub_seq; when 100 are held the oldest is dropped (dropped += 1). The head that is
  // being sent is never dropped (it may already be stored at the gateway); the next oldest goes instead.
  uint32_t push(const HubMsg& m);
  // U-01c: a waiting HUB_STATUS is removed (superseded += 1, its hub_seq goes missing) and the new one is appended at the
  // tail. buffer_fill, dropped and superseded are written into the snapshot here (generation time, V12-08). buffer_fill =
  // messages held before this one is added.
  uint32_t push_status(const HubStatusSnap& s, uint8_t vest_id, uint32_t now_ms);
  // U-02: copies the head and marks it in flight. False when empty or a send is already in flight.
  bool begin_send(HubUplinkItem* out);
  // U-03 (delivered: pop the head) or U-04 (keep it). A HUB_STATUS head that failed while a newer HUB_STATUS waits behind
  // it is removed as superseded (at most one HUB_STATUS waits).
  void finish_send(bool delivered);
  uint32_t fill() const { return n_; }
  uint32_t dropped() const { return dropped_; }
  uint32_t superseded() const { return superseded_; }
  uint32_t next_seq() const { return seq_; }
  bool in_flight() const { return in_flight_; }
  uint32_t seq_at(uint32_t i) const;           // hub_seq of the i-th held message (0 = head); for tests and the dump
  uint8_t type_at(uint32_t i) const;

 private:
  struct Slot { HubMsg m; uint32_t seq; };
  Slot ring_[HUB_UPLINK_DEPTH];
  uint32_t head_, n_, seq_, dropped_, superseded_;
  bool in_flight_;
  HubStatusSnap status_;                       // snapshot of the newest HUB_STATUS
  Slot& at(uint32_t i) { return ring_[(head_ + i) % HUB_UPLINK_DEPTH]; }
  const Slot& at(uint32_t i) const { return ring_[(head_ + i) % HUB_UPLINK_DEPTH]; }
  void remove_at(uint32_t i);
  void make_room();
};

// Moves every message of one pipeline step into the queue in generation order: first the messages of the result r (may
// be null: PACKET, NODE_REBOOT, COUNTER_ANOMALY), then the pipeline's own queue (COMPLIANCE, NODE_OFFLINE, HUB_BOOT,
// HUB_FAULT, COUNTER_RESET). The caller holds the pipeline lock and the queue lock. Up to max copies (with m.t_ms as
// generated) and their hub_seq go to out / seqs for the serial lines. Returns the number of messages moved.
#define HUB_UPLINK_COLLECT_MAX (HUB_MSG_QUEUE_DEPTH + 2u)
uint32_t hub_uplink_collect(HubPipeline& p, const HubResult* r, uint32_t now_ms, HubUplinkQueue& q, HubMsg* out, uint32_t* seqs,
                            uint32_t max);

// ---- backoff and the sender (U-04, U-05, U-06, U-07) ---------------------------------------------------------------
class HubBackoff {
 public:
  HubBackoff(uint32_t first_ms, uint32_t cap_ms) : first_(first_ms), cap_(cap_ms), cur_(first_ms) {}
  uint32_t next();                             // the wait to use now; the following one doubles, capped
  void reset() { cur_ = first_; }
  uint32_t current() const { return cur_; }
 private:
  uint32_t first_, cap_, cur_;
};

class HubUplinkSender {
 public:
  HubUplinkSender() : backoff_(HUB_RETRY_FIRST_MS, HUB_RETRY_CAP_MS), waiting_(false), retry_at_(0) {}
  bool may_send(uint32_t now_ms, bool wifi_up) const;   // U-02 / U-05: Wi-Fi up and no backoff running
  uint32_t result(bool ok, uint32_t now_ms);            // U-03: reset, 0. U-04: start the wait, returns it (ms)
  void wifi_restored() { waiting_ = false; }            // U-07: resume with the head at once
  uint32_t backoff_ms() const { return backoff_.current(); }
 private:
  HubBackoff backoff_;
  bool waiting_;
  uint32_t retry_at_;
};

enum HubWifiState { HUB_WIFI_DISABLED = 0, HUB_WIFI_CONNECTING, HUB_WIFI_CONNECTED, HUB_WIFI_BACKOFF };
enum HubWifiAction { HUB_WIFI_NONE = 0, HUB_WIFI_BEGIN, HUB_WIFI_STOP };
class HubWifiFsm {
 public:
  HubWifiFsm() : st_(HUB_WIFI_DISABLED), t0_(0), until_(0), backoff_(HUB_WIFI_FIRST_MS, HUB_WIFI_CAP_MS) {}
  HubWifiAction start(bool credentials, uint32_t now_ms);   // W-01 (DISABLED, NONE) or W-02 (CONNECTING, BEGIN)
  // associated: the station has an IP. failed: the driver reported a failed attempt (no AP, auth failure).
  // W-03 CONNECTING -> CONNECTED (backoff reset). W-04 failed or 10 s -> BACKOFF, STOP. W-05 -> CONNECTING, BEGIN.
  // W-06 CONNECTED, link lost -> CONNECTING, BEGIN.
  HubWifiAction step(uint32_t now_ms, bool associated, bool failed);
  HubWifiState state() const { return st_; }
  uint32_t last_wait_ms() const { return wait_; }
 private:
  HubWifiState st_;
  uint32_t t0_, until_, wait_ = 0;
  HubBackoff backoff_;
};

// ---- JSON (spec 10, 10.1) --------------------------------------------------------------------------------------------
// age_ms = now_ms - m.t_ms (U-02). fw = the firmware identity text for HUB_BOOT. Returns the length, or 0 when the
// object does not fit (never a cut object).
size_t hub_uplink_json(const HubUplinkItem& it, uint32_t now_ms, const char* fw, char* out, size_t cap);
const char* hub_reset_reason_name(uint32_t rr);   // esp_reset_reason_t number -> name (HUB_BOOT detail.reset_reason)
