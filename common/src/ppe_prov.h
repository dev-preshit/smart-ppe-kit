// ppe_prov.h - serial provisioning command parser for node and hub (FR-40, FR-41, FR-43, FR-45, FR-46). S6.
// RELEASE code (not a test hook): compiled in every build. Pure functions, host-testable, no Arduino.
// The parser only decides; the firmware writes NVS. A value out of bounds gives PPE_PROV_ERROR, and the firmware then
// changes nothing (FR-40, FR-41). Secrets (key, Wi-Fi password, token) are never part of an error text.
//
// Commands (one per line):
//   prov show | prov restart
//   node: prov node <1..5> | prov vest <1..254> | prov key <64 hex> | prov settle <0..1000> | prov grace <1..120> |
//         prov hb <60..3600> | prov baseline <0..4294967279>
//   hub:  prov vest <1..254> | prov key <64 hex> | prov ssid <1..32 chars> | prov pass <8..63 chars> |
//         prov gw <a.b.c.d:port> | prov token <1..64 chars, no blank> | prov hb <60..3600> | prov margin <0..300> |
//         reset-counter <1..5|all>
//   both: factory-reset CONFIRM   (without CONFIRM: error, nothing changes)
#pragma once
#include <stdint.h>
#include <stddef.h>
#include "ppe_proto.h"

typedef enum { PPE_PROV_ROLE_NODE = 0, PPE_PROV_ROLE_HUB = 1 } ppe_prov_role_t;

typedef enum {
  PPE_PROV_NOT_MINE = 0,     // not a provisioning command (first word unknown): a test build may try its hooks
  PPE_PROV_SET,              // field + value are valid
  PPE_PROV_SHOW,
  PPE_PROV_RESTART,
  PPE_PROV_FACTORY_RESET,    // "factory-reset CONFIRM"
  PPE_PROV_RESET_COUNTER,    // hub only: num = node id 1..5, or 0 = all
  PPE_PROV_ERROR             // err says why; the caller must change nothing
} ppe_prov_kind_t;

typedef enum {
  PPE_F_NONE = 0, PPE_F_NODE, PPE_F_VEST, PPE_F_KEY, PPE_F_SETTLE, PPE_F_GRACE, PPE_F_HB, PPE_F_BASELINE,
  PPE_F_MARGIN, PPE_F_SSID, PPE_F_PASS, PPE_F_GW, PPE_F_TOKEN
} ppe_prov_field_t;

#define PPE_PROV_LINE_MAX     160u          // longer lines are rejected
#define PPE_PROV_TEXT_MAX     64u
#define PPE_PROV_SSID_MAX     32u
#define PPE_PROV_PASS_MIN     8u
#define PPE_PROV_PASS_MAX     63u
#define PPE_PROV_TOKEN_MAX    64u
#define PPE_PROV_BASELINE_MAX 0xFFFFFFEFu   // the first packet uses baseline + 1, which must stay <= 0xFFFFFFF0 (FR-17)
#define PPE_PROV_MARGIN_MAX   300u

typedef struct {
  ppe_prov_kind_t  kind;
  ppe_prov_field_t field;
  uint32_t num;                      // node, vest, settle, grace, hb, baseline, margin, reset-counter id (0 = all)
  uint8_t  key[PPE_KEY_LEN];         // PPE_F_KEY
  char     text[PPE_PROV_TEXT_MAX + 1];   // ssid, pass, token (NUL terminated)
  uint8_t  ip[4];                    // PPE_F_GW
  uint16_t port;                     // PPE_F_GW
  const char* err;                   // PPE_PROV_ERROR: static text, never contains the value
} ppe_prov_cmd_t;

ppe_prov_kind_t ppe_prov_parse(ppe_prov_role_t role, const char* line, ppe_prov_cmd_t* out);
void ppe_prov_wipe(ppe_prov_cmd_t* c);          // zeroes the key and text after use
const char* ppe_prov_field_name(ppe_prov_field_t f);
// true for a field that holds a secret: its value is never printed (show prints set / not set).
bool ppe_prov_field_secret(ppe_prov_field_t f);
