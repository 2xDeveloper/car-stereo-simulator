#!/usr/bin/env python3
"""Runs INSIDE the VM: streams the car speakers to the PC. VirtualBox's emulated sound card stalled on the
test PC, so the fake car's default sink is a PipeWire null sink ("carspeakers") and whatever the phone plays into
the car is sent as raw PCM (s16le, 48 kHz, stereo) over TCP :4720 (VirtualBox forwards it to the PC, where
carspeaker.py plays it on the real speakers). One listener at a time; parec is restarted per connection.

The "slow car" habit: /tmp/carsim/mute_until holds a clock (ms) written by fakecar.py when the music stream
restarts; until then the speakers stay silent, like an old head unit re-syncing after a gap.
"""
import os, socket, subprocess, time

MUTE = "/tmp/carsim/mute_until"

def mute_until():
    try:
        with open(MUTE) as f: return int(f.read().strip() or 0)
    except Exception: return 0

def serve():
    srv = socket.socket(); srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    srv.bind(("0.0.0.0", 4720)); srv.listen(1)
    print("car speakers: waiting for the PC on :4720", flush=True)
    while True:
        conn, addr = srv.accept(); conn.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        print("PC connected", addr, flush=True)
        p = subprocess.Popen(["parec", "-d", "carspeakers.monitor", "--format=s16le", "--rate=48000", "--channels=2",
                              "--raw", "--latency-msec=40"], stdout=subprocess.PIPE)
        until, checked = 0, 0
        try:
            while True:
                chunk = p.stdout.read(1920)   # 10 ms
                if not chunk: break
                now = time.time() * 1000
                if now - checked > 100: until, checked = mute_until(), now
                if now < until: chunk = bytes(len(chunk))
                conn.sendall(chunk)
        except (BrokenPipeError, ConnectionResetError, OSError):
            pass
        finally:
            p.kill(); conn.close(); print("PC gone; stream stopped", flush=True); time.sleep(0.2)

if __name__ == "__main__":
    os.makedirs("/tmp/carsim", exist_ok=True)
    serve()
