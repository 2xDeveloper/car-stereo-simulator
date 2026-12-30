"""The silence finder on a made-up recording: 1 s silent, 1 s of tone, 0.5 s silent, 1 s of tone."""
import math
import os
import struct
import sys
import tempfile
import unittest
import wave

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "pc"))
import carsim  # noqa: E402

RATE = 44100


def make_wav(path, parts):
    samples = []
    for loud, seconds in parts:
        for i in range(int(RATE * seconds)):
            samples.append(int(8000 * math.sin(2 * math.pi * 440 * i / RATE)) if loud else 0)
    with wave.open(path, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(RATE)
        w.writeframes(struct.pack("<%dh" % len(samples), *samples))


class Gaps(unittest.TestCase):
    def test_finds_every_part(self):
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "car.wav")
            make_wav(path, [(False, 1), (True, 1), (False, 0.5), (True, 1)])
            found = carsim.gaps(path)
        self.assertEqual([on for on, _, _ in found], [False, True, False, True])
        edges = [start for _, start, _ in found] + [found[-1][2]]
        for got, want in zip(edges, [0, 1000, 2000, 2500, 3500]):
            self.assertLessEqual(abs(got - want), 20)   # one 20 ms window


if __name__ == "__main__":
    unittest.main()
