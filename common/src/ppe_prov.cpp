#include "ppe_prov.h"
#include <string.h>

static bool is_blank(char c) { return c == ' ' || c == '\t' || c == '\r' || c == '\n'; }
static bool is_print(char c) { return c >= 0x20 && c <= 0x7E; }

static int hexval(char c) {
  if (c >= '0' && c <= '9') return c - '0';
  if (c >= 'a' && c <= 'f') return c - 'a' + 10;
  if (c >= 'A' && c <= 'F') return c - 'A' + 10;
  return -1;
}

// Digits only, 1..10 of them, value <= max.
static bool parse_num(const char* s, size_t len, uint32_t max, uint32_t* out) {
  if (len == 0 || len > 10) return false;
  unsigned long long v = 0;
  for (size_t i = 0; i < len; i++) {
    if (s[i] < '0' || s[i] > '9') return false;
    v = v * 10ull + (unsigned long long)(s[i] - '0');
  }
  if (v > max) return false;
  *out = (uint32_t)v;
  return true;
}

// a.b.c.d:port, each octet 1..3 digits 0..255, port 1..65535. 0.0.0.0 and 255.255.255.255 are refused.
static bool parse_gw(const char* s, size_t len, uint8_t ip[4], uint16_t* port) {
  size_t i = 0;
  for (int k = 0; k < 4; k++) {
    size_t b = i;
    while (i < len && s[i] >= '0' && s[i] <= '9') i++;
    uint32_t v;
    if (i - b > 3 || !parse_num(s + b, i - b, 255, &v)) return false;
    ip[k] = (uint8_t)v;
    if (k < 3) { if (i >= len || s[i] != '.') return false; i++; }
  }
  if (i >= len || s[i] != ':') return false;
  i++;
  uint32_t p;
  if (!parse_num(s + i, len - i, 65535, &p) || p == 0) return false;
  *port = (uint16_t)p;
  bool all0 = true, all255 = true;
  for (int k = 0; k < 4; k++) { if (ip[k]) all0 = false; if (ip[k] != 255) all255 = false; }
  return !all0 && !all255;
}

static bool word_is(const char* w, size_t wl, const char* lit) { return wl == strlen(lit) && !strncmp(w, lit, wl); }

struct FieldDef { const char* name; ppe_prov_field_t f; bool node, hub; };
static const FieldDef kFields[] = {
  {"node", PPE_F_NODE, true, false},   {"vest", PPE_F_VEST, true, true},       {"key", PPE_F_KEY, true, true},
  {"settle", PPE_F_SETTLE, true, false}, {"grace", PPE_F_GRACE, true, false}, {"hb", PPE_F_HB, true, true},
  {"baseline", PPE_F_BASELINE, true, false}, {"margin", PPE_F_MARGIN, false, true}, {"ssid", PPE_F_SSID, false, true},
  {"pass", PPE_F_PASS, false, true},   {"gw", PPE_F_GW, false, true},          {"token", PPE_F_TOKEN, false, true},
};

const char* ppe_prov_field_name(ppe_prov_field_t f) {
  for (unsigned i = 0; i < sizeof kFields / sizeof kFields[0]; i++) if (kFields[i].f == f) return kFields[i].name;
  return "?";
}
bool ppe_prov_field_secret(ppe_prov_field_t f) { return f == PPE_F_KEY || f == PPE_F_PASS || f == PPE_F_TOKEN; }

void ppe_prov_wipe(ppe_prov_cmd_t* c) {
  if (!c) return;
  volatile uint8_t* p = (volatile uint8_t*)c->key;
  for (size_t i = 0; i < sizeof c->key; i++) p[i] = 0;
  volatile char* t = (volatile char*)c->text;
  for (size_t i = 0; i < sizeof c->text; i++) t[i] = 0;
}

static ppe_prov_kind_t fail(ppe_prov_cmd_t* c, const char* why) {
  ppe_prov_wipe(c);
  c->kind = PPE_PROV_ERROR; c->err = why;
  return c->kind;
}

// Value checks for one field. v/vl = the value text (trimmed). Fills c on success.
static ppe_prov_kind_t set_field(ppe_prov_cmd_t* c, ppe_prov_field_t f, const char* v, size_t vl) {
  c->field = f;
  switch (f) {
    case PPE_F_NODE:     if (!parse_num(v, vl, 5, &c->num) || c->num < 1) return fail(c, "node must be 1..5"); break;
    case PPE_F_VEST:     if (!parse_num(v, vl, 254, &c->num) || c->num < 1) return fail(c, "vest must be 1..254"); break;
    case PPE_F_SETTLE:   if (!parse_num(v, vl, 1000, &c->num)) return fail(c, "settle must be 0..1000 ms"); break;
    case PPE_F_GRACE:    if (!parse_num(v, vl, 120, &c->num) || c->num < 1) return fail(c, "grace must be 1..120 s"); break;
    case PPE_F_HB:       if (!parse_num(v, vl, 3600, &c->num) || c->num < 60) return fail(c, "hb must be 60..3600 s"); break;
    case PPE_F_BASELINE: if (!parse_num(v, vl, PPE_PROV_BASELINE_MAX, &c->num)) return fail(c, "baseline must be 0..4294967279"); break;
    case PPE_F_MARGIN:   if (!parse_num(v, vl, PPE_PROV_MARGIN_MAX, &c->num)) return fail(c, "margin must be 0..300 s"); break;
    case PPE_F_KEY: {
      if (vl != 2u * PPE_KEY_LEN) return fail(c, "key must be exactly 64 hex digits (32 bytes)");
      for (size_t i = 0; i < PPE_KEY_LEN; i++) {
        int hi = hexval(v[2 * i]), lo = hexval(v[2 * i + 1]);
        if (hi < 0 || lo < 0) return fail(c, "key must be exactly 64 hex digits (32 bytes)");
        c->key[i] = (uint8_t)((hi << 4) | lo);
      }
      break;
    }
    case PPE_F_SSID: case PPE_F_PASS: case PPE_F_TOKEN: {
      size_t lo = f == PPE_F_PASS ? PPE_PROV_PASS_MIN : 1u;
      size_t hi = f == PPE_F_SSID ? PPE_PROV_SSID_MAX : (f == PPE_F_PASS ? PPE_PROV_PASS_MAX : PPE_PROV_TOKEN_MAX);
      const char* why = f == PPE_F_SSID ? "ssid must be 1..32 printable characters"
                      : (f == PPE_F_PASS ? "pass must be 8..63 printable characters" : "token must be 1..64 printable characters, no blank");
      if (vl < lo || vl > hi) return fail(c, why);
      for (size_t i = 0; i < vl; i++) {
        if (!is_print(v[i]) || (f == PPE_F_TOKEN && v[i] == ' ')) return fail(c, why);
      }
      memcpy(c->text, v, vl); c->text[vl] = 0;
      break;
    }
    case PPE_F_GW:
      if (!parse_gw(v, vl, c->ip, &c->port)) return fail(c, "gw must be a.b.c.d:port (port 1..65535)");
      break;
    default: return fail(c, "unknown field");
  }
  c->kind = PPE_PROV_SET;
  return c->kind;
}

ppe_prov_kind_t ppe_prov_parse(ppe_prov_role_t role, const char* line, ppe_prov_cmd_t* out) {
  ppe_prov_cmd_t d;
  memset(&d, 0, sizeof d);
  d.kind = PPE_PROV_NOT_MINE;
  if (!out) return PPE_PROV_NOT_MINE;
  if (!line) { *out = d; return d.kind; }
  size_t len = strlen(line);
  while (len && is_blank(line[len - 1])) len--;
  const char* s = line;
  while (len && is_blank(*s)) { s++; len--; }
  const char* w = s; size_t wl = 0;
  while (wl < len && !is_blank(w[wl])) wl++;
  const char* rest = w + wl; size_t rl = len - wl;
  while (rl && is_blank(*rest)) { rest++; rl--; }

  if (word_is(w, wl, "prov")) {
    if (len > PPE_PROV_LINE_MAX) { fail(&d, "line too long"); *out = d; return d.kind; }
    const char* f = rest; size_t fl = 0;
    while (fl < rl && !is_blank(f[fl])) fl++;
    const char* v = f + fl; size_t vl = rl - fl;
    while (vl && is_blank(*v)) { v++; vl--; }
    if (word_is(f, fl, "show") && vl == 0) d.kind = PPE_PROV_SHOW;
    else if (word_is(f, fl, "restart") && vl == 0) d.kind = PPE_PROV_RESTART;
    else {
      const FieldDef* fd = 0;
      for (unsigned i = 0; i < sizeof kFields / sizeof kFields[0]; i++) {
        if (word_is(f, fl, kFields[i].name) && (role == PPE_PROV_ROLE_NODE ? kFields[i].node : kFields[i].hub)) fd = &kFields[i];
      }
      if (!fd) fail(&d, role == PPE_PROV_ROLE_NODE ? "unknown field (node: node vest key settle grace hb baseline; show; restart)"
                                                   : "unknown field (hub: vest key ssid pass gw token hb margin; show; restart)");
      else if (vl == 0) fail(&d, "missing value");
      else set_field(&d, fd->f, v, vl);
    }
  } else if (word_is(w, wl, "factory-reset")) {
    if (word_is(rest, rl, "CONFIRM")) d.kind = PPE_PROV_FACTORY_RESET;
    else fail(&d, "factory-reset needs the word CONFIRM; nothing changed");
  } else if (word_is(w, wl, "reset-counter")) {
    if (role != PPE_PROV_ROLE_HUB) fail(&d, "reset-counter is a hub command");
    else if (word_is(rest, rl, "all")) { d.kind = PPE_PROV_RESET_COUNTER; d.num = 0; }
    else if (parse_num(rest, rl, 5, &d.num) && d.num >= 1) d.kind = PPE_PROV_RESET_COUNTER;
    else fail(&d, "reset-counter needs a node id 1..5 or all");
  }
  *out = d;
  ppe_prov_wipe(&d);
  return out->kind;
}
