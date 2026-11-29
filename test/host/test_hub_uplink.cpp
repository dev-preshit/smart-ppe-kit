// S7 uplink host tests (FR-50..FR-54, NFR-07; protocol spec 10, 10.1, 10.2; state machines U-01..U-08, W-01..W-06).
// Expected values come from the spec and SRS numbers (100 messages, 1 s .. 30 s, 5 s .. 30 s, 10 s, field names of 10.1),
// never from the code under test. Every JSON object is also written to build/uplink_samples.jsonl, which
// tools/tests/test_uplink_schema.py validates against tools/schema/uplink.schema.json (TC-51 step 1).
#include "ppe_test.h"
#include <stdio.h>
#include <string>
#include <vector>
#include "hub_uplink.h"
#include "hub_test_util.h"

static HubMsg umk(uint8_t type, uint32_t t_ms = 0) { HubMsg m; memset(&m, 0, sizeof m); m.type = type; m.vest_id = 1; m.t_ms = t_ms; return m; }

static std::string ujson(const HubUplinkItem& it, uint32_t now_ms) {
  char b[HUB_UPLINK_JSON_MAX];
  size_t n = hub_uplink_json(it, now_ms, "hub=0000abcd common=00001234 dirty=0", b, sizeof b);
  CHECK_EQ(n, strlen(b));
  if (n) {
    FILE* f = fopen("build/uplink_samples.jsonl", "a");
    if (f) { fprintf(f, "%s\n", b); fclose(f); }
  }
  return b;
}
static HubUplinkItem uitem(const HubMsg& m, uint32_t seq) { HubUplinkItem it; memset(&it, 0, sizeof it); it.m = m; it.seq = seq; return it; }

static void hub_adv_flags(uint8_t node, uint8_t state, uint32_t ctr, uint8_t flags, uint8_t out[21]) {
  ppe_packet_t pk; memset(&pk, 0, sizeof pk);
  pk.flags = flags; pk.vest_id = 1; pk.node_id = node; pk.state = state; pk.battery = 77; pk.counter = ctr;
  uint8_t payload[PPE_PAYLOAD_LEN]; ppe_encode_payload(pk, payload);
  CHECK(ppe_sign_payload(V_KEY, payload)); ppe_make_adv(payload, out);
}

// ---- TC-51 step 1: every msg_type with its detail object ------------------------------------------------------------
PPE_TEST(json_every_msg_type, "TC-51") {
  remove("build/uplink_samples.jsonl");
  HubMsg m = umk(HUB_MSG_PACKET, 1000);
  m.node_id = 3; m.node_state = HUB_NODE_WORN; m.battery = 80; m.flags = 0x60; m.counter = 4242;   // ver 1, EVENT
  CHECK(ujson(uitem(m, 7), 1012) == "{\"msg_type\":\"PACKET\",\"vest_id\":1,\"hub_seq\":7,\"age_ms\":12,\"node_id\":3,\"state\":\"WORN\","
                                    "\"pkt_type\":\"EVENT\",\"battery\":80,\"flags\":96,\"counter\":4242}");
  m.node_state = HUB_NODE_NOT_WORN; m.flags = 0x40; m.battery = 255;                                  // HEARTBEAT, battery n/a
  CHECK(ujson(uitem(m, 8), 1000) == "{\"msg_type\":\"PACKET\",\"vest_id\":1,\"hub_seq\":8,\"age_ms\":0,\"node_id\":3,\"state\":\"NOT_WORN\","
                                    "\"pkt_type\":\"HEARTBEAT\",\"battery\":255,\"flags\":64,\"counter\":4242}");
  m = umk(HUB_MSG_NODE_OFFLINE, 5000); m.node_id = 2; m.last_seen_age_s = 781;
  CHECK(ujson(uitem(m, 9), 5000) == "{\"msg_type\":\"NODE_OFFLINE\",\"vest_id\":1,\"hub_seq\":9,\"age_ms\":0,\"node_id\":2,\"state\":\"OFFLINE\","
                                    "\"detail\":{\"last_seen_age_s\":781}}");
  m = umk(HUB_MSG_NODE_REBOOT, 5000); m.node_id = 4; m.node_state = HUB_NODE_WORN; m.missed = 63;
  CHECK(ujson(uitem(m, 10), 5001) == "{\"msg_type\":\"NODE_REBOOT\",\"vest_id\":1,\"hub_seq\":10,\"age_ms\":1,\"node_id\":4,\"state\":\"WORN\","
                                     "\"detail\":{\"missed\":63}}");
  m = umk(HUB_MSG_COMPLIANCE, 5000); m.compliant = 0; m.nodes_not_ok = (1u << 2) | (1u << 5);
  CHECK(ujson(uitem(m, 11), 5000) == "{\"msg_type\":\"COMPLIANCE\",\"vest_id\":1,\"hub_seq\":11,\"age_ms\":0,\"state\":\"NON_COMPLIANT\","
                                     "\"detail\":{\"nodes_not_ok\":[2,5]}}");
  m.compliant = 1; m.nodes_not_ok = 0;
  CHECK(ujson(uitem(m, 12), 5000) == "{\"msg_type\":\"COMPLIANCE\",\"vest_id\":1,\"hub_seq\":12,\"age_ms\":0,\"state\":\"COMPLIANT\","
                                     "\"detail\":{\"nodes_not_ok\":[]}}");
  m = umk(HUB_MSG_COUNTER_ANOMALY, 5000); m.node_id = 1; m.counter = 10; m.last_counter = 500;
  CHECK(ujson(uitem(m, 13), 5000) == "{\"msg_type\":\"COUNTER_ANOMALY\",\"vest_id\":1,\"hub_seq\":13,\"age_ms\":0,\"node_id\":1,"
                                     "\"detail\":{\"received_counter\":10,\"last_counter\":500}}");
  m = umk(HUB_MSG_COUNTER_RESET, 5000); m.node_id = 5;
  CHECK(ujson(uitem(m, 14), 5000) == "{\"msg_type\":\"COUNTER_RESET\",\"vest_id\":1,\"hub_seq\":14,\"age_ms\":0,"
                                     "\"detail\":{\"scope\":\"node\",\"node_id\":5}}");
  m.node_id = 0;
  CHECK(ujson(uitem(m, 15), 5000) == "{\"msg_type\":\"COUNTER_RESET\",\"vest_id\":1,\"hub_seq\":15,\"age_ms\":0,\"detail\":{\"scope\":\"all\"}}");
  m = umk(HUB_MSG_HUB_BOOT, 400); m.reset_reason = 1;
  CHECK(ujson(uitem(m, 0), 3400) == "{\"msg_type\":\"HUB_BOOT\",\"vest_id\":1,\"hub_seq\":0,\"age_ms\":3000,"
                                    "\"detail\":{\"reset_reason\":\"POWERON\",\"fw\":\"hub=0000abcd common=00001234 dirty=0\"}}");
  const struct { uint8_t code; const char* name; } t[] = {
    {HUB_FAULT_SCAN_STALL, "SCAN_STALL"}, {HUB_FAULT_WDT_RESET, "WDT_RESET"}, {HUB_FAULT_NVS_READ, "NVS_READ"},
    {HUB_FAULT_NVS_WRITE, "NVS_WRITE"}, {HUB_FAULT_NO_KEY, "NO_KEY"}, {HUB_FAULT_GUARD, "GUARD"}, {HUB_FAULT_REGISTRY, "REGISTRY"}};
  for (unsigned i = 0; i < sizeof t / sizeof t[0]; i++) {
    m = umk(HUB_MSG_HUB_FAULT, 5000); m.fault_code = t[i].code;
    CHECK(ujson(uitem(m, 20 + i), 5000) == std::string("{\"msg_type\":\"HUB_FAULT\",\"vest_id\":1,\"hub_seq\":") + std::to_string(20 + i) +
                                           ",\"age_ms\":0,\"detail\":{\"code\":\"" + t[i].name + "\"}}");
  }
  HubUplinkItem it = uitem(umk(HUB_MSG_HUB_STATUS, 60000), 30);
  it.st.uptime_s = 60; it.st.buffer_fill = 3; it.st.dropped = 1; it.st.superseded = 2;
  it.st.nodes[0].state = HUB_NODE_WORN; it.st.nodes[0].battery = 90; it.st.nodes[0].flags = 0x40; it.st.nodes[0].last_seen_age_s = 12;
  it.st.nodes[1].state = HUB_NODE_NOT_WORN; it.st.nodes[2].state = HUB_NODE_OFFLINE; it.st.nodes[3].state = HUB_NODE_UNKNOWN;
  it.st.g.rx_total = 100; it.st.g.drop_len = 1; it.st.g.drop_ver = 2; it.st.g.drop_vest = 3; it.st.g.drop_node = 4; it.st.g.drop_state = 5;
  it.st.g.scan_quiet_60s = 6;
  it.st.c[4].hmac_fail = 7; it.st.c[4].dup_count = 8; it.st.c[4].replay_count = 9; it.st.c[4].gap_count = 10; it.st.c[4].accepted = 11;
  const std::string st = ujson(it, 60250);
  CHECK(st == "{\"msg_type\":\"HUB_STATUS\",\"vest_id\":1,\"hub_seq\":30,\"age_ms\":250,\"detail\":{\"uptime_s\":60,\"nodes\":["
              "{\"node_id\":1,\"state\":\"WORN\",\"battery\":90,\"flags\":64,\"last_seen_age_s\":12},"
              "{\"node_id\":2,\"state\":\"NOT_WORN\",\"battery\":0,\"flags\":0,\"last_seen_age_s\":0},"
              "{\"node_id\":3,\"state\":\"OFFLINE\",\"battery\":0,\"flags\":0,\"last_seen_age_s\":0},"
              "{\"node_id\":4,\"state\":\"UNKNOWN\",\"battery\":0,\"flags\":0,\"last_seen_age_s\":0},"
              "{\"node_id\":5,\"state\":\"UNKNOWN\",\"battery\":0,\"flags\":0,\"last_seen_age_s\":0}],"
              "\"diag\":{\"rx_total\":100,\"drop_len\":1,\"drop_ver\":2,\"drop_vest\":3,\"drop_node\":4,\"drop_state\":5,\"scan_quiet_60s\":6,"
              "\"nodes\":[{\"node_id\":1,\"hmac_fail\":0,\"dup_count\":0,\"replay_count\":0,\"gap_count\":0,\"accepted\":0},"
              "{\"node_id\":2,\"hmac_fail\":0,\"dup_count\":0,\"replay_count\":0,\"gap_count\":0,\"accepted\":0},"
              "{\"node_id\":3,\"hmac_fail\":0,\"dup_count\":0,\"replay_count\":0,\"gap_count\":0,\"accepted\":0},"
              "{\"node_id\":4,\"hmac_fail\":0,\"dup_count\":0,\"replay_count\":0,\"gap_count\":0,\"accepted\":0},"
              "{\"node_id\":5,\"hmac_fail\":7,\"dup_count\":8,\"replay_count\":9,\"gap_count\":10,\"accepted\":11}]},"
              "\"buffer_fill\":3,\"dropped\":1,\"superseded\":2}}");
  CHECK(st.size() < HUB_UPLINK_JSON_MAX);
  it.st.uptime_s = 0xFFFFFFFFu; it.st.g.rx_total = 0xFFFFFFFFu;   // largest values still fit the buffer
  for (int i = 0; i < 5; i++) { it.st.c[i].hmac_fail = it.st.c[i].dup_count = it.st.c[i].replay_count = it.st.c[i].gap_count = it.st.c[i].accepted = 0xFFFFFFFFu;
                                it.st.nodes[i].last_seen_age_s = 0xFFFFFFFFu; }
  CHECK(ujson(it, 0).size() > 0);
}

PPE_TEST(json_never_cut_and_age_wraps, "TC-51") {
  HubMsg m = umk(HUB_MSG_NODE_OFFLINE, 0xFFFFFF00u); m.node_id = 1;
  HubUplinkItem it = uitem(m, 1);
  char b[40];
  CHECK_EQ(hub_uplink_json(it, 0, "", b, sizeof b), 0);           // too small: nothing, never a cut object
  CHECK_EQ(b[0], 0);
  char big[HUB_UPLINK_JSON_MAX];
  CHECK(hub_uplink_json(it, 0x100u, "", big, sizeof big) > 0);    // age across the 32-bit wrap = 0x200 ms
  CHECK(strstr(big, "\"age_ms\":512,") != nullptr);
  it.m.type = 99;
  CHECK_EQ(hub_uplink_json(it, 0, "", big, sizeof big), 0);        // unknown type: not sent
  HubMsg bm = umk(HUB_MSG_HUB_BOOT); bm.reset_reason = 6;
  CHECK(hub_uplink_json(uitem(bm, 0), 0, "a\"b\\c", big, sizeof big) > 0);   // quote and backslash never break the object
  CHECK(strstr(big, "\"reset_reason\":\"TASK_WDT\",\"fw\":\"a?b?c\"") != nullptr);
  CHECK(std::string(hub_reset_reason_name(1)) == "POWERON"); CHECK(std::string(hub_reset_reason_name(3)) == "SW");
  CHECK(std::string(hub_reset_reason_name(4)) == "PANIC"); CHECK(std::string(hub_reset_reason_name(15)) == "CPU_LOCKUP");
  CHECK(std::string(hub_reset_reason_name(16)) == "OTHER");
}

// ---- FR-50 / spec 10.1: messages from the pipeline in generation order -------------------------------------------------
PPE_TEST(pipeline_results_become_messages_in_order, "TC-50") {
  HubPipeline h; FakeHubStore st; hub_boot(h, st, 0);
  HubUplinkQueue q;
  h.note_boot(1, 10);
  HubMsg out[HUB_UPLINK_COLLECT_MAX]; uint32_t seqs[HUB_UPLINK_COLLECT_MAX];
  CHECK_EQ(hub_uplink_collect(h, nullptr, 10, q, out, seqs, HUB_UPLINK_COLLECT_MAX), 1);
  CHECK_EQ(out[0].type, HUB_MSG_HUB_BOOT); CHECK_EQ(seqs[0], 0);                          // spec 10.2: HUB_BOOT is hub_seq 0
  uint32_t c[6] = {0, 100, 100, 100, 100, 100};
  for (uint8_t n = 1; n <= 4; n++) {                                                       // four WORN heartbeats: PACKET only
    HubResult r = hub_send(h, n, PPE_WORN, ++c[n], 1000u * n);
    CHECK_EQ(hub_uplink_collect(h, &r, 1000u * n, q, out, seqs, HUB_UPLINK_COLLECT_MAX), 1);
    CHECK_EQ(out[0].type, HUB_MSG_PACKET); CHECK_EQ(out[0].node_id, n); CHECK_EQ(out[0].node_state, HUB_NODE_WORN);
    CHECK_EQ(out[0].counter, c[n]); CHECK_EQ(out[0].battery, 90); CHECK_EQ(seqs[0], n);
  }
  uint8_t adv[21];                                                                         // node 5 boots WORN: the vest becomes COMPLIANT
  hub_adv_flags(5, PPE_WORN, 200, ppe_flags_make(PPE_EVENT, true, false, false), adv);
  HubResult r = h.process(adv, 21, true, 6000);
  CHECK_EQ(hub_uplink_collect(h, &r, 6000, q, out, seqs, HUB_UPLINK_COLLECT_MAX), 3);
  CHECK_EQ(out[0].type, HUB_MSG_PACKET); CHECK_EQ(out[1].type, HUB_MSG_NODE_REBOOT);     // PACKET then NODE_REBOOT (spec 10.1)
  CHECK_EQ(out[1].missed, 200 - 0 - 1);   // node 5 never sent before: L = 0 CHECK_EQ(out[1].node_state, HUB_NODE_WORN);
  CHECK_EQ(out[2].type, HUB_MSG_COMPLIANCE); CHECK_EQ(out[2].compliant, 1);                // the change it caused comes after it
  CHECK_EQ(seqs[0], 5); CHECK_EQ(seqs[1], 6); CHECK_EQ(seqs[2], 7);
  r = hub_send(h, 2, PPE_WORN, c[2], 7000);                                                // duplicate: nothing
  CHECK_EQ(hub_uplink_collect(h, &r, 7000, q, out, seqs, HUB_UPLINK_COLLECT_MAX), 0);
  r = hub_send(h, 2, PPE_WORN, 5, 8000);                                                   // replay: COUNTER_ANOMALY, rate limited 60 s
  CHECK_EQ(hub_uplink_collect(h, &r, 8000, q, out, seqs, HUB_UPLINK_COLLECT_MAX), 1);
  CHECK_EQ(out[0].type, HUB_MSG_COUNTER_ANOMALY); CHECK_EQ(out[0].counter, 5); CHECK_EQ(out[0].last_counter, c[2]);
  r = hub_send(h, 2, PPE_WORN, 6, 9000);
  CHECK_EQ(hub_uplink_collect(h, &r, 9000, q, out, seqs, HUB_UPLINK_COLLECT_MAX), 0);
  r = hub_send(h, 2, PPE_WORN, 7, 8000 + 60000);
  CHECK_EQ(hub_uplink_collect(h, &r, 68000, q, out, seqs, HUB_UPLINK_COLLECT_MAX), 1);
  CHECK_EQ(q.fill(), 10); CHECK_EQ(q.next_seq(), 10);
  for (uint32_t i = 0; i < q.fill(); i++) CHECK_EQ(q.seq_at(i), i);                         // FR-51: gap-free within the boot
  q.reset();                                                                               // a hub boot: hub_seq starts at 0 again
  h.note_boot(3, 0);
  CHECK_EQ(hub_uplink_collect(h, nullptr, 0, q, out, seqs, HUB_UPLINK_COLLECT_MAX), 1); CHECK_EQ(seqs[0], 0);
}

// ---- FR-52: buffer of 100, drop oldest, HUB_STATUS superseded -------------------------------------------------------
PPE_TEST(queue_100_drops_the_oldest, "TC-52") {
  HubUplinkQueue q;
  for (uint32_t i = 0; i < 150; i++) CHECK_EQ(q.push(umk(HUB_MSG_PACKET, i)), i);
  CHECK_EQ(q.fill(), 100); CHECK_EQ(q.dropped(), 50); CHECK_EQ(q.superseded(), 0);
  for (uint32_t i = 0; i < 100; i++) CHECK_EQ(q.seq_at(i), 50 + i);                         // the missing ones are exactly the oldest
  HubUplinkItem it;
  uint32_t expect = 50;
  while (q.begin_send(&it)) { CHECK_EQ(it.seq, expect); expect++; q.finish_send(true); }   // delivered in hub_seq order
  CHECK_EQ(expect, 150); CHECK_EQ(q.fill(), 0);
}

PPE_TEST(queue_one_status_superseded_at_the_tail, "TC-52") {
  HubUplinkQueue q; HubStatusSnap s; memset(&s, 0, sizeof s);
  q.push(umk(HUB_MSG_HUB_BOOT));                       // 0
  q.push_status(s, 1, 60000);                          // 1
  q.push(umk(HUB_MSG_PACKET));                         // 2
  q.push(umk(HUB_MSG_PACKET));                         // 3
  CHECK_EQ(q.push_status(s, 1, 120000), 4);            // 4 replaces 1
  CHECK_EQ(q.superseded(), 1); CHECK_EQ(q.dropped(), 0); CHECK_EQ(q.fill(), 4);
  CHECK_EQ(q.seq_at(0), 0); CHECK_EQ(q.seq_at(1), 2); CHECK_EQ(q.seq_at(2), 3); CHECK_EQ(q.seq_at(3), 4);
  CHECK_EQ(q.type_at(3), HUB_MSG_HUB_STATUS);
  int statuses = 0; for (uint32_t i = 0; i < q.fill(); i++) statuses += q.type_at(i) == HUB_MSG_HUB_STATUS;
  CHECK_EQ(statuses, 1);
  HubUplinkItem it;                                    // V12-08: counts of the generation time travel in the snapshot
  while (q.begin_send(&it) && it.m.type != HUB_MSG_HUB_STATUS) q.finish_send(true);
  CHECK_EQ(it.seq, 4); CHECK_EQ(it.st.superseded, 1); CHECK_EQ(it.st.dropped, 0); CHECK_EQ(it.st.buffer_fill, 3);
  q.finish_send(true);
  CHECK_EQ(q.fill(), 0);
}

PPE_TEST(queue_head_in_flight_is_never_dropped_or_superseded, "TC-52") {
  HubUplinkQueue q; HubStatusSnap s; memset(&s, 0, sizeof s);
  q.push_status(s, 1, 0);                              // 0 (status) is the head and goes in flight
  HubUplinkItem it;
  CHECK(q.begin_send(&it)); CHECK_EQ(it.seq, 0);
  CHECK(!q.begin_send(&it));                           // one send at a time
  q.push_status(s, 1, 60000);                          // 1: the in-flight one is not removed now
  CHECK_EQ(q.superseded(), 0); CHECK_EQ(q.fill(), 2);
  q.finish_send(false);                                // its POST failed: a newer one waits, so it is superseded now
  CHECK_EQ(q.superseded(), 1); CHECK_EQ(q.fill(), 1); CHECK_EQ(q.seq_at(0), 1);
  CHECK(q.begin_send(&it)); CHECK_EQ(it.seq, 1);       // the head is in flight while the buffer fills up
  for (uint32_t i = 0; i < 100; i++) q.push(umk(HUB_MSG_PACKET));   // 2..101
  CHECK_EQ(q.fill(), 100); CHECK_EQ(q.dropped(), 1);
  CHECK_EQ(q.seq_at(0), 1); CHECK_EQ(q.seq_at(1), 3);  // seq 2 went instead of the in-flight head
  q.finish_send(false);                                // failed: the head stays (U-04)
  CHECK_EQ(q.seq_at(0), 1); CHECK_EQ(q.fill(), 100);
  CHECK(q.begin_send(&it)); q.finish_send(true);       // delivered: popped (U-03)
  CHECK_EQ(q.seq_at(0), 3); CHECK_EQ(q.fill(), 99);
  q.finish_send(true);                                 // nothing in flight: no change
  CHECK_EQ(q.fill(), 99);
}

// TC-52 controlled setup on the host: hub at HEARTBEAT_S=3600, a 30 min outage with one HUB_STATUS every 60 s.
struct Outage { uint32_t dropped, superseded, generated; std::vector<uint32_t> delivered; std::vector<uint8_t> type_of_seq; };
static Outage outage(uint32_t events) {
  Outage o; HubUplinkQueue q; HubStatusSnap s; memset(&s, 0, sizeof s);
  o.type_of_seq.push_back(HUB_MSG_HUB_BOOT);
  q.push(umk(HUB_MSG_HUB_BOOT));
  HubUplinkItem it;
  CHECK(q.begin_send(&it)); q.finish_send(true);       // HUB_BOOT delivered before the outage
  o.delivered.push_back(it.seq);
  const uint32_t first = q.next_seq();
  uint32_t ev = 0;
  for (uint32_t t_s = 1; t_s <= 1800; t_s++) {        // 30 min, events spread evenly
    while (ev < events && ev * 1800u / events < t_s) { q.push(umk(HUB_MSG_PACKET, t_s * 1000u)); o.type_of_seq.push_back(HUB_MSG_PACKET); ev++; }
    if (t_s % 60u == 0) { q.push_status(s, 1, t_s * 1000u); o.type_of_seq.push_back(HUB_MSG_HUB_STATUS); }
  }
  o.generated = q.next_seq() - first;
  while (q.begin_send(&it)) { o.delivered.push_back(it.seq); q.finish_send(true); }   // uplink restored
  o.dropped = q.dropped(); o.superseded = q.superseded();
  return o;
}

PPE_TEST(outage_60_events_all_delivered_in_order, "TC-52") {
  Outage o = outage(60);
  CHECK_EQ(o.generated, 60 + 30);
  CHECK_EQ(o.dropped, 0); CHECK_EQ(o.superseded, 29);  // 30 statuses, only the last one stays
  for (size_t i = 1; i < o.delivered.size(); i++) CHECK(o.delivered[i] > o.delivered[i - 1]);
  uint32_t packets = 0; for (uint32_t x : o.delivered) packets += o.type_of_seq[x] == HUB_MSG_PACKET;
  CHECK_EQ(packets, 60);
  CHECK_EQ((o.generated + 1) - (uint32_t)o.delivered.size(), o.dropped + o.superseded);   // missing hub_seq = dropped + superseded
}

PPE_TEST(outage_120_events_dropped_equals_generated_minus_100, "TC-52") {
  Outage o = outage(120);
  CHECK_EQ(o.generated, 120 + 30);
  CHECK_EQ(o.dropped, (o.generated - o.superseded) - 100);   // FR-52: generated during the outage minus superseded, minus 100
  CHECK_EQ(o.dropped, 21);                                   // 150 generated, 29 superseded: 121 for 100 places
  CHECK_EQ((o.generated + 1) - (uint32_t)o.delivered.size(), o.dropped + o.superseded);
  for (size_t i = 1; i < o.delivered.size(); i++) CHECK(o.delivered[i] > o.delivered[i - 1]);
  std::vector<bool> seen(o.generated + 1, false); for (uint32_t x : o.delivered) seen[x] = true;
  uint32_t newest_missing_packet = 0, oldest_delivered_packet = 0xFFFFFFFFu, missing_packets = 0, missing_status = 0;
  for (uint32_t x = 1; x <= o.generated; x++) {
    if (o.type_of_seq[x] == HUB_MSG_PACKET) {
      if (seen[x]) { if (x < oldest_delivered_packet) oldest_delivered_packet = x; }
      else { newest_missing_packet = x; missing_packets++; }
    } else if (!seen[x]) missing_status++;
  }
  CHECK(newest_missing_packet < oldest_delivered_packet);    // the missing messages are exactly the oldest ones
  CHECK_EQ(missing_packets, 21);
  CHECK_EQ(missing_status, o.superseded);                    // 30 statuses: 29 superseded, the last one delivered
}

// ---- AS-16 timing: retry 1 s doubling to 30 s, reset on success; Wi-Fi 5 s doubling to 30 s, 10 s attempt ------------
PPE_TEST(retry_backoff_1s_doubling_to_30s, "TC-52") {
  HubUplinkSender s;
  CHECK(s.may_send(0, true)); CHECK(!s.may_send(0, false));            // U-06: paused without Wi-Fi
  const uint32_t want[] = {1000, 2000, 4000, 8000, 16000, 30000, 30000, 30000};
  uint32_t now = 0;
  for (unsigned i = 0; i < 8; i++) {
    CHECK_EQ(s.result(false, now), want[i]);
    CHECK(!s.may_send(now + want[i] - 1, true));
    CHECK(s.may_send(now + want[i], true));
    now += want[i];
  }
  CHECK_EQ(s.result(true, now), 0);                                     // U-03: reset on success
  CHECK(s.may_send(now, true));
  CHECK_EQ(s.result(false, now), 1000);
  s.wifi_restored();                                                    // U-07: resume at once
  CHECK(s.may_send(now, true));
}

PPE_TEST(wifi_fsm_timeout_backoff_and_link_loss, "TC-53") {
  HubWifiFsm w;
  CHECK_EQ(w.start(false, 0), HUB_WIFI_NONE); CHECK_EQ(w.state(), HUB_WIFI_DISABLED);           // W-01
  CHECK_EQ(w.step(100000, false, false), HUB_WIFI_NONE);
  CHECK_EQ(w.start(true, 0), HUB_WIFI_BEGIN); CHECK_EQ(w.state(), HUB_WIFI_CONNECTING);         // W-02
  uint32_t now = 0;
  const uint32_t want[] = {5000, 10000, 20000, 30000, 30000};
  for (unsigned i = 0; i < 5; i++) {                                                            // association never succeeds
    CHECK_EQ(w.step(now + 10000 - 1, false, false), HUB_WIFI_NONE);
    CHECK_EQ(w.step(now + 10000, false, false), HUB_WIFI_STOP);                                 // W-04: 10 s attempt
    CHECK_EQ(w.state(), HUB_WIFI_BACKOFF); CHECK_EQ(w.last_wait_ms(), want[i]);
    now += 10000;
    CHECK_EQ(w.step(now + want[i] - 1, false, false), HUB_WIFI_NONE);
    CHECK_EQ(w.step(now + want[i], false, false), HUB_WIFI_BEGIN);                              // W-05
    now += want[i];
  }
  CHECK_EQ(w.step(now + 50, false, true), HUB_WIFI_STOP);                                       // driver failure before 10 s
  CHECK_EQ(w.last_wait_ms(), 30000);
  now += 50 + 30000;
  CHECK_EQ(w.step(now, false, false), HUB_WIFI_BEGIN);
  CHECK_EQ(w.step(now + 3000, true, false), HUB_WIFI_NONE); CHECK_EQ(w.state(), HUB_WIFI_CONNECTED);   // W-03
  CHECK_EQ(w.step(now + 9000, true, false), HUB_WIFI_NONE);
  CHECK_EQ(w.step(now + 10000, false, false), HUB_WIFI_BEGIN); CHECK_EQ(w.state(), HUB_WIFI_CONNECTING);   // W-06
  CHECK_EQ(w.step(now + 20000, false, false), HUB_WIFI_STOP); CHECK_EQ(w.last_wait_ms(), 5000);   // backoff was reset by W-03
}

// ---- FR-54: HUB_STATUS content from the pipeline ----------------------------------------------------------------------
PPE_TEST(status_snapshot_fields, "TC-54") {
  HubPipeline h; FakeHubStore st; hub_boot(h, st, 0);
  hub_send(h, 1, PPE_WORN, 1, 1000, 88);
  hub_send(h, 1, PPE_WORN, 1, 1500, 88);               // duplicate
  hub_send(h, 3, PPE_NOT_WORN, 10, 2000, 55);          // gap 9
  uint8_t bad[21]; hub_adv(2, PPE_WORN, 5, bad); bad[20] ^= 1;
  h.process(bad, 21, true, 2500);                      // HMAC fail on node 2
  h.process(bad, 20, true, 2600);                      // drop_len
  HubStatusSnap s; hub_status_snapshot(h, 61999, &s);
  CHECK_EQ(s.uptime_s, 61);
  CHECK_EQ(s.nodes[0].state, HUB_NODE_WORN); CHECK_EQ(s.nodes[0].battery, 88); CHECK_EQ(s.nodes[0].last_seen_age_s, 60);
  CHECK_EQ(s.nodes[2].state, HUB_NODE_NOT_WORN); CHECK_EQ(s.nodes[2].battery, 55); CHECK_EQ(s.nodes[2].last_seen_age_s, 59);
  CHECK_EQ(s.nodes[4].state, HUB_NODE_UNKNOWN); CHECK_EQ(s.nodes[4].last_seen_age_s, 61);   // since boot
  CHECK_EQ(s.g.rx_total, 5); CHECK_EQ(s.g.drop_len, 1);
  CHECK_EQ(s.c[0].accepted, 1); CHECK_EQ(s.c[0].dup_count, 1); CHECK_EQ(s.c[2].gap_count, 9); CHECK_EQ(s.c[1].hmac_fail, 1);
  hub_status_snapshot(h, 500, &s);                     // a last_seen after the clock read is "just seen"
  CHECK_EQ(s.nodes[0].last_seen_age_s, 0);
  CHECK_EQ(s.buffer_fill, 0); CHECK_EQ(s.dropped, 0); CHECK_EQ(s.superseded, 0);
}
