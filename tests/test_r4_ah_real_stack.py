"""R1-01A AH-04 (final audit of 883b215), the auditor's p04 on the REAL
requests/urllib3 stack - the one garminconnect 0.3.20 uses for every API
write (`requests.Session().request`).

A loopback TLS server receives the WHOLE scheduling POST (it "files" the
entry) and then answers with a corrupted TLS record. The client raises
`requests.exceptions.SSLError`, which `plan._created_nothing` - unchanged by
directive 11 - still calls "nothing sent" by class name. The app must not
act on that hint for a scheduling: the event stays unknown with
`nothing_sent: False`, the session is unclear (not pending), and a second
apply sends NO second request.

Loopback only (127.0.0.1); a throwaway self-signed certificate is made in
`tmp_path` with the `openssl` command (or the `cryptography` package).
"""
from __future__ import annotations

import os
import shutil
import socket
import ssl
import subprocess
import threading
from datetime import timedelta

import requests
import urllib3

from conftest import owner_apply, seed_current_evidence
from runspector import plan
from test_cancellation_contract import _Cancel, _claims, _events


def _cert(tmp_path):
    cert, key = tmp_path / "cert.pem", tmp_path / "key.pem"
    if shutil.which("openssl"):
        subprocess.run(["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "1",
                        "-subj", "/CN=127.0.0.1", "-keyout", str(key), "-out", str(cert)],
                       check=True, capture_output=True, timeout=60)
        return cert, key
    import datetime

    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import rsa
    from cryptography.x509.oid import NameOID
    k = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "127.0.0.1")])
    now = datetime.datetime.now(datetime.UTC)
    c = (x509.CertificateBuilder().subject_name(name).issuer_name(name).public_key(k.public_key())
         .serial_number(x509.random_serial_number()).not_valid_before(now)
         .not_valid_after(now + datetime.timedelta(days=1)).sign(k, hashes.SHA256()))
    key.write_bytes(k.private_bytes(serialization.Encoding.PEM,
                                    serialization.PrivateFormat.TraditionalOpenSSL,
                                    serialization.NoEncryption()))
    cert.write_bytes(c.public_bytes(serialization.Encoding.PEM))
    return cert, key


def _session():
    """The real client stack, kept off any proxy from the environment: the
    server is on loopback."""
    sess = requests.Session()
    sess.trust_env = False
    return sess


class _FilesThenCorrupts:
    """Accepts TLS connections; for each request reads it whole, records it
    (the server acted on it), then sends a corrupted TLS record instead of a
    response."""

    def __init__(self, cert, key):
        self.ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        self.ctx.load_cert_chain(cert, key)
        self.ls = socket.socket()
        self.ls.bind(("127.0.0.1", 0))
        self.ls.listen(4)
        self.ls.settimeout(20)
        self.port = self.ls.getsockname()[1]
        self.received: list[tuple[bytes, bytes]] = []
        self.t = threading.Thread(target=self._serve, daemon=True)
        self.t.start()

    def _serve(self):
        while True:
            try:
                raw, _ = self.ls.accept()
            except OSError:
                return
            try:
                s = self.ctx.wrap_socket(raw, server_side=True)
                data = b""
                while b"\r\n\r\n" not in data:
                    data += s.recv(4096)
                head, body = data.split(b"\r\n\r\n", 1)
                n = int([x for x in head.split(b"\r\n")
                         if x.lower().startswith(b"content-length")][0].split(b":")[1])
                while len(body) < n:
                    body += s.recv(4096)
                self.received.append((head.split(b"\r\n")[0], body))
                dup = socket.socket(fileno=os.dup(s.fileno()))
                dup.sendall(b"\x17\x03\x03\x00\x20" + b"\x00" * 32)
                dup.close()
                s.close()
            except OSError:
                continue

    def close(self):
        self.ls.close()


class _RealStackCalendar(_Cancel):
    """The double for everything but the scheduling, which goes through the
    real `requests` stack to the loopback server."""

    url = ""

    def schedule_workout(self, workout_id, date_str):
        self._n("schedule")
        _session().request("POST", f"{self.url}/workout-service/schedule/{workout_id}",
                                   json={"date": date_str}, timeout=15, verify=False)
        raise AssertionError("the server never answers with a response")


def test_ah04_p04_a_real_tls_error_after_the_post_was_processed_is_never_sent_again(
        store, today, tmp_path):
    urllib3.disable_warnings()
    cert, key = _cert(tmp_path)
    srv = _FilesThenCorrupts(cert, key)
    try:
        fake = _RealStackCalendar()
        fake.url = f"https://127.0.0.1:{srv.port}"
        seed_current_evidence(store, today)
        day = today + timedelta(days=2)
        p = plan.propose(store, "easy", duration_min=40, day=day, today=today)
        out1 = owner_apply(store, fake, p["id"], today=today)
        wid = out1["items"][0]["workout_id"]
        # The server received and acted on the complete POST.
        assert [(line, body) for line, body in srv.received] == [
            (f"POST /workout-service/schedule/{wid} HTTP/1.1".encode(),
             f'{{"date": "{day.isoformat()}"}}'.encode())], srv.received
        ev = _events(store, p["id"], "schedule")
        assert [e["outcome"] for e in ev] == ["unknown"]
        assert ev[0]["evidence"]["failure"] == {"class": "SSLError", "nothing_sent": False}, ev
        assert _claims(store, p["id"]).get(plan.SCHEDULE_CLAIM_BASE) == "unknown"
        r1 = plan.read(p["id"], store)
        assert r1["items"][0].get("schedule_unknown") is True and plan.pending_of(r1, today) == 0
        summary = plan.describe_result(r1)
        assert "will not be written twice" not in summary and "is unclear" in summary, summary
        owner_apply(store, fake, p["id"], today=today)
        assert len(srv.received) == 1, "a second scheduling request was sent"
        assert [e["outcome"] for e in _events(store, p["id"], "schedule")] == ["unknown"]
    finally:
        srv.close()


def test_ah04_p04_the_real_exception_is_one_the_hint_calls_nothing_sent(tmp_path):
    """The observation behind AH-04, kept as a pin: on the real stack the
    error after a processed POST is `requests.exceptions.SSLError`, and the
    unchanged `_created_nothing` hint calls it "nothing sent" - which is why
    the scheduling path no longer acts on that hint."""
    urllib3.disable_warnings()
    cert, key = _cert(tmp_path)
    srv = _FilesThenCorrupts(cert, key)
    exc = None
    try:
        try:
            _session().request("POST", f"https://127.0.0.1:{srv.port}/workout-service/"
                                       f"schedule/900001", json={"date": "2026-06-12"},
                                       timeout=15, verify=False)
        except Exception as e:  # noqa: BLE001
            exc = e
    finally:
        srv.close()
    assert srv.received and srv.received[0][1] == b'{"date": "2026-06-12"}', srv.received
    assert isinstance(exc, requests.exceptions.SSLError), repr(exc)
    assert plan._created_nothing(exc) is True
