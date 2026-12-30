#!/usr/bin/env python3
"""PC side of the car simulator: talks to the fake car stereo (fakecar.py in the VM, forwarded to 127.0.0.1:8088)
and reads what the car heard.
  python carsim.py status                  phones, music link, call link, knobs
  python carsim.py watch                   live timeline of everything the car sees (Ctrl-C to stop)
  python carsim.py log [since-ms]          the timeline as JSON lines
  python carsim.py knob <name> <value>     pause_on_call 1|0, hfp 1|0, codec sbc|aac, name <text>
  python carsim.py profile <name>          a car personality: speaker, normal, call_pause, slow, autoplay, aac, narrowband
  python carsim.py pause|play|next|off|on  the car's buttons, car off (drops the phone), car on (connects it again)
  python carsim.py volume <0-127>          the car's volume knob
  python carsim.py rec start|stop          record the car speakers; stop prints the wav path in the VM
  python carsim.py pull <vm-wav> [out]     copy a recording to the PC (recordings/)
  python carsim.py gaps <wav>              when sound actually came out: silence/sound segments, ms
  python carsim.py mark <text>             drop a note into the car's timeline (e.g. "app said line X")
"""
import json, os, subprocess, sys, time, urllib.request, wave, struct, math

BASE = "http://127.0.0.1:8088"
HERE = os.path.dirname(os.path.abspath(__file__))
VM = os.path.join(HERE, "vm.sh")

def get(path):
    with urllib.request.urlopen(BASE + path, timeout=10) as r: return json.load(r)
def post(path):
    req = urllib.request.Request(BASE + path, method="POST", data=b"")
    with urllib.request.urlopen(req, timeout=90) as r: return json.load(r)   # a new car type restarts the audio stack
def fmt(e): return f"{time.strftime('%H:%M:%S', time.localtime(e['t']/1000))}.{e['t']%1000:03d} {e['src']:6} {e['ev']}"

def watch():
    since = get("/status")["t"] - 2000
    print("watching the fake car (Ctrl-C stops)")
    while True:
        for e in get(f"/log?since={since}"): print(fmt(e), flush=True); since = e["t"]
        time.sleep(0.5)

def gaps(path, thresh_db=-45.0, win_ms=20):
    """When the car speakers were silent and when they played, so a line that started in the app at T can be compared
    with when its sound really came out of the car. Prints the parts and returns them as (sound, start_ms, end_ms)."""
    w = wave.open(path, "rb"); n, ch, sw, rate = w.getnframes(), w.getnchannels(), w.getsampwidth(), w.getframerate()
    step = int(rate * win_ms / 1000); data = w.readframes(n); w.close()
    if sw != 2: raise SystemExit("expected a 16-bit wav")
    s = struct.unpack("<%dh" % (len(data) // 2), data)[::ch]
    segs, cur, start = [], None, 0
    for i in range(0, len(s) - step, step):
        chunk = s[i:i + step]; rms = math.sqrt(sum(x * x for x in chunk) / step) / 32768
        db = 20 * math.log10(rms) if rms > 0 else -120; on = db > thresh_db
        if on != cur:
            if cur is not None: segs.append((cur, start, i * 1000 // rate))
            cur, start = on, i * 1000 // rate
    segs.append((cur, start, len(s) * 1000 // rate))
    segs = [x for x in segs if x[2] - x[1] >= 100]
    for on, a, b in segs:
        print(f"{'SOUND  ' if on else 'silence'} {a/1000:7.2f}s to {b/1000:7.2f}s  ({b-a} ms)")
    return segs

def main(a):
    if not a: print(__doc__); return
    c = a[0]
    if c == "status":
        print(json.dumps(get("/status"), indent=1))
    elif c == "watch": watch()
    elif c == "log":
        for e in get(f"/log?since={a[1] if len(a) > 1 else 0}"): print(fmt(e))
    elif c == "knob": print(post(f"/knob/{a[1]}/{urllib.request.quote(a[2])}"))
    elif c in ("pause", "play", "next", "previous"): print(post(f"/player/{c}"))
    elif c == "off": print(post("/disconnect"))
    elif c == "on": print(post("/reconnect"))
    elif c == "profile": print(post(f"/profile/{a[1]}"))
    elif c == "volume": print(post(f"/volume/{a[1]}"))
    elif c == "rec": print(post(f"/rec/{a[1]}"))
    elif c == "mark": print(post("/mark/" + urllib.request.quote(" ".join(a[1:]))))
    elif c == "pull":
        out = a[2] if len(a) > 2 else os.path.join(HERE, "..", "recordings", os.path.basename(a[1]))
        os.makedirs(os.path.dirname(out), exist_ok=True)
        subprocess.run(["bash", VM, "ssh", f"cat {a[1]}"], stdout=open(out, "wb"), check=True); print(out)
    elif c == "gaps": gaps(a[1])
    else: print(__doc__)

if __name__ == "__main__":
    main(sys.argv[1:])
