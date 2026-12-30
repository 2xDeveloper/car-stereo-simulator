#!/usr/bin/env python3
"""PC side of the car speakers: plays the fake car's audio (from carspeakers.py in the VM, TCP 127.0.0.1:4720)
on a real output device, so the phone's mic hears what the "car" plays.
  python carspeaker.py [device-name-substring]      default: the PC's default output
Set CAR_GAIN (0 to 1) for the volume. Keeps reconnecting while the VM is down. Ctrl-C stops it.
"""
import os, socket, sys, time
import numpy as np
import sounddevice as sd

RATE, CH, FRAME = 48000, 2, 4
GAIN = float(os.environ.get("CAR_GAIN", "0.3"))
WANT = sys.argv[1] if len(sys.argv) > 1 else None

def pick_device():
    if not WANT: return None
    for i, d in enumerate(sd.query_devices()):   # prefer MME: WASAPI came out about 10 dB quieter on the test PC
        if WANT.lower() in d["name"].lower() and d["max_output_channels"] >= CH and sd.query_hostapis(d["hostapi"])["name"] == "MME":
            return i
    for i, d in enumerate(sd.query_devices()):
        if WANT.lower() in d["name"].lower() and d["max_output_channels"] >= CH: return i
    return None

def play_once(dev):
    s = socket.create_connection(("127.0.0.1", 4720), timeout=5); s.settimeout(None)
    name = sd.query_devices(dev)["name"] if dev is not None else sd.query_devices(kind="output")["name"]
    print(time.strftime("%H:%M:%S"), "car speakers playing on:", name, flush=True)
    buf = b""
    with sd.RawOutputStream(samplerate=RATE, channels=CH, dtype="int16", device=dev, blocksize=0, latency=0.08) as out:
        while True:
            chunk = s.recv(9600)
            if not chunk: break
            buf += chunk
            n = len(buf) - len(buf) % FRAME
            out.write((np.frombuffer(buf[:n], dtype=np.int16).astype(np.float32) * GAIN).astype(np.int16).tobytes()); buf = buf[n:]
    s.close()

def main():
    dev = pick_device()
    while True:
        try: play_once(dev)
        except (ConnectionRefusedError, socket.timeout, OSError) as e:
            time.sleep(2); continue
        print(time.strftime("%H:%M:%S"), "stream ended; reconnecting", flush=True); time.sleep(1)

if __name__ == "__main__":
    main()
