#!/usr/bin/env python3
import json, os, socket, ssl, time
from pathlib import Path

cred = Path(os.environ.get("CREDENTIALS_DIRECTORY", "/etc/vesselstack-gateway"))
try:
    config = json.loads((cred / "config.json").read_text())
    prefix = config["prefix"]
    context = ssl.create_default_context(cafile=str(cred / "ca.crt"))
    last = None
    time.sleep(2)
    for _ in range(8):
        try:
            with socket.create_connection((config["bind"], 9443), timeout=2) as raw:
                with context.wrap_socket(raw, server_hostname=prefix + ".local") as tls:
                    tls.sendall(("GET /favicon.svg HTTP/1.1\r\nHost: %s.local:9443\r\nConnection: close\r\n\r\n" % prefix).encode())
                    status = tls.recv(128).split(None, 2)
                    if len(status) >= 2 and status[1] == b"200": raise SystemExit(0)
                    last = "HTTP status " + (status[1].decode(errors="replace") if len(status) > 1 else "missing")
        except Exception as exc: last = str(exc)
        time.sleep(1)
    raise SystemExit("Secure gateway readiness failed: HTTPS SNI check for /favicon.svg did not return 200; check the certificate, bind address and gateway logs (last error: %s)" % last)
except SystemExit: raise
except Exception as exc: raise SystemExit("Secure gateway readiness failed before probing: %s" % exc)
