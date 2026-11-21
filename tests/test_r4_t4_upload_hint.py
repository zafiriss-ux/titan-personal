"""R1-01A R4-T4 (Codex T4; Owner decision 2026-11-21, Option A): a failed
UPLOAD releases its claim - and becomes retryable - only on a `Denied`
(raised by the write guard before any request). Any other failure (a
timeout, an `SSLError` after Garmin created the workout, a lost
acknowledgement) stays unknown: the claim is kept `unknown`, the ledger's
`upload` event stays `unknown`, the item is `upload_unknown` (the shared
classification's "unknown remote outcome"), it is never uploaded again in
the app, and no text says "apply again" or "NOT uploaded".
`plan._created_nothing` is unchanged.

Codex's scenario on the double, the same scenario on the real
requests/urllib3 loopback TLS stack (as `test_r4_ah_real_stack`), and the
`Denied` control.
"""
from __future__ import annotations

import contextlib
from datetime import timedelta

import urllib3

from conftest import init_writer, owner_apply, owner_click, seed_current_evidence
from runspector import cli, garmin, plan, write_guard
from runspector.store import Store
from runspector.web import server
from test_cancellation_contract import _calls, _Cancel, _claims, _events, _on_day
from test_r4_ah_real_stack import _cert, _FilesThenCorrupts, _session
from test_week_changes import _app


class SSLError(Exception):
    """Named like requests'/urllib3's: `_created_nothing` calls it nothing sent."""


class _CreatesThenSSL(_Cancel):
    def upload_workout(self, workout_json):
        out = super().upload_workout(workout_json)
        if self.data.pop("ssl_after_create", False):
            raise SSLError("decryption failed or bad record mac")
        return out


def _doctor(capsys):
    capsys.readouterr()
    with contextlib.suppress(SystemExit):
        cli.main(["doctor", "--offline"])
    return capsys.readouterr().out


def _texts(out):
    return " ".join(out.get("warnings") or []) + " " + (out.get("error") or "")


def test_t4_codex_created_then_ssl_error_stays_unknown_everywhere(today, capsys, monkeypatch):
    store = Store()                      # the app's database: `doctor` reads it
    init_writer(store)
    seed_current_evidence(store, today)
    fake = _CreatesThenSSL()
    day = today + timedelta(days=2)
    p = plan.propose(store, "easy", duration_min=30, day=day, today=today)
    fake.data["ssl_after_create"] = True
    a1 = owner_apply(store, fake, p["id"], today=today)
    assert len(fake.data.get("library", {})) == 1                 # Garmin created it
    ev = _events(store, p["id"], "upload")
    assert [e["outcome"] for e in ev] == ["unknown"], ev
    assert _claims(store, p["id"]).get(0) == "unknown"
    t1 = _texts(a1)
    assert "apply the proposal again" not in t1 and "NOT uploaded" not in t1, t1
    assert "unclear whether Garmin created it" in t1, t1
    r = plan.read(p["id"], store)
    assert r["items"][0].get("upload_unknown") is True
    assert plan.item_states(r) == [plan.ITEM_UNKNOWN] and plan.pending_of(r) == 0
    desc = plan.describe_result(r)
    assert "Unclear on Garmin" in desc and "Still NOT on Garmin" not in desc, desc
    view = server._proposal_view(r)
    assert (view["pending"], view["unknown"], view["placed"]) == (0, 1, 0), view
    # A later approved apply - through the API, as the card's button - does
    # not upload a second workout, and does not answer ok.
    monkeypatch.setattr(garmin, "login", lambda tokenstore=None: fake)
    fake.data["calls"] = {}
    out, code = owner_click(_app(store), "apply", {"proposal_id": p["id"]})
    assert _calls(fake, "upload") == 0 and len(fake.data.get("library", {})) == 1, out
    assert out.get("ok") is not True, out
    assert "apply the proposal again" not in str(out) and "NOT uploaded" not in str(out), out
    doc = _doctor(capsys)
    assert "1 upload(s) never gave an answer" in doc and "look in your Garmin library" in doc, doc
    assert "schedule them in Garmin Connect" not in doc, doc
    assert _on_day(fake, day) == []


def test_t4_control_a_denied_upload_releases_and_a_retry_uploads_once(store, today,
                                                                      monkeypatch):
    """Control: a `Denied` (raised before any request) PROVES nothing was
    uploaded - the claim goes back, the text says apply again, and the
    retry uploads exactly once."""
    seed_current_evidence(store, today)
    fake = _Cancel()
    day = today + timedelta(days=2)
    p = plan.propose(store, "easy", duration_min=30, day=day, today=today)
    real = garmin.upload_workout

    def denied(client, spec):
        raise write_guard.Denied("refused before the request")
    with monkeypatch.context() as m:
        m.setattr(garmin, "upload_workout", denied)
        a1 = owner_apply(store, fake, p["id"], today=today)
    assert 0 not in _claims(store, p["id"]) and _calls(fake, "upload") == 0
    assert "apply the proposal again to retry" in _texts(a1), a1
    r = plan.read(p["id"], store)
    assert plan.item_states(r) == [plan.ITEM_CONTINUE] and plan.pending_of(r) == 1
    assert garmin.upload_workout is real
    a2 = owner_apply(store, fake, p["id"], today=today)
    assert _calls(fake, "upload") == 1 and len(fake.data.get("library", {})) == 1, a2
    assert len(_on_day(fake, day)) == 1


class _RealStackUpload(_Cancel):
    """The double for everything but the upload, which goes through the
    real `requests` stack to the loopback server (it reads the whole POST,
    acts on it, then corrupts the TLS record)."""

    url = ""

    def upload_workout(self, workout_json):
        self._n("upload")
        _session().request("POST", f"{self.url}/workout-service/workout", json=workout_json,
                           timeout=15, verify=False)
        raise AssertionError("the server never answers with a response")


def test_t4_real_tls_error_after_the_upload_post_is_never_uploaded_again(store, today,
                                                                          tmp_path):
    urllib3.disable_warnings()
    cert, key = _cert(tmp_path)
    srv = _FilesThenCorrupts(cert, key)
    try:
        fake = _RealStackUpload()
        fake.url = f"https://127.0.0.1:{srv.port}"
        seed_current_evidence(store, today)
        day = today + timedelta(days=2)
        p = plan.propose(store, "easy", duration_min=40, day=day, today=today)
        a1 = owner_apply(store, fake, p["id"], today=today)
        assert len(srv.received) == 1 and srv.received[0][0].startswith(b"POST /workout-service/workout")
        assert plan._created_nothing.__name__ == "_created_nothing"
        ev = _events(store, p["id"], "upload")
        assert [e["outcome"] for e in ev] == ["unknown"], ev
        assert _claims(store, p["id"]).get(0) == "unknown"
        assert "NOT uploaded" not in _texts(a1) and "apply the proposal again" not in _texts(a1)
        r = plan.read(p["id"], store)
        assert plan.item_states(r) == [plan.ITEM_UNKNOWN] and plan.pending_of(r) == 0
        owner_apply(store, fake, p["id"], today=today)
        assert len(srv.received) == 1, "a second upload request was sent"
        assert _calls(fake, "upload") == 1
    finally:
        srv.close()
