#!/usr/bin/env bash
# The VM: an Ubuntu Server box that owns the PC's USB Bluetooth adapter and plays the car stereo for the iPhone
# (music link + hands-free phone-call link). Runs in Git Bash on Windows with VirtualBox 7.
#   bash vm.sh create     make the VM (hardware only; safe to run again)
#   bash vm.sh install    start the unattended Ubuntu install (ISO in $CARSIM_DIR/iso), ~15 min
#   bash vm.sh start      boot it headless (the Bluetooth adapter moves from Windows to the VM)
#   bash vm.sh stop       power it off (Windows gets its Bluetooth back)
#   bash vm.sh push       copy the car stereo into the VM and (re)start it
#   bash vm.sh speakers   play what the car plays on the PC speakers
#   bash vm.sh status | shot | usb | ssh [command]
# Settings (environment variables):
#   CARSIM_DIR            where the VM's files live (default: ~/carsim-vm)
#   BT_VENDOR BT_PRODUCT  USB ids of the Bluetooth adapter to hand to the VM (see: bash vm.sh usb)
set -u
VBM="/c/Program Files/Oracle/VirtualBox/VBoxManage.exe"
VM=carsim
D="${CARSIM_DIR:-$HOME/carsim-vm}"; mkdir -p "$D"; WIN_D="$(cygpath -w "$D")"
BT_VENDOR="${BT_VENDOR:-0bda}"; BT_PRODUCT="${BT_PRODUCT:-0852}"
ISO="$D/iso/ubuntu-24.04.5-live-server-amd64.iso"
KEY="$D/id_carsim"
case "${1:-status}" in
create)
  "$VBM" showvminfo $VM >/dev/null 2>&1 && { echo "$VM exists"; exit 0; }
  "$VBM" createvm --name $VM --ostype Ubuntu_64 --register --basefolder "$WIN_D" >/dev/null || exit 1
  "$VBM" modifyvm $VM --memory 4096 --cpus 4 --vram 16 --graphicscontroller vmsvga \
     --nic1 nat --natpf1 "ssh,tcp,127.0.0.1,2222,,22" --natpf1 "fakecar,tcp,127.0.0.1,8088,,8088" --natpf1 "speakers,tcp,127.0.0.1,4720,,4720" \
     --audio-driver was --audio-enabled on --audio-controller hda --audio-out on --audio-in on \
     --usb-ohci on --boot1 dvd --boot2 disk --rtc-use-utc on || exit 1
  "$VBM" createmedium disk --filename "$WIN_D\\$VM\\$VM.vdi" --size 40000 --format VDI >/dev/null || exit 1
  "$VBM" storagectl $VM --name SATA --add sata --controller IntelAhci --portcount 2
  "$VBM" storageattach $VM --storagectl SATA --port 0 --device 0 --type hdd --medium "$WIN_D\\$VM\\$VM.vdi"
  "$VBM" storageattach $VM --storagectl SATA --port 1 --device 0 --type dvddrive --medium emptydrive
  # The Bluetooth adapter (the fake car's radio) is captured whenever the VM runs.
  "$VBM" usbfilter add 0 --target $VM --name car-radio --vendorid "$BT_VENDOR" --productid "$BT_PRODUCT"
  echo "$VM created"
  ;;
install)
  [ -f "$ISO" ] || { echo "ISO missing: $ISO"; exit 1; }
  [ -f "$KEY" ] || ssh-keygen -q -t ed25519 -N "" -f "$KEY" -C carsim
  # The VM user's password: made here, kept only in $CARSIM_DIR/vm.env (SSH uses the key).
  PW=$(head -c 24 /dev/urandom | base64 | tr -dc 'A-Za-z0-9' | head -c 16)
  echo "CARSIM_PASSWORD=$PW" > "$D/vm.env"; chmod 600 "$D/vm.env"
  PUB=$(cat "$KEY.pub")
  "$VBM" unattended install $VM --iso="$(cygpath -w "$ISO")" --user=car --password="$PW" --full-user-name="Car Sim" \
     --hostname=carsim.local --time-zone=UTC --country=US --locale=en_US \
     --package-selection-adjustment=minimal \
     --post-install-command="mkdir -p /home/car/.ssh && echo '$PUB' > /home/car/.ssh/authorized_keys && chown -R car:car /home/car/.ssh && chmod 700 /home/car/.ssh && chmod 600 /home/car/.ssh/authorized_keys && apt-get install -y openssh-server && echo 'car ALL=(ALL) NOPASSWD:ALL' > /etc/sudoers.d/car" || exit 1
  "$VBM" startvm $VM --type headless
  ;;
start)  "$VBM" startvm $VM --type headless ;;
stop)   "$VBM" controlvm $VM acpipowerbutton ;;
kill)   "$VBM" controlvm $VM poweroff ;;
status) "$VBM" showvminfo $VM --machinereadable 2>/dev/null | grep -E '^VMState=|^VMStateChangeTime=' ;;
shot)   "$VBM" controlvm $VM screenshotpng "$WIN_D\\shot.png" && echo "$D/shot.png" ;;
usb)    "$VBM" list usbhost | grep -B2 -A10 -i "VendorId:.*$BT_VENDOR" ;;
ssh)    shift; ssh -i "$KEY" -p 2222 -o UserKnownHostsFile="$D/known_hosts" -o StrictHostKeyChecking=accept-new -o ConnectTimeout=10 car@127.0.0.1 "$@" ;;
push)   # copy the car stereo into the VM and (re)start it
  HERE="$(cd "$(dirname "$0")/../vm" && pwd)"
  scp -q -i "$KEY" -P 2222 -o UserKnownHostsFile="$D/known_hosts" -o StrictHostKeyChecking=accept-new "$HERE/setup.sh" "$HERE/fakecar.py" "$HERE/fakecar.service" "$HERE/carspeakers.py" "$HERE/carspeakers.service" car@127.0.0.1: || exit 1
  bash "$0" ssh 'mkdir -p ~/.config/systemd/user && mv ~/fakecar.service ~/carspeakers.service ~/.config/systemd/user/ && systemctl --user daemon-reload && systemctl --user enable --now fakecar carspeakers && systemctl --user restart fakecar carspeakers && sleep 1 && systemctl --user is-active fakecar carspeakers | tr "\n" " "; echo'
  ;;
speakers)  # PC side of the car speakers: plays what the car plays (keeps running; Ctrl-C stops)
  python "$(cd "$(dirname "$0")" && pwd)/carspeaker.py" "${2:-}" ;;
*) echo "usage: vm.sh create|install|start|stop|kill|status|shot|usb|ssh|push|speakers"; exit 2 ;;
esac
