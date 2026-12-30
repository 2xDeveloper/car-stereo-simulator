# Car stereo simulator

[![tests](https://github.com/2xDeveloper/car-stereo-simulator/actions/workflows/tests.yml/badge.svg)](https://github.com/2xDeveloper/car-stereo-simulator/actions/workflows/tests.yml)

A fake Bluetooth car stereo, all in software. A Linux virtual machine takes over the PC's Bluetooth adapter and shows up on an iPhone as a car, so audio apps can be tested at a desk instead of in a parked car.

I built it because an app of mine worked at home and broke in a friend's car, and I had no way to see what the car saw.

```mermaid
flowchart TB
    phone[iPhone] <-- "Bluetooth: music, calls, buttons" --> car
    subgraph vm [Ubuntu VM]
        car[BlueZ and PipeWire] --> brain[fakecar.py]
        car --> spk[carspeakers.py]
    end
    brain <-- "HTTP :8088" --> cli[carsim.py]
    spk -- "TCP :4720" --> out[PC speakers]
```

## What it does

- Pairs with a phone as a car audio device, with a music link (A2DP) and a hands-free call link (HFP)
- Logs everything the car sees with a millisecond clock: connects, the music stream starting and stopping, call links, hands-free commands, button presses
- Records what comes out of the car speakers, then finds every gap in the sound
- Presses the car's own buttons and turns its volume knob from the command line
- Turns the car off and on again

## Car types

Cars handle the same phone differently, so the simulator has seven personalities:

| Name | What it copies |
| --- | --- |
| `speaker` | A plain speaker or FM transmitter with no mic |
| `normal` | Music and hands-free, never touches the music |
| `call_pause` | Pauses the music whenever a call link opens |
| `slow` | Loses the first 1.5 s after the music stream restarts |
| `autoplay` | Presses Play as soon as the phone connects |
| `aac` | A newer head unit that takes AAC music |
| `narrowband` | An older hands-free kit with phone-quality calls |

## What it found

On its first full night it ran 60 trials: 15 situations in 4 car types. It reproduced the bug from my friend's car, where the music paused and only the last word of an answer came through.

The timeline showed the cause was the app, not the car. The app kept switching its audio session between listening and playing. Each switch made iOS pause the music and rebuild the Bluetooth stream, and it happened on all 16 questions that got an answer.

## How it works

- `vm/fakecar.py` watches BlueZ over D-Bus and reads the raw radio log from `btmon`. It puts both on one timeline and serves it over HTTP.
- `vm/setup.sh` turns a fresh Ubuntu 24.04 VM into the car: device class, codecs, a pairing agent that needs no PIN, and a virtual speaker.
- `vm/carspeakers.py` streams the car's sound to the PC over TCP, because VirtualBox's own sound card stalled.
- `pc/vm.sh` creates, installs, starts and updates the VM.
- `pc/carsim.py` is the command line: live timeline, knobs, buttons, recording and the gap finder.

## Run it

You need Windows with Git Bash, VirtualBox 7, Python 3, a USB Bluetooth adapter and the Ubuntu Server 24.04 ISO.

```bash
pip install -r requirements.txt
bash pc/vm.sh usb                          # find your adapter's USB ids
export BT_VENDOR=0bda BT_PRODUCT=0852      # put yours here
bash pc/vm.sh create
bash pc/vm.sh install                      # about 15 minutes
bash pc/vm.sh ssh 'bash -s' < vm/setup.sh
bash pc/vm.sh push
bash pc/vm.sh speakers &                   # the car's sound on the PC speakers
python pc/carsim.py watch                  # the live timeline
```

Then pair the phone with **CARSIM** in its Bluetooth settings. While the VM runs, Windows can't use that Bluetooth adapter.

```bash
python pc/carsim.py profile slow           # become a different car
python pc/carsim.py rec start
python pc/carsim.py rec stop               # prints the file name in the VM
python pc/carsim.py pull /tmp/carsim/car-120000.wav
python pc/carsim.py gaps recordings/car-120000.wav
```

## Tests

```bash
python -m unittest discover tests
```

These cover the radio log reader and the gap finder. They need no VM, phone or Bluetooth.

## Limits

- Only tested with one Realtek adapter and iPhones.
- It copies how cars behave on the Bluetooth link. It is not CarPlay.
- The pairing agent says yes to every phone, so run it only while testing.
