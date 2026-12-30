#!/usr/bin/env python3
"""The fake car stereo. Runs inside the VM as user "car" (systemd user service) and serves HTTP on :8088, which
VirtualBox forwards to 127.0.0.1:8088 on the PC.

  GET  /status               adapter, phones connected, music link + call link state, knobs, recording
  GET  /log?since=<ms>       the timeline (JSON list): every Bluetooth event with a millisecond clock
  POST /knob/<name>/<value>  pause_on_call=1|0 (pause the phone's music while a call link is open, like some cars do),
                             hfp=1|0 (offer the hands-free profile at all), codec=sbc|aac, name=<text>
  POST /player/pause|play|next|previous   the car's own buttons (AVRCP to the phone)
  POST /disconnect           drop the phone, like turning the car off
  POST /reconnect            the car connects the phone again (ignition back on)
  POST /profile/<name>       a car personality: speaker, normal, call_pause, slow, autoplay, aac, narrowband
  POST /volume/<0-127>       the car's volume knob (absolute volume to the phone)
  POST /rec/start|stop       record what comes out of the car speakers (wav in /tmp/carsim)

Where the facts come from: BlueZ over D-Bus (connections, the music stream, the phone's player) and btmon
(the raw radio: call-link open/close, music stream start/suspend, hands-free AT commands, button presses).
"""
import json, os, re, subprocess, threading, time, urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import dbus, dbus.mainloop.glib, dbus.service
from gi.repository import GLib

HOME = os.path.expanduser("~")
WP_CONF = f"{HOME}/.config/wireplumber/wireplumber.conf.d/50-carsim.conf"
WP_LUA = f"{HOME}/.config/wireplumber/bluetooth.lua.d/50-carsim.lua"
REC_DIR = "/tmp/carsim"
LOG_MAX = 8000

state = {
    "knobs": {"pause_on_call": 1, "hfp": 1, "codec": "sbc", "name": "CARSIM", "msbc": 1, "restart_mute_ms": 0, "autoplay": 0},
    "profile": "normal",
    "phones": {},          # mac -> {name, connected, path}
    "music": "none",       # BlueZ MediaTransport1 State: idle / pending / active
    "player": "none",      # the phone's player status: playing / paused / stopped
    "track": "",
    "call_link": "closed", # SCO: requested / open / closed
    "sco_handles": set(),
    "rec": None,           # {"file":..., "started": ms, "proc": Popen}
    "paused_by_us": False,
}
log = []
lock = threading.Lock()
bus = None
player_path = None

def now_ms(): return int(time.time() * 1000)

def add(src, ev, **extra):
    e = {"t": now_ms(), "src": src, "ev": ev}
    e.update(extra)
    with lock:
        log.append(e)
        del log[:-LOG_MAX]
    print(time.strftime("%H:%M:%S"), src, ev, extra if extra else "", flush=True)

# ---------- BlueZ over D-Bus ----------
def objects():
    om = dbus.Interface(bus.get_object("org.bluez", "/"), "org.freedesktop.DBus.ObjectManager")
    return om.GetManagedObjects()

def scan_objects():
    global player_path
    for path, ifaces in objects().items():
        if "org.bluez.Device1" in ifaces:
            d = ifaces["org.bluez.Device1"]
            state["phones"][str(d.get("Address", "?"))] = {"name": str(d.get("Name", d.get("Alias", "?"))),
                                                           "connected": bool(d.get("Connected", False)), "path": str(path)}
        if "org.bluez.MediaPlayer1" in ifaces:
            player_path = str(path)
            p = ifaces["org.bluez.MediaPlayer1"]
            state["player"] = str(p.get("Status", "none"))
        if "org.bluez.MediaTransport1" in ifaces:
            state["music"] = str(ifaces["org.bluez.MediaTransport1"].get("State", "none"))

def on_props(iface, changed, invalidated, path):
    global player_path
    path = str(path)
    if iface == "org.bluez.Device1":
        if "Connected" in changed:
            c = bool(changed["Connected"])
            mac = path.rsplit("dev_", 1)[-1].replace("_", ":")
            name = state["phones"].get(mac, {}).get("name", "?")
            try: name = str(dbus.Interface(bus.get_object("org.bluez", path), "org.freedesktop.DBus.Properties").Get("org.bluez.Device1", "Alias"))
            except Exception: pass
            state["phones"][mac] = {"name": name, "connected": c, "path": path}
            add("bluez", f"phone {'CONNECTED' if c else 'DISCONNECTED'}: {name} {mac}")
            if c: trust(path)
            if c and int(state["knobs"]["autoplay"]): GLib.timeout_add(3000, lambda: (add("car", "car presses Play on connect (auto-play habit)"), player("Play")) and False)
        if "Paired" in changed and bool(changed["Paired"]): add("bluez", "phone paired"); trust(path)
    elif iface == "org.bluez.MediaTransport1":
        if "State" in changed:
            state["music"] = str(changed["State"])
            add("bluez", f"music link {state['music']}")
            if state["music"] == "active" and int(state["knobs"]["restart_mute_ms"]): slow_car_mute()
        if "Volume" in changed:
            add("bluez", f"music volume {int(changed['Volume'])}/127")
    elif iface == "org.bluez.MediaPlayer1":
        player_path = path
        if "Status" in changed:
            state["player"] = str(changed["Status"])
            add("bluez", f"phone player {state['player']}")
        if "Track" in changed:
            t = changed["Track"]
            state["track"] = f"{t.get('Artist', '')} - {t.get('Title', '')}".strip(" -")
            if state["track"]: add("bluez", f"track {state['track']}")

def on_added(path, ifaces):
    global player_path
    if "org.bluez.MediaPlayer1" in ifaces: player_path = str(path); add("bluez", "phone offers its player (AVRCP)")
    if "org.bluez.MediaTransport1" in ifaces:
        c = ifaces["org.bluez.MediaTransport1"]
        add("bluez", f"music link offered: codec {int(c.get('Codec', -1))} (0 = SBC, 2 = AAC)")

def on_removed(path, ifaces):
    global player_path
    if "org.bluez.MediaTransport1" in ifaces: state["music"] = "none"; add("bluez", "music link gone")
    if "org.bluez.MediaPlayer1" in ifaces: player_path = None; state["player"] = "none"

class Agent(dbus.service.Object):
    """The car's pairing agent: no screen, no PIN, says yes to everything (a phone's first A2DP open was
    rejected with "Authentication attempt without agent" when there was none)."""
    @dbus.service.method("org.bluez.Agent1", in_signature="", out_signature="")
    def Release(self): pass
    @dbus.service.method("org.bluez.Agent1", in_signature="os", out_signature="")
    def AuthorizeService(self, device, uuid): add("car", f"authorized service {uuid[4:8]} for {device.rsplit('dev_',1)[-1]}"); trust(device)
    @dbus.service.method("org.bluez.Agent1", in_signature="ou", out_signature="")
    def RequestConfirmation(self, device, passkey): add("car", f"pairing confirmed (passkey {passkey})"); trust(device)
    @dbus.service.method("org.bluez.Agent1", in_signature="o", out_signature="")
    def RequestAuthorization(self, device): add("car", "pairing authorized"); trust(device)
    @dbus.service.method("org.bluez.Agent1", in_signature="o", out_signature="s")
    def RequestPinCode(self, device): return "0000"
    @dbus.service.method("org.bluez.Agent1", in_signature="o", out_signature="u")
    def RequestPasskey(self, device): return dbus.UInt32(0)
    @dbus.service.method("org.bluez.Agent1", in_signature="ouq", out_signature="")
    def DisplayPasskey(self, device, passkey, entered): pass
    @dbus.service.method("org.bluez.Agent1", in_signature="os", out_signature="")
    def DisplayPinCode(self, device, pincode): pass
    @dbus.service.method("org.bluez.Agent1", in_signature="", out_signature="")
    def Cancel(self): pass

def trust(path):
    """A car trusts a paired phone, so its music and call links open without asking."""
    try:
        p = dbus.Interface(bus.get_object("org.bluez", path), "org.freedesktop.DBus.Properties")
        if not p.Get("org.bluez.Device1", "Trusted"): p.Set("org.bluez.Device1", "Trusted", True); add("car", "phone trusted")
    except Exception as e: add("car", f"trust failed: {e}")

def register_agent():
    try:
        Agent(bus, "/carsim/agent")
        m = dbus.Interface(bus.get_object("org.bluez", "/org/bluez"), "org.bluez.AgentManager1")
        m.RegisterAgent("/carsim/agent", "NoInputNoOutput"); m.RequestDefaultAgent("/carsim/agent")
        add("car", "pairing agent on (no PIN, says yes)")
    except Exception as e: add("car", f"agent failed: {e}")

def be_visible():
    """A car is always there to be found: discoverable + pairable with no timeout (BlueZ hides the adapter
    after 3 minutes by default)."""
    try:
        props = dbus.Interface(bus.get_object("org.bluez", "/org/bluez/hci0"), "org.freedesktop.DBus.Properties")
        for k, v in (("Powered", True), ("DiscoverableTimeout", dbus.UInt32(0)), ("PairableTimeout", dbus.UInt32(0)),
                     ("Pairable", True), ("Discoverable", True), ("Alias", state["knobs"]["name"])):
            props.Set("org.bluez.Adapter1", k, v)
        add("car", "car visible to phones (discoverable, pairable, no timeout)")
    except Exception as e:
        add("car", f"could not set adapter visibility: {e}")

def player(cmd):
    if not player_path: return "no player (phone not connected?)"
    try:
        getattr(dbus.Interface(bus.get_object("org.bluez", player_path), "org.bluez.MediaPlayer1"), cmd)()
        add("car", f"car button {cmd}")
        return "ok"
    except Exception as e:
        add("car", f"car button {cmd} failed: {e}"); return str(e)

def disconnect_all():
    out = []
    for mac, p in state["phones"].items():
        if p["connected"]:
            try: dbus.Interface(bus.get_object("org.bluez", p["path"]), "org.bluez.Device1").Disconnect(); out.append(mac)
            except Exception as e: out.append(f"{mac}: {e}")
    add("car", f"car off: dropped {out}")
    return out

# ---------- btmon: the raw radio ----------
BTMON_PATTERNS = [
    (re.compile(r"HCI Event: Connection Request"), "conn_request"),
    (re.compile(r"Link type: (e?SCO)"), "link_type"),
    (re.compile(r"HCI Event: Synchronous Connect Complete"), "sco_complete"),
    (re.compile(r"HCI Event: Disconnect Complete"), "disc"),
    (re.compile(r"Handle: (\d+)"), "handle"),
    (re.compile(r"Status: (.+)"), "status"),
    (re.compile(r"AVDTP: (Start|Suspend|Open|Close|Abort|Set Configuration)"), "avdtp"),
    (re.compile(r"Operation: 0x[0-9a-f]+ \((\w+)\)"), "avrcp"),
    (re.compile(r"(AT\+[A-Z]+[=?]?[^\s\\]*|\+[A-Z]{3,5}:[^\\]*)"), "at"),
    (re.compile(r"Reason: (.+)"), "reason"),
]

def btmon_thread():
    try:
        p = subprocess.Popen(["sudo", "-n", "btmon"], stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, bufsize=1)
    except Exception as e:
        add("btmon", f"could not start btmon: {e}"); return
    read_btmon(p.stdout)


def read_btmon(lines):
    """Turns btmon's text into events. `ctx` is what the last packet header was, so the detail lines under it mean
    something. Takes any iterable of lines, so the tests can feed it saved output."""
    ctx = None
    for line in lines:
        line = line.rstrip()
        for rx, kind in BTMON_PATTERNS:
            m = rx.search(line)
            if not m: continue
            if kind == "conn_request": ctx = "req"
            elif kind == "link_type" and ctx == "req":
                state["call_link"] = "requested"; add("btmon", f"call link REQUESTED by the phone ({m.group(1)})"); ctx = None
            elif kind == "sco_complete": ctx = "sco"
            elif kind == "disc": ctx = "disc"
            elif kind == "handle":
                h = int(m.group(1))
                if ctx == "sco":
                    state["sco_handles"].add(h); state["call_link"] = "open"; add("btmon", f"call link OPEN (handle {h})"); on_call_link(True); ctx = None
                elif ctx == "disc" and h in state["sco_handles"]:
                    state["sco_handles"].discard(h); state["call_link"] = "closed"; add("btmon", f"call link CLOSED (handle {h})"); on_call_link(False); ctx = None
            elif kind == "status" and ctx == "sco" and "Success" not in m.group(1):
                add("btmon", f"call link FAILED: {m.group(1)}"); state["call_link"] = "closed"; ctx = None
            elif kind == "avdtp":
                add("btmon", f"music stream {m.group(1).lower()}")
            elif kind == "avrcp":
                add("btmon", f"button {m.group(1)}")
            elif kind == "at":
                add("btmon", f"hands-free {m.group(1)}")
            elif kind == "reason" and ctx == "disc":
                add("btmon", f"disconnect reason: {m.group(1)}"); ctx = None
            break

def on_call_link(opened):
    """What some cars do: music stops while the phone-call link is open, then comes back."""
    if not int(state["knobs"]["pause_on_call"]): return
    if opened and state["player"] == "playing":
        state["paused_by_us"] = True; add("car", "car pauses the music for the call link"); player("Pause")
    elif not opened and state["paused_by_us"]:
        state["paused_by_us"] = False; add("car", "car resumes the music after the call link"); player("Play")

# ---------- car personalities ----------
PROFILES = {
    "speaker":    dict(hfp=0, pause_on_call=0, restart_mute_ms=0, autoplay=0, codec="sbc", msbc=1),   # plain speaker or FM transmitter, no mic
    "normal":     dict(hfp=1, pause_on_call=0, restart_mute_ms=0, autoplay=0, codec="sbc", msbc=1),   # music + hands-free, never pauses music
    "call_pause": dict(hfp=1, pause_on_call=1, restart_mute_ms=0, autoplay=0, codec="sbc", msbc=1),   # pauses music whenever the call link opens
    "slow":       dict(hfp=1, pause_on_call=1, restart_mute_ms=1500, autoplay=0, codec="sbc", msbc=1),  # swallows 1.5 s after a stream restart
    "autoplay":   dict(hfp=1, pause_on_call=0, restart_mute_ms=0, autoplay=1, codec="sbc", msbc=1),   # presses Play when the phone connects
    "aac":        dict(hfp=1, pause_on_call=0, restart_mute_ms=0, autoplay=0, codec="aac", msbc=1),   # newer head unit: AAC music
    "narrowband": dict(hfp=1, pause_on_call=1, restart_mute_ms=0, autoplay=0, codec="sbc", msbc=0),   # old hands-free: phone-quality call audio only
}
def restart_audio():
    """New Bluetooth roles / codecs need the session manager to re-read its config. Restarting WirePlumber ALONE
    leaves the new instance unable to activate the phone's music node: every stream stays "pending" and drops
    5 s later, with no error anywhere. PipeWire and WirePlumber restarted together come back like a boot; then
    the car-speaker stream (parec) is restarted and the null sink made the default again."""
    subprocess.run(["systemctl", "--user", "restart", "pipewire", "pipewire-pulse", "wireplumber"]); time.sleep(3)
    subprocess.run(["systemctl", "--user", "restart", "carspeakers"])
    for _ in range(20):
        if b"carspeakers" in subprocess.run(["pactl", "list", "short", "sinks"], capture_output=True).stdout: break
        time.sleep(0.5)
    subprocess.run(["pactl", "set-default-sink", "carspeakers"]); time.sleep(2)

def set_profile(name):
    if name not in PROFILES: return f"unknown profile {name} (have {', '.join(PROFILES)})"
    want = PROFILES[name]; relink = any(str(state["knobs"][k]) != str(v) for k, v in want.items() if k in ("hfp", "codec", "msbc"))
    for k, v in want.items(): state["knobs"][k] = v
    state["profile"] = name; add("knob", f"car profile = {name} {want}")
    if not int(state["knobs"]["restart_mute_ms"]):
        try: os.remove(f"{REC_DIR}/mute_until")
        except Exception: pass
    if relink:
        write_wp_conf(); restart_audio()
        add("knob", "audio stack restarted for the new links; reconnecting the phone"); reconnect()
    return "ok"

def reconnect():
    """The car connects the phone itself (ignition back on): drop, then connect, like a head unit does."""
    disconnect_all(); time.sleep(3)
    for mac in list(state["phones"]):
        r = subprocess.run(["sudo", "-n", "bluetoothctl", "connect", mac], capture_output=True, text=True, timeout=40)
        add("car", f"car connects {mac}: {(r.stdout.strip().splitlines() or ['?'])[-1]}")
    return "ok"

def set_volume(v):
    """The car's volume knob: absolute volume on the music link (the phone follows it)."""
    for path, ifaces in objects().items():
        if "org.bluez.MediaTransport1" in ifaces:
            try:
                dbus.Interface(bus.get_object("org.bluez", path), "org.freedesktop.DBus.Properties").Set("org.bluez.MediaTransport1", "Volume", dbus.UInt16(int(v)))
                add("car", f"car volume knob -> {v}/127"); return "ok"
            except Exception as e: return str(e)
    return "no music link"

def slow_car_mute():
    """Old head unit re-syncing: the speakers stay silent for restart_mute_ms after the music stream (re)starts."""
    ms = int(state["knobs"]["restart_mute_ms"])
    os.makedirs(REC_DIR, exist_ok=True)
    with open(f"{REC_DIR}/mute_until", "w") as f: f.write(str(now_ms() + ms))
    add("car", f"slow car: speakers silent for the next {ms} ms (stream restart)")

# ---------- knobs ----------
def write_wp_conf():
    """WirePlumber 0.4 (Ubuntu 24.04) reads Lua in bluetooth.lua.d; 0.5 reads SPA-JSON in wireplumber.conf.d. Both written."""
    roles = "[ a2dp_sink hfp_hf hsp_hs ]" if int(state["knobs"]["hfp"]) else "[ a2dp_sink ]"
    codecs = {"sbc": "[ sbc sbc_xq ]", "aac": "[ sbc sbc_xq aac ]"}.get(state["knobs"]["codec"], "[ sbc ]")
    msbc = "true" if int(state["knobs"].get("msbc", 1)) else "false"
    os.makedirs(os.path.dirname(WP_CONF), exist_ok=True)
    with open(WP_CONF, "w") as f:
        f.write("monitor.bluez.properties = {\n  bluez5.roles = %s\n  bluez5.codecs = %s\n  bluez5.enable-sbc-xq = true\n"
                "  bluez5.enable-msbc = %s\n  bluez5.enable-hw-volume = true\n  bluez5.hfphsp-backend = \"native\"\n}\n" % (roles, codecs, msbc))
    os.makedirs(os.path.dirname(WP_LUA), exist_ok=True)
    with open(WP_LUA, "w") as f:
        f.write('bluez_monitor.properties = {\n  ["bluez5.roles"] = "%s",\n  ["bluez5.codecs"] = "%s",\n  ["bluez5.enable-sbc-xq"] = true,\n'
                '  ["bluez5.enable-msbc"] = %s,\n  ["bluez5.enable-hw-volume"] = true,\n  ["bluez5.hfphsp-backend"] = "native",\n}\n' % (roles, codecs, msbc))

def set_knob(name, value):
    if name not in state["knobs"]: return f"unknown knob {name}"
    state["knobs"][name] = value if name in ("codec", "name") else int(value)
    add("knob", f"{name} = {value}")
    if name in ("hfp", "codec", "msbc"):
        write_wp_conf(); restart_audio()
        add("knob", "audio stack restarted; the phone must reconnect to see the change")
    if name == "name":
        subprocess.run(["bluetoothctl", "system-alias", value])
    return "ok"

# ---------- recording the car speakers ----------
def rec(cmd):
    if cmd == "start":
        if state["rec"]: return "already recording " + state["rec"]["file"]
        os.makedirs(REC_DIR, exist_ok=True)
        # Always the car speakers themselves (a WirePlumber restart can move the default sink back to the unused sound card).
        f = f"{REC_DIR}/car-{time.strftime('%H%M%S')}.wav"
        p = subprocess.Popen(["parecord", "--file-format=wav", "--rate=44100", "--channels=1", "-d", "carspeakers.monitor", f])
        state["rec"] = {"file": f, "started": now_ms(), "proc": p}
        add("rec", f"recording car speakers to {f}")
        return f
    if cmd == "stop":
        r = state["rec"]
        if not r: return "not recording"
        r["proc"].terminate(); r["proc"].wait(timeout=5); state["rec"] = None
        add("rec", f"recording stopped {r['file']}")
        return r["file"]
    return "start|stop"

# ---------- HTTP ----------
class H(BaseHTTPRequestHandler):
    def _send(self, obj, code=200):
        b = json.dumps(obj, default=str).encode()
        self.send_response(code); self.send_header("Content-Type", "application/json"); self.send_header("Content-Length", str(len(b)))
        self.end_headers(); self.wfile.write(b)
    def log_message(self, *a): pass
    def do_GET(self):
        if self.path.startswith("/status"):
            s = {k: v for k, v in state.items() if k not in ("sco_handles", "rec")}
            s["sco_handles"] = sorted(state["sco_handles"]); s["rec"] = state["rec"]["file"] if state["rec"] else None
            s["t"] = now_ms(); self._send(s)
        elif self.path.startswith("/log"):
            m = re.search(r"since=(\d+)", self.path); since = int(m.group(1)) if m else 0
            with lock: self._send([e for e in log if e["t"] > since])
        else: self._send({"error": "unknown"}, 404)
    def do_POST(self):
        parts = self.path.strip("/").split("/")
        if parts[0] == "knob" and len(parts) == 3: self._send({"result": set_knob(parts[1], parts[2])})
        elif parts[0] == "player" and len(parts) == 2: self._send({"result": player(parts[1].capitalize())})
        elif parts[0] == "disconnect": self._send({"result": disconnect_all()})
        elif parts[0] == "reconnect": self._send({"result": reconnect()})
        elif parts[0] == "profile" and len(parts) == 2: self._send({"result": set_profile(parts[1])})
        elif parts[0] == "volume" and len(parts) == 2: self._send({"result": set_volume(parts[1])})
        elif parts[0] == "rec" and len(parts) == 2: self._send({"result": rec(parts[1])})
        elif parts[0] == "mark": self._send({"result": add("note", urllib.parse.unquote(parts[1]) if len(parts) > 1 else "mark")})
        else: self._send({"error": "unknown"}, 404)

def main():
    global bus
    dbus.mainloop.glib.DBusGMainLoop(set_as_default=True)
    bus = dbus.SystemBus()
    bus.add_signal_receiver(on_props, dbus_interface="org.freedesktop.DBus.Properties", signal_name="PropertiesChanged", path_keyword="path")
    bus.add_signal_receiver(on_added, dbus_interface="org.freedesktop.DBus.ObjectManager", signal_name="InterfacesAdded")
    bus.add_signal_receiver(on_removed, dbus_interface="org.freedesktop.DBus.ObjectManager", signal_name="InterfacesRemoved")
    scan_objects()
    register_agent()
    be_visible()
    for p in state["phones"].values(): trust(p["path"])
    if not os.path.exists(WP_CONF): write_wp_conf()
    threading.Thread(target=btmon_thread, daemon=True).start()
    srv = ThreadingHTTPServer(("0.0.0.0", 8088), H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    add("car", f"fake car up; phones known: {len(state['phones'])}, player: {player_path is not None}")
    GLib.MainLoop().run()

if __name__ == "__main__":
    main()
