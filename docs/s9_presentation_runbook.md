# Presentation runbook (2026-12-03): new network, servers, flashing, node settings

For Preshit at the presentation. Every command runs in **PowerShell** in `D:\application\S9-smart-ppe-kit`
(`cd D:\application\S9-smart-ppe-kit` first). Never paste a password or key into a chat.

## 0. The five rules that prevent most problems
1. **After any change to the hub's Wi-Fi, gateway or token: restart the hub** (unplug its USB, wait 3 s, plug in).
   The hub reads these settings only at start-up (risk list item 19).
2. **Only one powered board per node number** (1..5). Two boards with the same number confuse the hub.
3. **Every sensor change must hold for 25 s** before the node reports it (grace time). The alarm comes about 25-30 s after a removal.
4. **The boot (FSR) pad must be fully released**: lift the weight clean off; nothing may touch the pad. Otherwise it can report late.
5. **The hub needs a 2.4 GHz Wi-Fi.** ESP32 boards cannot see 5 GHz.

## 1. Move to the phone hotspot (new network)
1. Phone hotspot settings:
   - Android: Hotspot -> **AP band: 2.4 GHz**. iPhone: Personal Hotspot -> **Maximize Compatibility: ON**.
   - Note the hotspot **name**. Keep the password on the phone.
2. Connect the **PC** to the phone hotspot. If Windows asks "allow this PC to be discoverable", choose **Yes / Private**.
3. Find the PC's new address:
   ```
   ipconfig
   ```
   Under **Wireless LAN adapter Wi-Fi** -> **IPv4 Address**, e.g. `192.168.43.120`. Write it down = `<PC_IP>`.
4. Put the hotspot password into the password file: open `C:\keys\wifi_pass.txt` in **Notepad**, replace the line with the
   hotspot password (only the password, one line), save, close.
5. Hub on **COM3** (USB directly to the PC). Give it the new network and the PC address:
   ```
   py tools\provision.py --port COM3 --role hub --ssid "<HOTSPOT_NAME>" --pass-file C:\keys\wifi_pass.txt --gw <PC_IP>:8080 --token-file C:\keys\gw_token.txt
   ```
   It must end with `RESULT all written values read back`.
6. **Restart the hub**: unplug its USB, wait 3 s, plug in again.
7. Check: start the servers (section 2). Within ~10 s the stub window shows a `HUB_BOOT` line with `"status": 200`.
   To see the hub's settings any time: `py tools\provision.py --port COM3 --role hub --show`
   (look for `ssid=` and `gw=<PC_IP>:8080`).

Going back to the home network later: the same step 5 with the home Wi-Fi name, its password in the file, and the home PC address, then restart the hub.

## 2. Start the servers (two PowerShell windows)
Window 1, the gateway (the hub posts here):
```
py tools\gateway_stub.py --port 8080 --log demo.gw.jsonl --token-file C:\keys\gw_token.txt
```
Window 2, the dashboard:
```
py dashboard\dashboard.py --gateway-log demo.gw.jsonl
```
Open **http://127.0.0.1:8090/** in the browser. Leave both windows open. To stop: click the window, press **Ctrl+C**.
If Windows Firewall asks about Python on the new network: **Allow** (private and public).

### 2b. The website too (optional demo extra; dashboard/ is the tested deliverable)
The website is not in the release (branch feature/s8-webapp). A ready copy (with the built screens) and a small forwarder
were set up by Claude in a temporary folder:
`C:\Users\presh\AppData\Local\Temp\claude\836acfcf1c48023e\126e37ae-a2cf-481f-b124-06d97ed4da38\scratchpad`
(below: `<TMP>`). A PC restart or Windows clean-up can delete it; if `<TMP>\webapp_wt` is missing, ask Claude to set it up again (about 5 min).
The hub still posts to the gateway (window 1); the forwarder copies every accepted message to the website, so both screens get the same data.

Window 3, the website:
```
cd <TMP>\webapp_wt\webapp
py manage.py runserver 127.0.0.1:8000
```
Window 4, the forwarder (start it in the project folder, after window 1):
```
cd D:\application\S9-smart-ppe-kit
py <TMP>\forward_to_webapp.py demo.gw.jsonl
```
It prints one line per message (`-> 200` = delivered). Open **http://127.0.0.1:8000/** and log in with a user from
`C:\Users\presh\AppData\Local\SmartPPE\webapp\demo_users.txt` (open it in Notepad; **manager** or **admin**).
Stop windows 3 and 4 with **Ctrl+C**. The website keeps its own history (database in `%LOCALAPPDATA%\SmartPPE\webapp`).

## 3. Before the audience (2 minutes)
- Hub on COM3, motor + LED wired (see `docs/s9_residual_risk.md` and the S9 wiring sheet). 5 nodes powered.
- Dashboard shows HUB_BOOT/HUB_STATUS. Nodes show up within 6 min of the hub start (each sends a heartbeat every 6 min),
  or at once when a sensor changes and is held for 25 s.
- Put everything on and wait about 30 s: all WORN, vest COMPLIANT, motor quiet.

## 4. Demo script
1. All on -> COMPLIANT, motor quiet.
2. Take off a glove (pull the jumper / magnet away) -> about 25-30 s later: motor + LED alarm, dashboard NOT_WORN + alert.
3. Put it back -> about 25 s later the alarm stops.
4. Two items off, put one back -> alarm keeps going until the last one is back.
5. Hub restart (unplug/replug) -> nodes UNKNOWN, no alarm, they come back within 6 min.
6. (Long) unplug a node's power -> 13 min later OFFLINE + alarm.
Avoid demonstrating the boot FSR removal as the first item: its release can be slow (risk list).

## 5. If you must flash a board
Only if a board lost its firmware. The boards are on the **test build** (`--hooks`).
1. In the PowerShell window first: `$env:PATH = "C:\tools\arduino-cli;" + $env:PATH`
2. Plug the board into the PC. If its COM port does not appear (node asleep): unplug, **hold BOOT**, plug in, release BOOT.
3. Check the port: `py -m serial.tools.list_ports`
4. Flash (type = `foot` for boots, `glove`, `helmet`):
   ```
   py tools\node_build.py --type glove --hooks --upload COM9
   ```
   The tool flashes only **COM9 or COM6**. For another port, ask Claude (it needs a one-time override).
5. Its node settings (number, timings, key) stay stored. If the board was new or factory-reset, do section 6 as well.

## 6. Change a node's number (or set up a new node)
Node numbers: 1 left boot, 2 right boot, 3 left glove, 4 right glove, 5 helmet.
1. Node on the PC (USB). Run (example: make it node 3):
   ```
   py tools\provision.py --port COM7 --role node --test-key --node 3 --vest 1 --settle 0 --grace 25 --hb 360 --wait 90
   ```
2. When it prints **OWNER ACTION NEEDED: tap RESET**, tap the node's RESET button once.
3. It must end with `RESULT all written values read back`.
4. Then clear that node's old counter on the hub (so the hub does not ignore it as a replay):
   ```
   py tools\provision.py --port COM3 --role hub --reset-counter 3
   ```
   (`--reset-counter all` clears all five.)
5. Make sure no other powered board still has that node number.

## 7. Troubleshooting
| What you see | Likely cause | Do this |
|---|---|---|
| Dashboard empty, no HUB_BOOT | Hub not on the network / wrong PC address / hub not restarted / gateway window not running | Section 1 steps 3-7; restart the hub; check window 1 runs |
| Gateway window shows `401` | Wrong token | Re-run section 1 step 5 (with `--token-file C:\keys\gw_token.txt`), restart the hub |
| Hub log shows `UPL fail code=-1` | Hub cannot reach the PC | PC and hub on the same hotspot? Right `<PC_IP>`? Firewall allowed? Hub restarted? |
| One node never appears | No power, wrong node number, two boards with one number, or old counter on the hub | Check power; section 6; `--reset-counter <n>` |
| Alarm never stops | Some item is NOT_WORN or OFFLINE (or the FSR pad not fully pressed / released) | Look at the dashboard: which node is not WORN |
| Boot removal alarms late | FSR pad releases slowly (known, risk list) | Lift the weight clean off; press the pad once firmly and release |
| Motor runs at hub power-on, no node off | Expected only if a node is NOT_WORN/OFFLINE | Wait for the nodes to report; check the dashboard |
| COM port missing | Board asleep (nodes) or cable / USB hub | Tap RESET (node) or replug; hub always on a PC port directly |
