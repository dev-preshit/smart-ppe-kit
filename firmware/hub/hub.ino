// Smart PPE Kit hub (ESP32-S3). S3: BLE receive path and persistence. S5: hub logic. S6: serial provisioning.
// Board: "ESP32S3 Dev Module", USB CDC On Boot: Enabled. Library: ppe_common (junction, see common/README.md),
// NimBLE-Arduino 2.5.1. Release build = this folder as it is (no build_opt.h). Bench build = copy build_opt.h.bench to
// build_opt.h (git-ignored). Vest id and key come from NVS only (provisioned over serial, tools/provision.py, FR-41):
// a hub with no valid vest id or no key takes the B-04 path (HUB_FAULT NO_KEY, KEY_FAULT pattern, nothing accepted).
#include <Arduino.h>
#include "hub_nvs.h"
#include "hub_ble.h"
#include "hub_motor_out.h"
#include "src/hub_pipeline.h"
#include "hub_wifi_recheck.h"
#include "hub_uplink_task.h"
#include "ppe_prov.h"
#ifdef PPE_TEST_HOOKS
#include "src/hub_hooks.h"
#endif

// Firmware identity (RULES 4): tools/s5_build.py passes the git tree hashes of firmware/hub and common at HEAD and a
// dirty flag. Printed at boot and before every dump, so a driver can check the flashed firmware without a reset.
#ifndef PPE_FW_HUB
#define PPE_FW_HUB 0u
#endif
#ifndef PPE_FW_COMMON
#define PPE_FW_COMMON 0u
#endif
#ifndef PPE_FW_DIRTY
#define PPE_FW_DIRTY 1
#endif

static HubNvsStore g_store;
static bool g_running = false;
static bool g_nvs_open = false;
static bool g_key_at_boot = false;         // the key this run started with (B-04 when false)
static uint32_t g_last_refuse_print = 0;

static void print_fw() {
#ifdef PPE_TEST_HOOKS
  const int hooks = 1;
#else
  const int hooks = 0;
#endif
  Serial.printf("FW hub=%08lx common=%08lx dirty=%d hooks=%d\n", (unsigned long)PPE_FW_HUB, (unsigned long)PPE_FW_COMMON,
                (int)PPE_FW_DIRTY, hooks);
}

void setup() {
  hub_motor_early_init();            // B-01: the motor pin goes LOW before anything else can take time
  Serial.begin(115200);
  uint32_t t0 = millis();
  while (!Serial && millis() - t0 < 3000) delay(10);
  delay(300);
  Serial.println("\nHUB boot (S3 receive path)");
  print_fw();

  g_nvs_open = g_store.begin();
  if (!g_nvs_open) Serial.println("ERROR NVS open failed: registry unreadable, accept stays disabled");
  static HubProvData pd;                     // static: the 32-byte key stays off the small setup() stack; wiped below
  if (g_nvs_open) g_store.read_prov(&pd); else memset(&pd, 0, sizeof pd);
  const bool provisioned = ppe_vest_id_valid(pd.vest) && pd.has_key;
  uint8_t vest = pd.vest;
  const uint8_t* key = provisioned ? pd.key : nullptr;
  if (!provisioned)
    Serial.printf("PROV hub not provisioned (vest=%u key=%s): HUB_FAULT NO_KEY path (B-04); provision with prov ... then the key\n",
                  (unsigned)pd.vest, pd.has_key ? "set" : "not set");
  uint32_t forces = 0;
#ifdef PPE_TEST_HOOKS
  forces = hub_take_boot_forces();   // TC-30: a one-shot fault chosen before the last restart
  if (forces & HUB_FORCE_NO_KEY) { key = nullptr; Serial.println("BOOT PPE_HOOK fault key: this start treats the key as missing (one shot)"); }
  hub_nvs_force_params_fail((forces & HUB_FORCE_PARAMS) != 0);
#endif
  g_key_at_boot = (key != nullptr);
  bool params_ok = true, found = false;
  uint32_t hb = 0, mg = 0;
  if (g_nvs_open) {
    params_ok = g_store.read_params(&hb, &mg, &found);
    if (!params_ok) params_ok = g_store.read_params(&hb, &mg, &found);      // X-03: retry once, then continue with the defaults
  }
  HubStore* store = &g_store;
#ifdef PPE_TEST_HOOKS
  if (forces & HUB_FORCE_REGISTRY) { store = nullptr; Serial.println("BOOT PPE_HOOK fault registry: this start treats the registry as unreadable (one shot)"); }
#endif
  if (!hub_persist_start(&g_store)) Serial.println("ERROR persist task not started");
  g_running = hub_ble_start(vest, key, store, params_ok);
  memset(pd.key, 0, sizeof pd.key);          // the pipeline holds its own copy
  if (g_running && params_ok && found) hub_apply_params(hb, mg);
#ifdef PPE_S3_WIFI_RECHECK
  if (g_running) hub_wifi_recheck_start();   // after the scan runs, so the recheck sees BLE and Wi-Fi together
#else
  {                                          // S7 uplink (FR-50..54): also in B-04, so HUB_FAULT NO_KEY reaches the gateway
    static HubUplinkCfg uc;                  // static: pass and token stay off the setup() stack; wiped after the copy
    if (g_nvs_open) g_store.read_uplink(&uc); else memset(&uc, 0, sizeof uc);
    char fw[48];
    snprintf(fw, sizeof fw, "hub=%08lx common=%08lx dirty=%d", (unsigned long)PPE_FW_HUB, (unsigned long)PPE_FW_COMMON, (int)PPE_FW_DIRTY);
    hub_uplink_start(uc, fw);
    memset(&uc, 0, sizeof uc);
  }
#endif
  Serial.printf("HUB running=%d\n", g_running);
}

#ifdef PPE_TEST_HOOKS
// Serial test hooks: inject <hex> | stall <n> | dump | time [on|off] | rxlog on|off | set margin <s> | set heartbeat <s> | motor | marker on|off | pulse <on> <off> <n> | fault <kind>  (one command per line)

static void run_hook(const char* line) {
  HubHookCmd c = hub_hook_parse(line);
  switch (c.type) {
    case HUB_HOOK_NONE: break;
    case HUB_HOOK_INJECT:
      Serial.printf("PPE_HOOK inject len=%u %s\n", c.len, hub_hook_inject(c.data, c.len) ? "queued" : "REFUSED(queue full)");
      break;
    case HUB_HOOK_STALL: hub_hook_stall(c.n); break;
    case HUB_HOOK_DUMP: print_fw(); hub_hook_dump(); break;
    case HUB_HOOK_TIME_NOW: hub_hook_time_now(); break;
    case HUB_HOOK_TIME_ON: hub_hook_set_time(true); break;
    case HUB_HOOK_TIME_OFF: hub_hook_set_time(false); break;
    case HUB_HOOK_RXLOG_ON: hub_hook_set_rxlog(true); break;
    case HUB_HOOK_RXLOG_OFF: hub_hook_set_rxlog(false); break;
    case HUB_HOOK_SET_MARGIN: hub_hook_set_margin(c.val); break;
    case HUB_HOOK_SET_HEARTBEAT: hub_hook_set_heartbeat(c.val); break;
    case HUB_HOOK_MOTOR: hub_hook_motor(); break;
    case HUB_HOOK_FAULT: hub_hook_fault((uint8_t)c.val); break;
    case HUB_HOOK_MARKER_ON: hub_hook_marker(true); break;
    case HUB_HOOK_MARKER_OFF: hub_hook_marker(false); break;
    case HUB_HOOK_PULSE: hub_hook_pulse(c.val, c.val2, c.val3); break;
    default: Serial.println("PPE_HOOK error: commands are inject <hex>, stall <1-9>, dump, time [on|off], rxlog on|off, set margin <s>, set heartbeat <s>, motor, marker on|off, pulse <on_ms> <off_ms> <count>, fault wdt|nvs-read|nvs-write|registry|key|guard"); break;
  }
}

#endif

// ---- S6 serial provisioning (release code, FR-41, FR-43, FR-46). Never prints the key, the Wi-Fi password or the token.
static char g_line[256];
static size_t g_line_len = 0;

static void restart_now(const char* why) {
  Serial.printf("%s, restarting\n", why);
  Serial.flush();
  hub_motor_safe_off();                      // M-08: output low before the restart
  delay(300);
  ESP.restart();
}

static void prov_show() {
  HubProvData d;
  if (!g_nvs_open || !g_store.read_prov(&d)) { Serial.println("ERR prov show: NVS not open"); return; }
  char gw[24] = "not set";
  if (d.has_gw) snprintf(gw, sizeof gw, "%u.%u.%u.%u:%u", d.ip[0], d.ip[1], d.ip[2], d.ip[3], (unsigned)d.port);
  Serial.printf("PROV role=hub vest=%u key=%s ssid=%s pass=%s gw=%s token=%s hb_s=%lu%s margin_s=%lu%s offline_timeout_s=%lu "
                "provisioned=%d key_at_boot=%d running=%d\n",
                (unsigned)d.vest, d.has_key ? "set" : "not set", d.ssid[0] ? d.ssid : "(not set)", d.has_pass ? "set" : "not set", gw,
                d.has_token ? "set" : "not set", (unsigned long)d.hb_s, d.has_hb ? "" : "(default)", (unsigned long)d.margin_s,
                d.has_margin ? "" : "(default)", (unsigned long)(2u * d.hb_s + d.margin_s),
                (int)(ppe_vest_id_valid(d.vest) && d.has_key), (int)g_key_at_boot, (int)g_running);
  memset(d.key, 0, sizeof d.key);
}

static void handle_line(const char* line) {
  static ppe_prov_cmd_t c;                   // static: holds the key briefly, wiped after every command
  switch (ppe_prov_parse(PPE_PROV_ROLE_HUB, line, &c)) {
    case PPE_PROV_NOT_MINE:
#ifdef PPE_TEST_HOOKS
      if (g_running) run_hook(line);
      else if (line[0]) Serial.println("ERR the hub is not running: only prov, reset-counter and factory-reset work");
#else
      if (line[0]) Serial.println("ERR unknown command (prov show | prov <field> <value> | prov restart | reset-counter <1..5|all> | factory-reset CONFIRM)");
#endif
      break;
    case PPE_PROV_ERROR: Serial.printf("ERR %s (no change)\n", c.err); break;
    case PPE_PROV_SHOW: prov_show(); break;
    case PPE_PROV_RESTART: restart_now("OK prov restart"); break;
    case PPE_PROV_SET: {
      if (!g_nvs_open || !g_store.write_field(c)) { Serial.printf("ERR NVS write failed for %s\n", ppe_prov_field_name(c.field)); break; }
      if (ppe_prov_field_secret(c.field)) Serial.printf("OK prov %s set\n", ppe_prov_field_name(c.field));
      else if (c.field == PPE_F_SSID) Serial.printf("OK prov ssid=%s\n", c.text);
      else if (c.field == PPE_F_GW) Serial.printf("OK prov gw=%u.%u.%u.%u:%u\n", c.ip[0], c.ip[1], c.ip[2], c.ip[3], (unsigned)c.port);
      else Serial.printf("OK prov %s=%lu\n", ppe_prov_field_name(c.field), (unsigned long)c.num);
      if (c.field == PPE_F_KEY) { ppe_prov_wipe(&c); restart_now("OK key stored (B-05c: a new key takes effect after a restart)"); }
      else if (c.field != PPE_F_SSID && c.field != PPE_F_PASS && c.field != PPE_F_GW && c.field != PPE_F_TOKEN)
        Serial.println("NOTE the new value applies after a restart (prov restart)");
      break;
    }
    case PPE_PROV_RESET_COUNTER:
      if (!g_running) { Serial.println("ERR reset-counter: the hub is not running"); break; }
      if (!hub_reset_counter((uint8_t)c.num)) { Serial.println("ERR reset-counter refused"); break; }
      if (c.num) Serial.printf("OK reset-counter node=%lu last_counter=0\n", (unsigned long)c.num);
      else Serial.println("OK reset-counter all last_counter=0");
      break;
    case PPE_PROV_FACTORY_RESET:              // B-06: erase everything in the namespace, motor low, restart into B-04
      // The motor is forced low only once the erase worked (restart_now): a failed erase must not silence an alert.
      if (!g_nvs_open || !g_store.erase_all()) { Serial.println("ERR factory-reset: NVS erase failed"); break; }
      restart_now("OK factory-reset: key, Wi-Fi, gateway, token, registry, last_counter and parameters erased");
      break;
  }
  ppe_prov_wipe(&c);
}

static void poll_serial() {
  while (Serial.available()) {
    char ch = (char)Serial.read();
    if (ch == '\r') continue;
    if (ch == '\n') { g_line[g_line_len] = 0; handle_line(g_line); g_line_len = 0; }
    else if (g_line_len < sizeof g_line - 1) g_line[g_line_len++] = ch;
    else g_line_len = 0;                      // overlong line: drop it
  }
}

void loop() {
  poll_serial();
  if (!g_running) {
    if (millis() - g_last_refuse_print > 5000) {
      g_last_refuse_print = millis();
      Serial.println("HUB not running (see REFUSE / ERROR above)");
    }
  }
  delay(10);
}
