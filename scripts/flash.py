#!/usr/bin/env python3
"""
Flash an OpenWrt .trx to the Zyxel VMG8825-T50(K) via the zloader v1.4.3
serial console + ATUR TFTP server.

Prereqs on the host:
  - a 3.3V USB-TTL adapter wired to the PCB header (RX<->TX crossed, GND<->GND)
  - the 'atenv3_passwd' tool (from pipix92/koenieee repo) to turn the unlock
    seed into a password
  - 'atftp' installed, and the host on the same L2 as the router (it will be
    192.168.1.1 during flashing; give your host e.g. 192.168.1.50/24)

Usage:
  python3 flash.py --dev /dev/ttyACM0 --image openwrt-...-tclinux.trx \
                   --atenv3 /path/to/atenv3_passwd

Then power-cycle the router and hit a key when prompted; the script catches the
ZHAL> prompt, unlocks, and pushes the image. ATUR alternates slots and only the
main slot carries linux,rootfs: if the device boots the slave slot, run again.
"""
import os, sys, time, select, termios, subprocess, re, argparse

ap = argparse.ArgumentParser()
ap.add_argument("--dev", default="/dev/ttyACM0")
ap.add_argument("--image", required=True)
ap.add_argument("--atenv3", required=True, help="path to atenv3_passwd")
ap.add_argument("--model", default="VMG8825-T50K")
ap.add_argument("--router-ip", default="192.168.1.1")
ap.add_argument("--catch", type=int, default=300, help="seconds to wait for ZHAL>")
a = ap.parse_args()
REMOTE = "firmware.trx"

fd = os.open(a.dev, os.O_RDWR | os.O_NOCTTY | os.O_NONBLOCK)
t = termios.tcgetattr(fd); t[0]=t[1]=t[3]=0
t[2] = termios.CS8 | termios.CREAD | termios.CLOCAL
t[4] = t[5] = termios.B115200; t[6][termios.VMIN]=0; t[6][termios.VTIME]=0
termios.tcsetattr(fd, termios.TCSANOW, t); termios.tcflush(fd, termios.TCIOFLUSH)

def send(s):
    for c in s.encode(): os.write(fd, bytes([c])); time.sleep(0.004)
    os.write(fd, b"\r")
def pump(secs, stop=None):
    buf=b""; end=time.time()+secs
    while time.time()<end:
        r,_,_=select.select([fd],[],[],0.1)
        if r:
            try: d=os.read(fd,4096)
            except OSError: d=b""
            if d:
                buf+=d; sys.stdout.write(d.decode(errors="replace")); sys.stdout.flush()
                if stop and stop in buf: break
    return buf
def die(m,rc): print("\n[!] "+m); os.close(fd); sys.exit(rc)

print("### Power-cycle the router now and hit a key to stop autoboot ###")
end=time.time()+a.catch; got=False
while time.time()<end and not got:
    os.write(fd,b"\r")
    r,_,_=select.select([fd],[],[],0.1)
    if r:
        try: d=os.read(fd,4096)
        except OSError: d=b""
        if d:
            sys.stdout.write(d.decode(errors="replace")); sys.stdout.flush()
            if b"ZHAL>" in d or b"ZHAL>" in pump(0): got=True
if not got: die("no ZHAL> prompt seen", 2)

send(""); pump(1)
send("ATSE %s" % a.model); b=pump(3)
m=re.search(rb"([0-9A-Fa-f]{36})", b)
if not m: die("no unlock seed from ATSE", 3)
seed=m.group(1).decode().upper()
pw=subprocess.run([a.atenv3, seed], capture_output=True, text=True).stdout.strip()
print("\n[+] seed=%s -> password=%s" % (seed, pw))
send("ATEN 1,%s" % pw); b=pump(3)
if re.search(rb"incorrect|invalid|wrong|fail", b, re.I): die("unlock rejected", 5)
print("[+] unlocked")

send("ATUR %s" % REMOTE); b=pump(8, stop=b"put your file")
if b"put your file" not in b and b"TFTP server is started" not in b:
    die("ATUR did not start the TFTP server", 6)
subprocess.run(["ping","-c","3","-W","1",a.router_ip], capture_output=True)
ok=False
for i in range(1,13):
    r=subprocess.run(["atftp","--put","--local-file",a.image,"--remote-file",REMOTE,a.router_ip],
                     capture_output=True, text=True, timeout=120)
    print("[push %d] rc=%d" % (i, r.returncode)); pump(0.5)
    if r.returncode==0: ok=True; break
    time.sleep(1.0)
if not ok: die("TFTP push failed", 7)
b=pump(150, stop=b"ZHAL>")
if re.search(rb"image.*(invalid|corrupt|reject)|crc.*fail", b, re.I): die("image rejected", 8)
print("\n[+] slot written; the device auto-reboots. If it boots the slave slot "
      "(rootfs panic), run this script once more to write the other slot.")
os.close(fd)
