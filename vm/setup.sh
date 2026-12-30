#!/usr/bin/env bash
# Runs INSIDE the VM, once (bash pc/vm.sh ssh 'bash -s' < vm/setup.sh): turns the Ubuntu box into a car stereo
# for the iPhone. Music link (A2DP sink) and hands-free phone-call link (HFP) come from PipeWire + BlueZ;
# the adapter advertises as a car-audio device.
set -eu
export DEBIAN_FRONTEND=noninteractive
sudo apt-get update -q
sudo apt-get install -y -q bluez bluez-tools pipewire pipewire-audio pipewire-pulse wireplumber libspa-0.2-bluetooth \
  pulseaudio-utils alsa-utils sox python3-dbus python3-gi

# Look like a car to the phone: Class 0x240420 = Audio/Video major, "Car audio" minor, Rendering + Audio services.
sudo mkdir -p /etc/bluetooth/main.conf.d
sudo tee /etc/bluetooth/main.conf.d/carsim.conf >/dev/null <<'EOF'
[General]
Name = CARSIM
Class = 0x240420
DiscoverableTimeout = 0
PairableTimeout = 0
JustWorksRepairing = always
FastConnectable = true
[Policy]
AutoEnable = true
EOF

# PipeWire: be the receiving end (sink) of music and the hands-free unit of calls. Cars mostly speak SBC only.
mkdir -p ~/.config/wireplumber/wireplumber.conf.d
cat > ~/.config/wireplumber/wireplumber.conf.d/50-carsim.conf <<'EOF'
monitor.bluez.properties = {
  bluez5.roles = [ a2dp_sink hfp_hf hsp_hs ]
  bluez5.codecs = [ sbc sbc_xq ]
  bluez5.enable-sbc-xq = true
  bluez5.enable-msbc = true
  bluez5.enable-hw-volume = true
  bluez5.hfphsp-backend = "native"
}
EOF

# WirePlumber 0.4 (what Ubuntu 24.04 ships) reads Lua instead; same settings.
mkdir -p ~/.config/wireplumber/bluetooth.lua.d
cat > ~/.config/wireplumber/bluetooth.lua.d/50-carsim.lua <<'EOF'
bluez_monitor.properties = {
  ["bluez5.roles"] = "[ a2dp_sink hfp_hf hsp_hs ]",
  ["bluez5.codecs"] = "[ sbc sbc_xq ]",
  ["bluez5.enable-sbc-xq"] = true,
  ["bluez5.enable-msbc"] = true,
  ["bluez5.enable-hw-volume"] = true,
  ["bluez5.hfphsp-backend"] = "native",
}
EOF

# The car speakers: a null sink the phone's music lands in; carspeakers.py streams it to the PC (VirtualBox's
# emulated sound card stalled on the test PC).
mkdir -p ~/.config/pipewire/pipewire.conf.d
cat > ~/.config/pipewire/pipewire.conf.d/50-carspeakers.conf <<'EOF'
context.objects = [
  { factory = adapter
    args = { factory.name = support.null-audio-sink node.name = carspeakers node.description = "Car speakers"
             media.class = Audio/Sink object.linger = true audio.position = [ FL FR ] audio.rate = 48000 } }
]
EOF

# PipeWire runs for user "car" without anyone logged in.
sudo usermod -aG bluetooth,audio car
sudo loginctl enable-linger car
# The VirtualBox sound card is dead weight (the host side stalls): keep WirePlumber from touching it.
mkdir -p ~/.config/wireplumber/main.lua.d
cat > ~/.config/wireplumber/main.lua.d/51-carsim-no-alsa.lua <<'EOF2'
-- the VirtualBox sound card stalls (host WASAPI); a session manager restart hangs on it and never links the phone
table.insert(alsa_monitor.rules, {
  matches = { { { "device.name", "matches", "alsa_card.pci-*" } } },
  apply_properties = { ["device.disabled"] = true },
})
EOF2
systemctl --user enable --now pipewire pipewire-pulse wireplumber || true
systemctl --user restart pipewire pipewire-pulse wireplumber; sleep 3
pactl set-default-sink carspeakers || true
sudo systemctl enable bluetooth; sudo systemctl restart bluetooth; sleep 2

# Pair like a car: discoverable, no PIN ("just works").
sudo bluetoothctl power on
sudo bluetoothctl pairable on
sudo bluetoothctl discoverable on
sudo bluetoothctl system-alias CARSIM >/dev/null
sudo hciconfig hci0 class 0x240420   # the car-audio class again, in case main.conf.d was ignored
echo "--- adapter:"; sudo bluetoothctl show | grep -E 'Name|Class|Powered|Discoverable|Pairable|UUID: (Audio Sink|Handsfree|A/V Remote)' || true
echo "--- sound:"; aplay -l | grep -i '^card' || true; pactl get-default-sink || true
echo "setup done"
