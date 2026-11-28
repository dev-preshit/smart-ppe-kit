#!/usr/bin/env python3
"""provision.py - SC-01: serial provisioning for a node or the hub (FR-40, FR-41, FR-43, FR-46). S6.

The firmware commands are in common/src/ppe_prov.h. This tool sends them one per line and waits for each "OK" / "ERR"
answer. The key is read from a file OUTSIDE the repository (32 raw bytes, or 64 hex digits) and is never printed or
logged: the outgoing key line shows as "prov key <hidden>". Wi-Fi password and token likewise ("<hidden>").
Ports are opened with DTR and RTS low (RULES 4), so opening a port never resets the board.

  py tools/provision.py --port COM6 --role node --test-key --node 1 --vest 1 --grace 25 --hb 360 --baseline 0
  py tools/provision.py --port COM3 --role hub  --key-file C:\\path\\outside\\repo.key --vest 1 --hb 360 --margin 60 \\
                        --ssid test-net --pass-file C:\\path\\pass.txt --gw 192.168.1.10:8080 --token-file C:\\path\\token.txt
  py tools/provision.py --port COM6 --role node --show
  py tools/provision.py --port COM3 --role hub  --reset-counter 3        (or all)
  py tools/provision.py --port COM6 --role node --factory-reset --yes
  py tools/provision.py --port COM6 --role node --raw "prov node 0"     (one raw command, for TC-40/41 step 3)

A provisioned node reads serial only while awake (boot grace, V12-02): the tool keeps asking "prov show" for --wait seconds
and asks the owner to tap RESET. The key is written LAST: the hub restarts at once after it (B-05c), the node restarts 3 s
after the last write (N-29). After the restart the tool reads "prov show" again and checks every value it wrote.
--log FILE writes the session with timestamps; it refuses an existing file (RULES 5).
"""
import argparse
import binascii
import datetime
import os
import re
import sys
import time

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
# Appendix A public test key (protocol spec 1.1, common/src/ppe_test_key.h). Committed logs use only this key.
TEST_KEY_HEX = "000102030405060708090a0b0c0d0e0f101112131415161718191a1b1c1d1e1f"

NODE_ORDER = ("node", "vest", "settle", "grace", "hb", "baseline", "key")
HUB_ORDER = ("vest", "ssid", "pass", "gw", "token", "hb", "margin", "key")
SECRET = ("key", "pass", "token")
COUNTER_BLOCK = 64                  # common/src/ppe_proto.h PPE_COUNTER_BLOCK
# prov show names -> field
SHOW_NAMES = {"node": "node", "vest": "vest", "settle": "settle_ms", "grace": "grace_s", "hb": "heartbeat_s", "baseline": "ceil",
              "hub:hb": "hb_s", "margin": "margin_s", "ssid": "ssid", "gw": "gw"}


class ProvError(Exception):
    pass


def inside_repo(path):
    """True when path lies in the repository (a different drive is never inside)."""
    try:
        return os.path.commonpath([os.path.normcase(path), os.path.normcase(REPO)]) == os.path.normcase(REPO)
    except ValueError:
        return False


def read_key_file(path):
    """32 raw bytes, or a text file with 64 hex digits (blanks ignored). Returns 64 lowercase hex digits. Never prints it."""
    ap = os.path.abspath(path)
    if inside_repo(ap):
        raise ProvError("the key file must be outside the repository (FR-42)")
    with open(ap, "rb") as f:
        data = f.read()
    if len(data) == 32:
        return binascii.hexlify(data).decode("ascii")
    text = re.sub(rb"\s", b"", data)
    if len(text) == 64 and re.fullmatch(rb"[0-9a-fA-F]{64}", text):
        return text.decode("ascii").lower()
    raise ProvError("the key file must hold 32 raw bytes or 64 hex digits")


def read_secret_file(path):
    ap = os.path.abspath(path)
    if inside_repo(ap):
        raise ProvError("secret files must be outside the repository")
    with open(ap, "r", encoding="utf-8") as f:
        return f.read().strip("\r\n")


def mask(line):
    """The line as it may be printed: secret values hidden."""
    m = re.match(r"\s*prov\s+(key|pass|token)\b", line)
    return "prov %s <hidden>" % m.group(1) if m else line


def plan_commands(role, fields):
    """fields: dict name -> value (strings). Returns the command lines in the safe order (key last)."""
    order = NODE_ORDER if role == "node" else HUB_ORDER
    unknown = [k for k in fields if k not in order]
    if unknown:
        raise ProvError("field(s) %s are not %s fields" % (", ".join(unknown), role))
    return ["prov %s %s" % (k, fields[k]) for k in order if k in fields]


def parse_show(line):
    """'PROV role=... a=b c=d' -> dict. Values with '(default)' or '(none)' keep the marker."""
    if not line.startswith("PROV role="):
        return None
    return dict(re.findall(r"(\w+)=(\S+)", line))


def expected_show(role, fields):
    """What prov show must print for the written fields (secrets: only 'set')."""
    exp = {}
    for k, v in fields.items():
        if k in SECRET:
            exp[{"key": "key", "pass": "pass", "token": "token"}[k]] = "set"
        elif k == "hb":
            exp["heartbeat_s" if role == "node" else "hb_s"] = str(int(v))
        elif k == "ssid":
            exp["ssid"] = v if " " not in v else v.split(" ")[0]   # show is split on blanks: compare the first word only
        else:
            exp[SHOW_NAMES[k]] = str(int(v)) if k != "gw" else v
    return exp


def check_show(role, show, fields):
    """Returns a list of differences between prov show and the written fields (empty = all persisted)."""
    diffs = []
    if role == "node" and "baseline" in fields:
        # The baseline is stored as the counter-block ceiling; the cold boot after the restart starts at that value (last used
        # = baseline, first packet baseline + 1) and reserves the next block at once, so "ceil" moves on by PPE_COUNTER_BLOCK.
        # The check is the counter: baseline <= counter < baseline + 64 (64 = PPE_COUNTER_BLOCK, a few packets may have gone).
        b = int(fields["baseline"])
        try:
            c = int(show.get("counter", ""))
        except ValueError:
            c = -1
        if not (b <= c < b + COUNTER_BLOCK):
            diffs.append("baseline: expected counter %d..%d after the restart, show has counter=%s" % (b, b + COUNTER_BLOCK - 1,
                                                                                                    show.get("counter")))
        fields = {k: v for k, v in fields.items() if k != "baseline"}
    for k, v in expected_show(role, fields).items():
        got = show.get(k)
        if got is None or got.replace("(default)", "") != v:
            diffs.append("%s: expected %s, show has %s" % (k, v, got))
    return diffs


class Port:
    """Line transport over pyserial; reopens the port after a board reset (native USB re-enumerates)."""

    def __init__(self, name, log):
        self.name, self.log, self.ser, self.buf = name, log, None, b""

    def _open(self):
        import serial
        s = serial.Serial()
        s.port, s.baudrate, s.timeout = self.name, 115200, 0.1
        s.dtr = False
        s.rts = False
        s.open()
        self.ser = s

    def ensure(self, until):
        while self.ser is None:
            try:
                self._open()
            except Exception:
                if time.time() > until:
                    raise ProvError("cannot open %s" % self.name)
                time.sleep(0.5)

    def write_line(self, line):
        self.ensure(time.time() + 10)
        self.log.out(mask(line))
        try:
            self.ser.write((line + "\n").encode("ascii"))
            self.ser.flush()
        except Exception:
            self.close()

    def read_line(self, until):
        while time.time() < until:
            self.ensure(until)
            if b"\n" in self.buf:
                raw, self.buf = self.buf.split(b"\n", 1)
                line = raw.decode("utf-8", "replace").rstrip("\r")
                self.log.inp(line)
                return line
            try:
                self.buf += self.ser.read(256)
            except Exception:
                self.close()
                time.sleep(0.3)
        return None

    def close(self):
        try:
            if self.ser:
                self.ser.close()
        except Exception:
            pass
        self.ser, self.buf = None, b""


class Log:
    def __init__(self, path=None):
        self.f = None
        if path:
            if os.path.exists(path):
                raise ProvError("log %s exists: the tool never appends (RULES 5)" % path)
            self.f = open(path, "x", encoding="utf-8")

    def _w(self, tag, line):
        stamp = datetime.datetime.now().isoformat(timespec="milliseconds")
        text = "%s %s %s" % (stamp, tag, line)
        print(text, flush=True)
        if self.f:
            self.f.write(text + "\n")
            self.f.flush()

    def out(self, line):
        self._w(">", line)

    def inp(self, line):
        self._w("<", line)

    def note(self, line):
        self._w("#", line)


def command(port, line, timeout=3.0):
    """Sends one command and returns the first OK/ERR answer line (None on timeout)."""
    port.write_line(line)
    until = time.time() + timeout
    while True:
        l = port.read_line(until)
        if l is None:
            return None
        if l.startswith("OK") or l.startswith("ERR"):
            return l


def show(port, wait_s, log, ask_reset=False):
    """Asks prov show until a PROV line arrives (the node may be asleep). Returns the parsed dict or None."""
    until = time.time() + wait_s
    asked = False
    while time.time() < until:
        port.write_line("prov show")
        t = time.time() + 0.6
        while True:
            l = port.read_line(min(t, until))
            if l is None:
                break
            d = parse_show(l)
            if d is not None:
                return d
        if ask_reset and not asked:
            log.note("OWNER ACTION NEEDED: the node is asleep - tap RESET on the node once")
            asked = True
    return None


def build_fields(a):
    f = {}
    for k in ("node", "vest", "settle", "grace", "hb", "baseline", "margin", "ssid", "gw"):
        v = getattr(a, k)
        if v is not None:
            f[k] = str(v)
    if a.test_key and a.key_file:
        raise ProvError("use --test-key or --key-file, not both")
    if a.test_key:
        f["key"] = TEST_KEY_HEX
    elif a.key_file:
        f["key"] = read_key_file(a.key_file)
    for name in ("pass", "token"):
        direct, path = getattr(a, name + "_value"), getattr(a, name + "_file")
        if direct and path:
            raise ProvError("use --%s or --%s-file, not both" % (name, name))
        if path:
            f[name] = read_secret_file(path)
        elif direct:
            f[name] = direct
    return f


def run(a, port, log):
    if a.raw:
        if a.role == "node" and show(port, a.wait, log, ask_reset=True) is None:
            raise ProvError("no answer from the node")
        ans = command(port, a.raw)
        return 0 if ans and ans.startswith("OK") else 3
    if a.reset_counter:
        if a.role != "hub":
            raise ProvError("--reset-counter is a hub command")
        ans = command(port, "reset-counter %s" % a.reset_counter)
        return 0 if ans and ans.startswith("OK") else 3
    if a.factory_reset:
        if not a.yes:
            raise ProvError("--factory-reset erases the board: add --yes")
        if a.role == "node" and show(port, a.wait, log, ask_reset=True) is None:
            raise ProvError("no answer from the node")
        ans = command(port, "factory-reset CONFIRM")
        return 0 if ans and ans.startswith("OK") else 3
    fields = build_fields(a)
    before = show(port, a.wait, log, ask_reset=(a.role == "node"))
    if before is None:
        raise ProvError("no answer to prov show within %d s" % a.wait)
    if a.show or not fields:
        return 0
    for line in plan_commands(a.role, fields):
        ans = command(port, line)
        if ans is None or not ans.startswith("OK"):
            raise ProvError("%s: %s" % (mask(line), ans or "no answer"))
    log.note("waiting for the restart")
    time.sleep(1.0 if a.role == "hub" and "key" in fields else 4.0)
    port.close()
    after = show(port, max(a.wait, 15), log, ask_reset=False)
    if after is None:
        raise ProvError("no prov show after the restart")
    diffs = check_show(a.role, after, fields)
    for d in diffs:
        log.note("MISMATCH " + d)
    log.note("RESULT %s" % ("all written values read back" if not diffs else "%d value(s) differ" % len(diffs)))
    return 0 if not diffs else 4


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--port", required=True)
    p.add_argument("--role", choices=("node", "hub"), required=True)
    p.add_argument("--node", type=int)
    p.add_argument("--vest", type=int)
    p.add_argument("--settle", type=int)
    p.add_argument("--grace", type=int)
    p.add_argument("--hb", type=int)
    p.add_argument("--baseline", type=int)
    p.add_argument("--margin", type=int)
    p.add_argument("--ssid")
    p.add_argument("--gw")
    p.add_argument("--pass", dest="pass_value")
    p.add_argument("--pass-file")
    p.add_argument("--token", dest="token_value")
    p.add_argument("--token-file")
    p.add_argument("--key-file")
    p.add_argument("--test-key", action="store_true", help="the public Appendix A test key")
    p.add_argument("--show", action="store_true")
    p.add_argument("--raw")
    p.add_argument("--reset-counter")
    p.add_argument("--factory-reset", action="store_true")
    p.add_argument("--yes", action="store_true")
    p.add_argument("--wait", type=int, default=60)
    p.add_argument("--log")
    a = p.parse_args(argv)
    try:
        log = Log(a.log)
        port = Port(a.port, log)
        try:
            return run(a, port, log)
        finally:
            port.close()
    except ProvError as e:
        print("provision.py: ERROR %s" % e, file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
