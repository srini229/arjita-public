#!/usr/bin/env python3
"""novnc_check.py [host [port]]   (localhost 6080): is the image's noVNC there?

The desktop is also served to a browser: the entrypoint runs websockify on port
6080 (unless VIEW_MODE=vnc), which serves the noVNC page and relays its
WebSocket to the VNC server on 5901. Checked here, from inside the container:
the page (vnc.html) is served, and a WebSocket to /websockify brings back the
VNC server's greeting ("RFB 003.008"). One line; exit 0 only if both hold."""
import base64
import os
import socket
import sys
import time
import urllib.request


def probe(host, port):
    page = urllib.request.urlopen(f"http://{host}:{port}/vnc.html", timeout=10)
    if page.status != 200 or "noVNC" not in page.read(4000).decode(errors="replace"):
        return f"port {port} does not serve the noVNC page (HTTP {page.status})"
    s = socket.create_connection((host, port), timeout=10)
    key = base64.b64encode(os.urandom(16)).decode()
    s.sendall((f"GET /websockify HTTP/1.1\r\nHost: {host}:{port}\r\nUpgrade: websocket\r\nConnection: Upgrade\r\n"
               f"Sec-WebSocket-Key: {key}\r\nSec-WebSocket-Version: 13\r\nSec-WebSocket-Protocol: binary\r\n\r\n")
              .encode())
    data = b""
    while b"\r\n\r\n" not in data:
        chunk = s.recv(4096)
        if not chunk:
            break
        data += chunk
    head, _, rest = data.partition(b"\r\n\r\n")
    status = head.split(b"\r\n")[0].decode(errors="replace")
    if " 101 " not in status:
        return f"no WebSocket at /websockify ({status or 'no answer'})"
    while len(rest) < 14:                       # a 2-byte frame header, then the 12-byte greeting
        chunk = s.recv(4096)
        if not chunk:
            break
        rest += chunk
    greeting = rest[2:2 + (rest[1] & 0x7F)] if len(rest) >= 2 else b""
    if not greeting.startswith(b"RFB "):
        return f"the WebSocket does not reach the VNC server (got {greeting[:12]!r})"
    return None


def main():
    host = sys.argv[1] if len(sys.argv) > 1 else "localhost"
    port = int(sys.argv[2]) if len(sys.argv) > 2 else 6080
    problem = "not tried"
    for _ in range(40):                         # websockify starts a moment after the X server
        try:
            problem = probe(host, port)
        except OSError as exc:
            problem = f"nothing answers on port {port} ({exc})"
        if problem is None:
            break
        time.sleep(0.5)
    print(f"noVNC: the page on port {port}, and its WebSocket reaches the VNC server" if problem is None
          else f"noVNC: FAILED: {problem}")
    return 0 if problem is None else 1


if __name__ == "__main__":
    sys.exit(main())
