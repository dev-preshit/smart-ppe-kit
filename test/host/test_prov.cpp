// S6 host tests: serial provisioning parser (FR-40, FR-41, FR-46), hub reset-counter (FR-43) and the unprovisioned hub
// (B-04). Expected values come from the SRS 1.2 acceptance criteria, protocol spec 1.1 section 1.1 bounds, the TC-40 / TC-41
// step 3 out-of-range lists and the Appendix A test key (gen_vectors). The bench runs are separate.
#include <string>
#include "ppe_test.h"
#include "ppe_prov.h"
#include "hub_test_util.h"
#include "hub_persist.h"
#include "hub_msg.h"

static std::string key_hex(const uint8_t* k, size_t n) {
  static const char* d = "0123456789abcdef";
  std::string s;
  for (size_t i = 0; i < n; i++) { s += d[k[i] >> 4]; s += d[k[i] & 15]; }
  return s;
}

static ppe_prov_kind_t node(const std::string& l, ppe_prov_cmd_t* c) { return ppe_prov_parse(PPE_PROV_ROLE_NODE, l.c_str(), c); }
static ppe_prov_kind_t hub(const std::string& l, ppe_prov_cmd_t* c) { return ppe_prov_parse(PPE_PROV_ROLE_HUB, l.c_str(), c); }

PPE_TEST(prov_node_fields_in_bounds_are_accepted, "TC-40") {
  const struct { const char* line; ppe_prov_field_t f; uint32_t v; } ok[] = {
    {"prov node 1", PPE_F_NODE, 1}, {"prov node 5", PPE_F_NODE, 5}, {"prov vest 1", PPE_F_VEST, 1}, {"prov vest 254", PPE_F_VEST, 254},
    {"prov settle 0", PPE_F_SETTLE, 0}, {"prov settle 1000", PPE_F_SETTLE, 1000}, {"prov grace 1", PPE_F_GRACE, 1},
    {"prov grace 120", PPE_F_GRACE, 120}, {"prov hb 60", PPE_F_HB, 60}, {"prov hb 3600", PPE_F_HB, 3600},
    {"prov baseline 0", PPE_F_BASELINE, 0}, {"prov baseline 4294967279", PPE_F_BASELINE, 4294967279u},
    {"  prov   grace   10 \r\n", PPE_F_GRACE, 10}};
  for (unsigned i = 0; i < sizeof ok / sizeof ok[0]; i++) {
    ppe_prov_cmd_t c;
    CHECK_EQ(node(ok[i].line, &c), PPE_PROV_SET); CHECK_EQ(c.field, ok[i].f); CHECK_EQ(c.num, ok[i].v);
  }
}

PPE_TEST(prov_node_tc40_step3_out_of_range_values_are_rejected, "TC-40") {
  // TC-40 step 3: node_id 0 and 6, vest_id 0 and 255, SETTLE_MS 1001, GRACE_S 0 and 121, HEARTBEAT_S 59 and 3601.
  const char* bad[] = {"prov node 0", "prov node 6", "prov vest 0", "prov vest 255", "prov settle 1001", "prov grace 0",
                       "prov grace 121", "prov hb 59", "prov hb 3601",
                       "prov baseline 4294967280", "prov baseline 4294967296", "prov node -1", "prov node 1x", "prov node",
                       "prov node 1 2", "prov grace 99999999999", "prov margin 10", "prov ssid x", "prov colour 3", "prov"};
  for (unsigned i = 0; i < sizeof bad / sizeof bad[0]; i++) {
    ppe_prov_cmd_t c;
    CHECK_EQ(node(bad[i], &c), PPE_PROV_ERROR); CHECK(c.err != nullptr);
  }
}

PPE_TEST(prov_key_must_be_exactly_32_bytes, "TC-40") {
  std::string k = key_hex(V_KEY, 32);
  ppe_prov_cmd_t c;
  CHECK_EQ(node("prov key " + k, &c), PPE_PROV_SET); CHECK_EQ(c.field, PPE_F_KEY); CHECK_MEM(c.key, V_KEY, 32);
  std::string upper = k; for (size_t i = 0; i < upper.size(); i++) upper[i] = (char)toupper(upper[i]);
  CHECK_EQ(node("prov key " + upper, &c), PPE_PROV_SET); CHECK_MEM(c.key, V_KEY, 32);
  CHECK_EQ(hub("prov key " + k, &c), PPE_PROV_SET); CHECK_MEM(c.key, V_KEY, 32);
  // TC-40 step 3: keys of 31 and 33 bytes; also odd length and a non-hex digit.
  CHECK_EQ(node("prov key " + k.substr(0, 62), &c), PPE_PROV_ERROR);
  CHECK_EQ(node("prov key " + k + "00", &c), PPE_PROV_ERROR);
  CHECK_EQ(node("prov key " + k.substr(0, 63), &c), PPE_PROV_ERROR);
  std::string g = k; g[10] = 'g';
  CHECK_EQ(node("prov key " + g, &c), PPE_PROV_ERROR);
  CHECK_EQ(node("prov key " + k.substr(0, 32) + " " + k.substr(32), &c), PPE_PROV_ERROR);
  uint8_t zero[32] = {0};
  CHECK_MEM(c.key, zero, 32);                                       // a rejected key leaves no bytes behind
}

PPE_TEST(prov_error_text_never_contains_the_value, "TC-42") {
  std::string k = key_hex(V_KEY, 32);
  ppe_prov_cmd_t c;
  CHECK_EQ(hub("prov key " + k.substr(0, 62), &c), PPE_PROV_ERROR);
  CHECK(strstr(c.err, k.substr(0, 8).c_str()) == nullptr);
  CHECK_EQ(hub("prov pass short", &c), PPE_PROV_ERROR);
  CHECK(strstr(c.err, "short") == nullptr);
  CHECK(ppe_prov_field_secret(PPE_F_KEY)); CHECK(ppe_prov_field_secret(PPE_F_PASS)); CHECK(ppe_prov_field_secret(PPE_F_TOKEN));
  CHECK(!ppe_prov_field_secret(PPE_F_SSID)); CHECK(!ppe_prov_field_secret(PPE_F_VEST));
  CHECK_EQ(hub("prov key " + k, &c), PPE_PROV_SET);
  ppe_prov_wipe(&c);
  uint8_t zero[32] = {0};
  CHECK_MEM(c.key, zero, 32);
}

PPE_TEST(prov_hub_fields_in_bounds_are_accepted, "TC-41") {
  ppe_prov_cmd_t c;
  CHECK_EQ(hub("prov vest 1", &c), PPE_PROV_SET); CHECK_EQ(c.num, 1);
  CHECK_EQ(hub("prov hb 60", &c), PPE_PROV_SET); CHECK_EQ(c.field, PPE_F_HB); CHECK_EQ(c.num, 60);
  CHECK_EQ(hub("prov margin 0", &c), PPE_PROV_SET); CHECK_EQ(c.field, PPE_F_MARGIN); CHECK_EQ(c.num, 0);
  CHECK_EQ(hub("prov margin 300", &c), PPE_PROV_SET); CHECK_EQ(c.num, 300);
  CHECK_EQ(hub("prov ssid ppe test net", &c), PPE_PROV_SET); CHECK_EQ(c.field, PPE_F_SSID); CHECK(!strcmp(c.text, "ppe test net"));
  CHECK_EQ(hub("prov pass 12345678", &c), PPE_PROV_SET); CHECK(!strcmp(c.text, "12345678"));
  CHECK_EQ(hub("prov token abc-123_XYZ", &c), PPE_PROV_SET); CHECK(!strcmp(c.text, "abc-123_XYZ"));
  CHECK_EQ(hub("prov gw 192.168.1.10:8080", &c), PPE_PROV_SET); CHECK_EQ(c.field, PPE_F_GW);
  CHECK_EQ(c.ip[0], 192); CHECK_EQ(c.ip[1], 168); CHECK_EQ(c.ip[2], 1); CHECK_EQ(c.ip[3], 10); CHECK_EQ(c.port, 8080);
  CHECK_EQ(hub("prov gw 10.0.0.1:65535", &c), PPE_PROV_SET); CHECK_EQ(c.port, 65535);
  std::string ssid32(32, 's'), pass63(63, 'p'), tok64(64, 't');
  CHECK_EQ(hub("prov ssid " + ssid32, &c), PPE_PROV_SET);
  CHECK_EQ(hub("prov pass " + pass63, &c), PPE_PROV_SET);
  CHECK_EQ(hub("prov token " + tok64, &c), PPE_PROV_SET);
}

PPE_TEST(prov_hub_tc41_step3_out_of_range_values_are_rejected, "TC-41") {
  // TC-41 step 3: vest_id 0 and 255, HEARTBEAT_S 59 and 3601, OFFLINE_MARGIN_S 301, bad IP, empty token.
  const char* bad[] = {"prov vest 0", "prov vest 255", "prov hb 59", "prov hb 3601", "prov margin 301", "prov gw 192.168.1.256:80",
                       "prov gw 192.168.1:80", "prov gw 192.168.1.1", "prov gw 192.168.1.1:0", "prov gw 192.168.1.1:65536",
                       "prov gw 0.0.0.0:80", "prov gw 255.255.255.255:80", "prov gw 1.2.3.4.5:80", "prov gw a.b.c.d:80",
                       "prov gw 1.2.3.4:80x", "prov gw 1234.2.3.4:80", "prov token", "prov token a b", "prov pass 1234567",
                       "prov ssid", "prov node 1", "prov grace 10", "prov settle 0", "prov baseline 0"};
  for (unsigned i = 0; i < sizeof bad / sizeof bad[0]; i++) { ppe_prov_cmd_t c; CHECK_EQ(hub(bad[i], &c), PPE_PROV_ERROR); }
  std::string ssid33(33, 's'), pass64(64, 'p'), tok65(65, 't');
  ppe_prov_cmd_t c;
  CHECK_EQ(hub("prov ssid " + ssid33, &c), PPE_PROV_ERROR);
  CHECK_EQ(hub("prov pass " + pass64, &c), PPE_PROV_ERROR);
  CHECK_EQ(hub("prov token " + tok65, &c), PPE_PROV_ERROR);
  CHECK_EQ(hub("prov ssid a\tb", &c), PPE_PROV_ERROR);              // control character
  CHECK_EQ(hub("prov ssid " + std::string(200, 'x'), &c), PPE_PROV_ERROR);   // overlong line
}

PPE_TEST(prov_show_restart_and_unknown_words, "TC-40") {
  ppe_prov_cmd_t c;
  CHECK_EQ(node("prov show", &c), PPE_PROV_SHOW); CHECK_EQ(hub("prov show", &c), PPE_PROV_SHOW);
  CHECK_EQ(node("prov restart", &c), PPE_PROV_RESTART); CHECK_EQ(hub("prov restart\r", &c), PPE_PROV_RESTART);
  CHECK_EQ(node("prov show all", &c), PPE_PROV_ERROR);
  CHECK_EQ(node("show", &c), PPE_PROV_NOT_MINE);                    // test hooks stay reachable in test builds
  CHECK_EQ(node("ident set 1 1", &c), PPE_PROV_NOT_MINE);
  CHECK_EQ(hub("dump", &c), PPE_PROV_NOT_MINE);
  CHECK_EQ(hub("", &c), PPE_PROV_NOT_MINE);
  CHECK_EQ(node("provision node 1", &c), PPE_PROV_NOT_MINE);
}

PPE_TEST(factory_reset_needs_the_word_confirm, "TC-46") {
  ppe_prov_cmd_t c;
  CHECK_EQ(node("factory-reset CONFIRM", &c), PPE_PROV_FACTORY_RESET);
  CHECK_EQ(hub(" factory-reset   CONFIRM \r\n", &c), PPE_PROV_FACTORY_RESET);
  const char* bad[] = {"factory-reset", "factory-reset confirm", "factory-reset CONFIRMED", "factory-reset CONFIRM now",
                       "factory-reset yes", "factory-reset  "};
  for (unsigned i = 0; i < sizeof bad / sizeof bad[0]; i++) {
    CHECK_EQ(node(bad[i], &c), PPE_PROV_ERROR); CHECK_EQ(hub(bad[i], &c), PPE_PROV_ERROR);
  }
}

PPE_TEST(reset_counter_parser_hub_only, "TC-43") {
  ppe_prov_cmd_t c;
  for (uint32_t id = 1; id <= 5; id++) {
    CHECK_EQ(hub("reset-counter " + std::to_string(id), &c), PPE_PROV_RESET_COUNTER); CHECK_EQ(c.num, id);
  }
  CHECK_EQ(hub("reset-counter all", &c), PPE_PROV_RESET_COUNTER); CHECK_EQ(c.num, 0);
  const char* bad[] = {"reset-counter", "reset-counter 0", "reset-counter 6", "reset-counter ALL", "reset-counter 1 2", "reset-counter x"};
  for (unsigned i = 0; i < sizeof bad / sizeof bad[0]; i++) CHECK_EQ(hub(bad[i], &c), PPE_PROV_ERROR);
  CHECK_EQ(node("reset-counter 1", &c), PPE_PROV_ERROR);
}

PPE_TEST(reset_counter_lets_a_replaced_node_in_and_reports_counter_reset, "TC-43") {
  // FR-43 AC: a replaced node (counter 1) is dropped and flagged until the command is run, then accepted.
  FakeHubStore st; HubPipeline h; hub_boot(h, st);
  CHECK_EQ(hub_send(h, 3, PPE_WORN, 500, 1000).verdict, HUB_V_ACCEPT);
  hub_drain(h);
  HubResult r = hub_send(h, 3, PPE_WORN, 1, 2000);
  CHECK_EQ(r.verdict, HUB_V_REPLAY); CHECK(r.anomaly_report);         // dropped and flagged (COUNTER_ANOMALY)
  CHECK_EQ(hub_send(h, 3, PPE_WORN, 2, 3000).verdict, HUB_V_REPLAY);
  CHECK(h.reset_counter(3, 4000));
  CHECK_EQ(h.node(3).last_counter, 0);
  std::vector<HubMsg> m = hub_drain(h);
  CHECK_EQ(m.size(), 1); CHECK_EQ(m[0].type, HUB_MSG_COUNTER_RESET); CHECK_EQ(m[0].node_id, 3); CHECK_EQ(m[0].vest_id, 1);
  r = hub_send(h, 3, PPE_WORN, 1, 5000);
  CHECK_EQ(r.verdict, HUB_V_ACCEPT); CHECK_EQ(h.node(3).last_counter, 1);
  // the same counter again is a copy of the accepted packet (step 7, c == L)
  CHECK_EQ(hub_send(h, 3, PPE_WORN, 1, 6000).verdict, HUB_V_DUPLICATE);
}

PPE_TEST(reset_counter_all_and_other_nodes_untouched, "TC-43") {
  FakeHubStore st; HubPipeline h; hub_boot(h, st);
  for (uint8_t n = 1; n <= 5; n++) CHECK_EQ(hub_send(h, n, PPE_WORN, 100u * n, 1000).verdict, HUB_V_ACCEPT);
  hub_drain(h);
  CHECK(h.reset_counter(2, 2000));
  CHECK_EQ(h.node(2).last_counter, 0); CHECK_EQ(h.node(1).last_counter, 100); CHECK_EQ(h.node(5).last_counter, 500);
  CHECK(h.reset_counter(0, 3000));
  for (uint8_t n = 1; n <= 5; n++) CHECK_EQ(h.node(n).last_counter, 0);
  std::vector<HubMsg> m = hub_drain(h);
  CHECK_EQ(m.size(), 2); CHECK_EQ(m[1].type, HUB_MSG_COUNTER_RESET); CHECK_EQ(m[1].node_id, 0);
  CHECK(!h.reset_counter(6, 4000)); CHECK_EQ(hub_drain(h).size(), 0);
}

PPE_TEST(counter_reset_message_format, "TC-43") {
  HubMsg m; memset(&m, 0, sizeof m);
  m.type = HUB_MSG_COUNTER_RESET; m.vest_id = 1; m.node_id = 4; m.t_ms = 1234;
  char b[160];
  hub_msg_format(m, b, sizeof b);
  CHECK(!strcmp(b, "MSG msg_type=COUNTER_RESET vest_id=1 scope=node node_id=4 t_ms=1234"));   // spec 10.1 detail: scope, node_id
  m.node_id = 0;
  hub_msg_format(m, b, sizeof b);
  CHECK(!strcmp(b, "MSG msg_type=COUNTER_RESET vest_id=1 scope=all t_ms=1234"));
}

PPE_TEST(persist_reset_writes_zero_even_though_lower, "TC-43") {
  FakeHubStore st; HubPersist p;
  p.note(1, 900); p.drain(&st); CHECK_EQ(st.val[1], 900);
  p.note(1, 950); p.note(1, 5); p.drain(&st); CHECK_EQ(st.val[1], 950);   // while pending, note() never lowers the value
  p.note(1, 960); p.reset(1); p.drain(&st); CHECK_EQ(st.val[1], 0);  // reset after a pending value: 0 wins
  p.reset(2); p.note(2, 1); p.drain(&st); CHECK_EQ(st.val[2], 1);    // a packet accepted after the reset moves past it
  p.reset(0); p.reset(6); CHECK_EQ(p.pending(), 0);
}

PPE_TEST(unprovisioned_hub_takes_the_no_key_path, "TC-46") {
  // B-04 includes an unprovisioned hub and a hub after factory reset (vest 0, no key): accept disabled, slots with timers.
  HubPipeline h; FakeHubStore st;
  CHECK(h.init_no_key(0)); CHECK(!h.key_ok());
  h.load_registry(&st, 0);
  CHECK(!h.accept_enabled());
  CHECK_EQ(hub_send(h, 1, PPE_WORN, 1, 1000).verdict, HUB_V_DROP_DISABLED);
  for (uint32_t t = 1000; t <= 790000; t += 1000) h.tick(t);
  for (uint8_t n = 1; n <= 5; n++) CHECK_EQ(h.node(n).state, HUB_NODE_OFFLINE);
  HubPipeline h2; CHECK(h2.init_no_key(0xFF)); CHECK(!h2.key_ok());
  CHECK(!h2.init(0, V_KEY)); CHECK(!h2.init(0xFF, V_KEY));            // with a key, the vest id must still be valid
}
