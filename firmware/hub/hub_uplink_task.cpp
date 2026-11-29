#include "hub_uplink_task.h"
#include <Arduino.h>
#include <WiFi.h>
#include <HTTPClient.h>
#include "esp_timer.h"

static HubUplinkQueue g_q;
static SemaphoreHandle_t g_qmx = nullptr;
static HubUplinkCfg g_cfg;
static char g_fw[48];
static volatile uint8_t g_wifi_state = HUB_WIFI_DISABLED;
static volatile uint32_t g_backoff_ms = 0, g_posts = 0, g_post_fails = 0;

static uint32_t now_ms() { return (uint32_t)(esp_timer_get_time() / 1000); }   // same clock as every HubMsg t_ms
static void qlock() { xSemaphoreTake(g_qmx, portMAX_DELAY); }
static void qunlock() { xSemaphoreGive(g_qmx); }

void hub_uplink_init() {
  if (!g_qmx) g_qmx = xSemaphoreCreateMutex();
  g_q.reset();
}

uint32_t hub_uplink_collect_locked(HubPipeline& p, const HubResult* r, uint32_t t, HubMsg* out, uint32_t* seqs, uint32_t max) {
  if (!g_qmx) return 0;
  qlock();
  const uint32_t n = hub_uplink_collect(p, r, t, g_q, out, seqs, max);
  qunlock();
  return n;
}

uint32_t hub_uplink_push_status_locked(const HubStatusSnap& s, uint8_t vest_id, uint32_t t) {
  if (!g_qmx) return 0;
  qlock();
  const uint32_t seq = g_q.push_status(s, vest_id, t);
  qunlock();
  return seq;
}

void hub_uplink_print(const HubMsg* m, const uint32_t* seqs, uint32_t n) {
  char b[220];
  for (uint32_t i = 0; i < n; i++) {
    const size_t k = hub_msg_format(m[i], b, sizeof b - 24);
    snprintf(b + k, sizeof b - k, " hub_seq=%lu\r\n", (unsigned long)seqs[i]);
    Serial.print(b);                     // one write call: lines of two tasks never interleave
  }
}

static const char* wifi_state_name(uint8_t s) {
  switch (s) {
    case HUB_WIFI_CONNECTING: return "CONNECTING";
    case HUB_WIFI_CONNECTED: return "CONNECTED";
    case HUB_WIFI_BACKOFF: return "BACKOFF";
    default: return "DISABLED";
  }
}

void hub_uplink_print_state() {
  if (!g_qmx) return;
  qlock();
  const uint32_t fill = g_q.fill(), next = g_q.next_seq(), dr = g_q.dropped(), sp = g_q.superseded();
  const bool fl = g_q.in_flight();
  const uint32_t head = fill ? g_q.seq_at(0) : 0;
  qunlock();
  Serial.printf("UPLINK fill=%lu head_seq=%lu next_seq=%lu dropped=%lu superseded=%lu in_flight=%d wifi=%s retry_backoff_ms=%lu posts=%lu "
                "post_fails=%lu t_ms=%lu\n", (unsigned long)fill, (unsigned long)head, (unsigned long)next, (unsigned long)dr,
                (unsigned long)sp, (int)fl, wifi_state_name(g_wifi_state), (unsigned long)g_backoff_ms, (unsigned long)g_posts,
                (unsigned long)g_post_fails, (unsigned long)now_ms());
}

static const char* type_name(uint8_t t) {
  switch (t) {
    case HUB_MSG_PACKET: return "PACKET";
    case HUB_MSG_NODE_OFFLINE: return "NODE_OFFLINE";
    case HUB_MSG_NODE_REBOOT: return "NODE_REBOOT";
    case HUB_MSG_COMPLIANCE: return "COMPLIANCE";
    case HUB_MSG_COUNTER_ANOMALY: return "COUNTER_ANOMALY";
    case HUB_MSG_COUNTER_RESET: return "COUNTER_RESET";
    case HUB_MSG_HUB_BOOT: return "HUB_BOOT";
    case HUB_MSG_HUB_FAULT: return "HUB_FAULT";
    case HUB_MSG_HUB_STATUS: return "HUB_STATUS";
    default: return "?";
  }
}

// One POST (U-02). Returns the HTTP code (< 0 = connection error or timeout).
static int post_one(const char* json, size_t len) {
  char url[48];
  snprintf(url, sizeof url, "http://%u.%u.%u.%u:%u%s", g_cfg.ip[0], g_cfg.ip[1], g_cfg.ip[2], g_cfg.ip[3], (unsigned)g_cfg.port,
           HUB_UPLINK_PATH);
  HTTPClient http;
  http.setConnectTimeout(HUB_HTTP_TIMEOUT_MS);   // AS-16: 2 s
  http.setTimeout(HUB_HTTP_TIMEOUT_MS);
  http.setReuse(false);
  if (!http.begin(url)) return -100;
  http.addHeader("Content-Type", "application/json");
  if (g_cfg.token[0]) http.addHeader(HUB_UPLINK_TOKEN_HEADER, g_cfg.token);
  const int code = http.POST((uint8_t*)json, len);
  http.end();
  return code;
}

static void uplink_task(void*) {
  static HubUplinkItem it;                // ~250 bytes, off the stack
  static char json[HUB_UPLINK_JSON_MAX];
  HubWifiFsm wifi;
  HubUplinkSender snd;
  WiFi.persistent(false);                 // the credentials live in our NVS namespace only
  WiFi.mode(WIFI_STA);                    // FR-45: station only, never an AP
  WiFi.setAutoReconnect(false);           // W-04..W-06 are ours
  const bool creds = g_cfg.ssid[0] && g_cfg.has_gw;
  HubWifiAction act = wifi.start(creds, now_ms());
  Serial.printf("UPLINK start wifi=%s ssid=%s gw=%u.%u.%u.%u:%u token=%s t_ms=%lu\n", creds ? "on" : "DISABLED(no ssid or gateway)",
                g_cfg.ssid[0] ? g_cfg.ssid : "(not set)", g_cfg.ip[0], g_cfg.ip[1], g_cfg.ip[2], g_cfg.ip[3], (unsigned)g_cfg.port,
                g_cfg.token[0] ? "set" : "not set", (unsigned long)now_ms());
  bool was_up = false;
  for (;;) {
    if (act == HUB_WIFI_BEGIN) {
      WiFi.disconnect(false);
      WiFi.begin(g_cfg.ssid, g_cfg.pass[0] ? g_cfg.pass : nullptr);   // returns at once; association runs in the driver
      Serial.printf("WIFI connecting t_ms=%lu\n", (unsigned long)now_ms());
    } else if (act == HUB_WIFI_STOP) {
      WiFi.disconnect(false);
      Serial.printf("WIFI attempt failed status=%d backoff_ms=%lu t_ms=%lu\n", (int)WiFi.status(), (unsigned long)wifi.last_wait_ms(),
                    (unsigned long)now_ms());
    }
    act = HUB_WIFI_NONE;                  // handled; a 'continue' below must not repeat it
    g_wifi_state = (uint8_t)wifi.state();
    const bool up = wifi.state() == HUB_WIFI_CONNECTED;
    if (up && !was_up) {
      Serial.printf("WIFI connected ip=%s rssi=%d t_ms=%lu\n", WiFi.localIP().toString().c_str(), (int)WiFi.RSSI(), (unsigned long)now_ms());
      snd.wifi_restored();                // U-07
    } else if (!up && was_up) {
      Serial.printf("WIFI lost t_ms=%lu\n", (unsigned long)now_ms());   // U-06: the buffer is kept
    }
    was_up = up;

    if (snd.may_send(now_ms(), up)) {
      qlock();
      const bool got = g_q.begin_send(&it);
      qunlock();
      if (got) {
        const uint32_t t0 = now_ms();
        const size_t len = hub_uplink_json(it, t0, g_fw, json, sizeof json);
        int code = -200;                  // -200 = could not be serialized (never expected): dropped, so it cannot block
        if (len) code = post_one(json, len);
        const bool ok = (code >= 200 && code < 300);
        const uint32_t t1 = now_ms();
        qlock();
        g_q.finish_send(ok || len == 0);
        const uint32_t fill = g_q.fill();
        qunlock();
        g_posts = g_posts + 1;
        if (!ok) g_post_fails = g_post_fails + 1;
        const uint32_t wait = snd.result(ok || len == 0, t1);
        g_backoff_ms = snd.backoff_ms();
        if (ok) Serial.printf("UPL ok seq=%lu type=%s code=%d took_ms=%lu fill=%lu t_ms=%lu\n", (unsigned long)it.seq, type_name(it.m.type),
                              code, (unsigned long)(t1 - t0), (unsigned long)fill, (unsigned long)t1);
        else Serial.printf("UPL fail seq=%lu type=%s code=%d took_ms=%lu fill=%lu retry_in_ms=%lu t_ms=%lu\n", (unsigned long)it.seq,
                           type_name(it.m.type), code, (unsigned long)(t1 - t0), (unsigned long)fill, (unsigned long)wait, (unsigned long)t1);
        if (ok) continue;                 // U-03b: send the next at once
      }
    }
    vTaskDelay(pdMS_TO_TICKS(20));
    const wl_status_t s = WiFi.status();
    act = wifi.step(now_ms(), s == WL_CONNECTED, false);   // failures are judged by the 10 s attempt limit (W-04)
  }
}

void hub_uplink_start(const HubUplinkCfg& cfg, const char* fw) {
  g_cfg = cfg;
  snprintf(g_fw, sizeof g_fw, "%s", fw ? fw : "");
  xTaskCreate(uplink_task, "ppe_upl", 8192, nullptr, 1, nullptr);   // lowest hub priority: never ahead of scan, rx, motor (FR-53)
}
