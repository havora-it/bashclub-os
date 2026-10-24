"""Befehl über die serielle Konsole einer Proxmox-VM ausführen (Live-System:
Anmeldung als user/live). Gibt die Ausgabe bis zur Endmarke aus.
Aufruf: serial-run.py <vmid> <befehl> [wartezeit-s]"""
import socket
import sys
import time

vmid, command = sys.argv[1], sys.argv[2]
deadline = time.time() + int(sys.argv[3] if len(sys.argv) > 3 else 300)
s = socket.socket(socket.AF_UNIX)
s.connect(f"/var/run/qemu-server/{vmid}.serial0")
s.settimeout(1)
buf = b""


def wait_for(*needles, nudge=False):
    """nudge: bei Stille Enter senden (nur für die erste Eingabeaufforderung,
    sonst ginge das Enter als Passwort durch)"""
    global buf
    while time.time() < deadline:
        for needle in needles:
            if needle in buf:
                rest = buf[buf.index(needle) + len(needle):]
                buf = rest
                return needle
        try:
            buf += s.recv(4096)
        except socket.timeout:
            if nudge:
                s.sendall(b"\r")
    sys.exit(f"Zeitüberschreitung, zuletzt: {buf[-300:]!r}")


if wait_for(b"login: ", b"$ ", nudge=True) == b"login: ":
    s.sendall(b"user\r")
    wait_for(b"Password: ", b"Passwort: ")
    s.sendall(b"live\r")
    wait_for(b"$ ")
# Endmarke berechnet, damit das Echo der Eingabe (ENDE-$((6*7))) nicht passt
s.sendall(f"{command}; echo ENDE-$((6*7))\r".encode())
start = len(buf)
while b"ENDE-42" not in buf[start:]:
    if time.time() > deadline:
        sys.exit(f"Zeitüberschreitung, zuletzt: {buf[-300:]!r}")
    try:
        buf += s.recv(4096)
    except socket.timeout:
        pass
output = buf[start:buf.index(b"ENDE-42", start)].decode(errors="replace").replace("\r", "")
print(output.split("\n", 1)[1] if "\n" in output else output)    # ohne Echo der Eingabe
