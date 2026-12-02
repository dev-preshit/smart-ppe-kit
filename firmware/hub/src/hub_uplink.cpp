#include "hub_uplink.h"
#include <stdarg.h>
#include <stdio.h>
#include <string.h>
#include "ppe_proto.h"

// ---- messages from a pipeline result --------------------------------------------------------------------------------
uint32_t hub_result_msgs(const HubResult& r, uint8_t vest_id, uint32_t now_ms, HubMsg out[2]) {
  uint32_t n = 0;
  if (r.verdict == HUB_V_ACCEPT) {
    HubMsg m;
    memset(&m, 0, sizeof m);
    m.type = HUB_MSG_PACKET;
    m.vest_id = vest_id;
    m.node_id = r.node_id;
    m.node_state = (r.state == PPE_WORN) ? HUB_NODE_WORN : HUB_NODE_NOT_WORN;
    m.battery = r.battery;
    m.flags = r.flags;
    m.counter = r.counter;
    m.t_ms = now_ms;
    out[n++] = m;
    if (r.flags & PPE_FLAG_BOOT) {             // spec 8.2 / 10.1: a BOOT=1 packet is PACKET then NODE_REBOOT
      m.type = HUB_MSG_NODE_REBOOT;
      m.missed = r.missed;
      out[n++] = m;
    }
  } else if (r.verdict == HUB_V_REPLAY && r.anomaly_report) {
    HubMsg m;
    memset(&m, 0, sizeof m);
    m.type = HUB_MSG_COUNTER_ANOMALY;
    m.vest_id = vest_id;
    m.node_id = r.node_id;
    m.counter = r.counter;
    m.last_counter = r.last_counter;
    m.t_ms = now_ms;
    out[n++] = m;
  }
  return n;
}

// ---- HUB_STATUS snapshot --------------------------------------------------------------------------------------------
void hub_status_snapshot(const HubPipeline& p, uint32_t now_ms, HubStatusSnap* out) {
  memset(out, 0, sizeof *out);
  out->uptime_s = now_ms / 1000u;
  out->g = p.global();
  for (uint8_t id = 1; id <= HUB_NODE_SLOTS; id++) {
    const HubNode& n = p.node(id);
    HubStatusNode& s = out->nodes[id - 1];
    s.state = n.state;
    s.battery = n.battery;
    s.flags = n.flags;
    const int32_t diff = (int32_t)(now_ms - n.last_seen_ms);   // as tick(): a stamp after our clock read is "just seen"
    s.last_seen_age_s = diff > 0 ? (uint32_t)diff / 1000u : 0u;
    out->c[id - 1] = n.c;
  }
}

// ---- queue ------------------------------------------------------------------------------------------------------------
HubUplinkQueue::HubUplinkQueue() { reset(); }

void HubUplinkQueue::reset() {
  memset(ring_, 0, sizeof ring_);
  memset(&status_, 0, sizeof status_);
  head_ = n_ = seq_ = dropped_ = superseded_ = 0;
  in_flight_ = false;
}

uint32_t HubUplinkQueue::seq_at(uint32_t i) const { return i < n_ ? at(i).seq : 0; }
uint8_t HubUplinkQueue::type_at(uint32_t i) const { return i < n_ ? at(i).m.type : (uint8_t)HUB_MSG_NONE; }

void HubUplinkQueue::remove_at(uint32_t i) {
  if (i >= n_) return;
  if (i == 0) { head_ = (head_ + 1) % HUB_UPLINK_DEPTH; n_--; return; }
  for (uint32_t k = i + 1; k < n_; k++) at(k - 1) = at(k);
  n_--;
}

void HubUplinkQueue::make_room() {
  if (n_ < HUB_UPLINK_DEPTH) return;
  remove_at(in_flight_ ? 1u : 0u);          // U-01b: the oldest that is not being sent
  dropped_++;
}

uint32_t HubUplinkQueue::push(const HubMsg& m) {
  make_room();
  Slot& s = at(n_);
  s.m = m;
  s.seq = seq_++;
  n_++;
  return s.seq;
}

uint32_t HubUplinkQueue::push_status(const HubStatusSnap& snap, uint8_t vest_id, uint32_t now_ms) {
  for (uint32_t i = 0; i < n_; i++) {        // U-01c: at most one waiting HUB_STATUS
    if (at(i).m.type != HUB_MSG_HUB_STATUS) continue;
    if (i == 0 && in_flight_) continue;      // the one being sent is settled by finish_send
    remove_at(i);
    superseded_++;
    break;
  }
  make_room();
  status_ = snap;
  status_.buffer_fill = n_;
  status_.dropped = dropped_;
  status_.superseded = superseded_;
  HubMsg m;
  memset(&m, 0, sizeof m);
  m.type = HUB_MSG_HUB_STATUS;
  m.vest_id = vest_id;
  m.t_ms = now_ms;
  Slot& s = at(n_);
  s.m = m;
  s.seq = seq_++;
  n_++;
  return s.seq;
}

bool HubUplinkQueue::begin_send(HubUplinkItem* out) {
  if (!out || n_ == 0 || in_flight_) return false;
  const Slot& s = at(0);
  out->m = s.m;
  out->seq = s.seq;
  if (s.m.type == HUB_MSG_HUB_STATUS) out->st = status_;
  else memset(&out->st, 0, sizeof out->st);
  in_flight_ = true;
  return true;
}

void HubUplinkQueue::finish_send(bool delivered) {
  if (!in_flight_) return;
  in_flight_ = false;
  if (n_ == 0) return;
  if (delivered) { remove_at(0); return; }   // U-03
  if (at(0).m.type != HUB_MSG_HUB_STATUS) return;   // U-04: keep the head
  for (uint32_t i = 1; i < n_; i++) {
    if (at(i).m.type == HUB_MSG_HUB_STATUS) { remove_at(0); superseded_++; return; }   // a newer HUB_STATUS waits (U-01c)
  }
}

uint32_t hub_uplink_collect(HubPipeline& p, const HubResult* r, uint32_t now_ms, HubUplinkQueue& q, HubMsg* out, uint32_t* seqs,
                            uint32_t max) {
  HubMsg m[HUB_UPLINK_COLLECT_MAX];
  uint32_t n = r ? hub_result_msgs(*r, p.vest_id(), now_ms, m) : 0;
  n += p.take_messages(m + n, HUB_MSG_QUEUE_DEPTH);
  for (uint32_t i = 0; i < n; i++) {
    const uint32_t seq = q.push(m[i]);
    if (i < max && out) out[i] = m[i];
    if (i < max && seqs) seqs[i] = seq;
  }
  return n;
}

// ---- backoff, sender, Wi-Fi -------------------------------------------------------------------------------------------
uint32_t HubBackoff::next() {
  const uint32_t w = cur_;
  cur_ = (cur_ >= cap_ / 2u) ? cap_ : cur_ * 2u;
  return w;
}

bool HubUplinkSender::may_send(uint32_t now_ms, bool wifi_up) const {
  if (!wifi_up) return false;                                     // U-06: paused, the queue is kept
  return !waiting_ || (int32_t)(now_ms - retry_at_) >= 0;         // U-05
}

uint32_t HubUplinkSender::result(bool ok, uint32_t now_ms) {
  if (ok) { backoff_.reset(); waiting_ = false; return 0; }        // U-03
  const uint32_t w = backoff_.next();                              // U-04
  waiting_ = true;
  retry_at_ = now_ms + w;
  return w;
}

HubWifiAction HubWifiFsm::start(bool credentials, uint32_t now_ms) {
  backoff_.reset();
  if (!credentials) { st_ = HUB_WIFI_DISABLED; return HUB_WIFI_NONE; }   // W-01
  st_ = HUB_WIFI_CONNECTING;                                             // W-02
  t0_ = now_ms;
  return HUB_WIFI_BEGIN;
}

HubWifiAction HubWifiFsm::step(uint32_t now_ms, bool associated, bool failed) {
  switch (st_) {
    case HUB_WIFI_DISABLED: return HUB_WIFI_NONE;
    case HUB_WIFI_CONNECTING:
      if (associated) { st_ = HUB_WIFI_CONNECTED; backoff_.reset(); return HUB_WIFI_NONE; }   // W-03
      if (failed || (uint32_t)(now_ms - t0_) >= HUB_WIFI_CONNECT_TIMEOUT_MS) {               // W-04
        wait_ = backoff_.next();
        until_ = now_ms + wait_;
        st_ = HUB_WIFI_BACKOFF;
        return HUB_WIFI_STOP;
      }
      return HUB_WIFI_NONE;
    case HUB_WIFI_BACKOFF:
      if ((int32_t)(now_ms - until_) < 0) return HUB_WIFI_NONE;
      st_ = HUB_WIFI_CONNECTING;                                                              // W-05
      t0_ = now_ms;
      return HUB_WIFI_BEGIN;
    case HUB_WIFI_CONNECTED:
      if (associated) return HUB_WIFI_NONE;
      st_ = HUB_WIFI_CONNECTING;                                                              // W-06
      t0_ = now_ms;
      return HUB_WIFI_BEGIN;
  }
  return HUB_WIFI_NONE;
}

// ---- JSON -------------------------------------------------------------------------------------------------------------
const char* hub_reset_reason_name(uint32_t rr) {
  static const char* const k[] = {"UNKNOWN", "POWERON", "EXT", "SW", "PANIC", "INT_WDT", "TASK_WDT", "WDT",
                                  "DEEPSLEEP", "BROWNOUT", "SDIO", "USB", "JTAG", "EFUSE", "PWR_GLITCH", "CPU_LOCKUP"};
  return rr < sizeof k / sizeof k[0] ? k[rr] : "OTHER";
}

namespace {
struct JsonOut {
  char* p; size_t cap; size_t n; bool ok;
  void put(const char* fmt, ...) {
    if (!ok) return;
    va_list ap;
    va_start(ap, fmt);
    const int w = vsnprintf(p + n, cap - n, fmt, ap);
    va_end(ap);
    if (w < 0 || (size_t)w >= cap - n) { ok = false; return; }
    n += (size_t)w;
  }
};
const char* node_state_json(uint8_t s) {
  switch (s) {
    case HUB_NODE_WORN: return "WORN";
    case HUB_NODE_NOT_WORN: return "NOT_WORN";
    case HUB_NODE_OFFLINE: return "OFFLINE";
    default: return "UNKNOWN";
  }
}
// Text from NVS or the build (fw): only characters that need no JSON escaping are copied, others become '?'.
void put_safe_text(JsonOut& j, const char* s) {
  j.put("\"");
  for (; s && *s && j.ok; s++) {
    const char c = *s;
    j.put("%c", (c >= 0x20 && c < 0x7F && c != '"' && c != '\\') ? c : '?');
  }
  j.put("\"");
}
}  // namespace

size_t hub_uplink_json(const HubUplinkItem& it, uint32_t now_ms, const char* fw, char* out, size_t cap) {
  if (!out || cap == 0) return 0;
  JsonOut j = {out, cap, 0, true};
  const HubMsg& m = it.m;
  const unsigned long age = (unsigned long)(uint32_t)(now_ms - m.t_ms);
  const unsigned vest = (unsigned)m.vest_id;
  const unsigned long seq = (unsigned long)it.seq;
  const unsigned node = (unsigned)m.node_id;
  switch (m.type) {
    case HUB_MSG_PACKET:
      j.put("{\"msg_type\":\"PACKET\",\"vest_id\":%u,\"hub_seq\":%lu,\"age_ms\":%lu,\"node_id\":%u,\"state\":\"%s\",\"pkt_type\":\"%s\","
            "\"battery\":%u,\"flags\":%u,\"counter\":%lu}", vest, seq, age, node, node_state_json(m.node_state),
            (m.flags & PPE_FLAG_TYPE_EVENT) ? "EVENT" : "HEARTBEAT", (unsigned)m.battery, (unsigned)m.flags, (unsigned long)m.counter);
      break;
    case HUB_MSG_NODE_OFFLINE:
      j.put("{\"msg_type\":\"NODE_OFFLINE\",\"vest_id\":%u,\"hub_seq\":%lu,\"age_ms\":%lu,\"node_id\":%u,\"state\":\"OFFLINE\","
            "\"detail\":{\"last_seen_age_s\":%lu}}", vest, seq, age, node, (unsigned long)m.last_seen_age_s);
      break;
    case HUB_MSG_NODE_REBOOT:
      j.put("{\"msg_type\":\"NODE_REBOOT\",\"vest_id\":%u,\"hub_seq\":%lu,\"age_ms\":%lu,\"node_id\":%u,\"state\":\"%s\","
            "\"detail\":{\"missed\":%lu}}", vest, seq, age, node, node_state_json(m.node_state), (unsigned long)m.missed);
      break;
    case HUB_MSG_COMPLIANCE: {
      j.put("{\"msg_type\":\"COMPLIANCE\",\"vest_id\":%u,\"hub_seq\":%lu,\"age_ms\":%lu,\"state\":\"%s\",\"detail\":{\"nodes_not_ok\":[",
            vest, seq, age, m.compliant ? "COMPLIANT" : "NON_COMPLIANT");
      bool first = true;
      for (uint8_t id = 1; id <= HUB_NODE_SLOTS; id++) {
        if (!(m.nodes_not_ok & (1u << id))) continue;
        j.put(first ? "%u" : ",%u", (unsigned)id);
        first = false;
      }
      j.put("]}}");
      break;
    }
    case HUB_MSG_COUNTER_ANOMALY:
      j.put("{\"msg_type\":\"COUNTER_ANOMALY\",\"vest_id\":%u,\"hub_seq\":%lu,\"age_ms\":%lu,\"node_id\":%u,"
            "\"detail\":{\"received_counter\":%lu,\"last_counter\":%lu}}", vest, seq, age, node, (unsigned long)m.counter,
            (unsigned long)m.last_counter);
      break;
    case HUB_MSG_COUNTER_RESET:
      if (m.node_id)
        j.put("{\"msg_type\":\"COUNTER_RESET\",\"vest_id\":%u,\"hub_seq\":%lu,\"age_ms\":%lu,\"detail\":{\"scope\":\"node\",\"node_id\":%u}}",
              vest, seq, age, node);
      else
        j.put("{\"msg_type\":\"COUNTER_RESET\",\"vest_id\":%u,\"hub_seq\":%lu,\"age_ms\":%lu,\"detail\":{\"scope\":\"all\"}}", vest, seq, age);
      break;
    case HUB_MSG_HUB_BOOT:
      j.put("{\"msg_type\":\"HUB_BOOT\",\"vest_id\":%u,\"hub_seq\":%lu,\"age_ms\":%lu,\"detail\":{\"reset_reason\":\"%s\",\"fw\":", vest, seq,
            age, hub_reset_reason_name(m.reset_reason));
      put_safe_text(j, (fw && fw[0]) ? fw : HUB_FW_ID);
      j.put("}}");
      break;
    case HUB_MSG_HUB_FAULT:
      j.put("{\"msg_type\":\"HUB_FAULT\",\"vest_id\":%u,\"hub_seq\":%lu,\"age_ms\":%lu,\"detail\":{\"code\":\"%s\"}}", vest, seq, age,
            hub_fault_code_name(m.fault_code));
      break;
    case HUB_MSG_HUB_STATUS: {
      const HubStatusSnap& s = it.st;
      j.put("{\"msg_type\":\"HUB_STATUS\",\"vest_id\":%u,\"hub_seq\":%lu,\"age_ms\":%lu,\"detail\":{\"uptime_s\":%lu,\"nodes\":[", vest, seq,
            age, (unsigned long)s.uptime_s);
      for (uint8_t i = 0; i < HUB_NODE_SLOTS; i++) {
        const HubStatusNode& n = s.nodes[i];
        j.put("%s{\"node_id\":%u,\"state\":\"%s\",\"battery\":%u,\"flags\":%u,\"last_seen_age_s\":%lu}", i ? "," : "", (unsigned)(i + 1),
              node_state_json(n.state), (unsigned)n.battery, (unsigned)n.flags, (unsigned long)n.last_seen_age_s);
      }
      j.put("],\"diag\":{\"rx_total\":%lu,\"drop_len\":%lu,\"drop_ver\":%lu,\"drop_vest\":%lu,\"drop_node\":%lu,\"drop_state\":%lu,"
            "\"scan_quiet_60s\":%lu,\"nodes\":[", (unsigned long)s.g.rx_total, (unsigned long)s.g.drop_len, (unsigned long)s.g.drop_ver,
            (unsigned long)s.g.drop_vest, (unsigned long)s.g.drop_node, (unsigned long)s.g.drop_state, (unsigned long)s.g.scan_quiet_60s);
      for (uint8_t i = 0; i < HUB_NODE_SLOTS; i++) {
        const HubNodeCounters& c = s.c[i];
        j.put("%s{\"node_id\":%u,\"hmac_fail\":%lu,\"dup_count\":%lu,\"replay_count\":%lu,\"gap_count\":%lu,\"accepted\":%lu}", i ? "," : "",
              (unsigned)(i + 1), (unsigned long)c.hmac_fail, (unsigned long)c.dup_count, (unsigned long)c.replay_count,
              (unsigned long)c.gap_count, (unsigned long)c.accepted);
      }
      j.put("]},\"buffer_fill\":%lu,\"dropped\":%lu,\"superseded\":%lu}}", (unsigned long)s.buffer_fill, (unsigned long)s.dropped,
            (unsigned long)s.superseded);
      break;
    }
    default:
      j.ok = false;                          // unknown type: nothing is sent
      break;
  }
  if (!j.ok) { out[0] = 0; return 0; }
  return j.n;
}
