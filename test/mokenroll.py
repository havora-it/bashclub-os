"""MokManager über die serielle Konsole einer Proxmox-VM bedienen.
Aufruf: mokenroll.py <vmid> <passwort> <logdatei>  (vor dem Neustart starten)"""
import socket, sys, time
vmid, password, logfile = sys.argv[1], sys.argv[2], sys.argv[3]
DOWN, ENTER = b"\x1b[B", b"\r"
steps = [  # (erwarteter Text, Tasten)
    (b"Press any key", b" "),
    (b"Enroll MOK", DOWN + ENTER),
    (b"View key 0", DOWN + ENTER),
    (b"Enroll the key", DOWN + ENTER),
    (b"Password", password.encode() + ENTER),
    (b"Reboot", ENTER),
]
s = socket.socket(socket.AF_UNIX); s.connect(f"/var/run/qemu-server/{vmid}.serial0"); s.settimeout(1)
log, buf, deadline = open(logfile, "wb"), b"", time.time() + 180
for expect, keys in steps:
    while expect not in buf:
        if time.time() > deadline:
            print(f"Zeitüberschreitung beim Warten auf {expect!r}"); sys.exit(1)
        try:
            chunk = s.recv(4096)
        except socket.timeout:
            continue
        log.write(chunk); log.flush(); buf += chunk
    time.sleep(0.7)
    print(f"gesehen: {expect.decode()} → Tasten"); s.sendall(keys)
    buf = b""
print("MOK eingeschrieben, Neustart läuft")
