import hmac
import json
import logging
import os
import sys
import threading
import time
import uuid
from pathlib import Path

import requests
from flask import Flask, jsonify, request


def _setup_logging() -> logging.Logger:
    """INFO and DEBUG go to stdout, WARNING and above to stderr (both end up in `docker logs`)."""
    fmt = logging.Formatter("%(asctime)s [%(levelname)s] %(name)s: %(message)s")
    out = logging.StreamHandler(sys.stdout)
    out.addFilter(lambda record: record.levelno < logging.WARNING)
    err = logging.StreamHandler(sys.stderr)
    err.setLevel(logging.WARNING)
    root = logging.getLogger()
    root.handlers[:] = []
    for handler in (out, err):
        handler.setFormatter(fmt)
        root.addHandler(handler)
    level = os.getenv("LOG_LEVEL", "INFO").upper()
    try:
        root.setLevel(level)
    except ValueError:
        root.setLevel(logging.INFO)
        root.warning("Invalid LOG_LEVEL %r, using INFO", level)
    return logging.getLogger("gpx-forwarder")


log = _setup_logging()


def _required(name: str) -> str:
    value = os.getenv(name, "").strip()
    if not value:
        log.critical("Missing required environment variable %s", name)
        # An exception (not sys.exit) makes gunicorn stop instead of respawning the worker forever.
        raise RuntimeError(f"missing required environment variable {name}")
    return value


def _int(name: str, default: int) -> int:
    raw = os.getenv(name, str(default))
    try:
        return int(raw)
    except ValueError:
        log.critical("Environment variable %s must be an integer, got %r", name, raw)
        raise RuntimeError(f"invalid {name}") from None


FITTRACKEE_URL = _required("FITTRACKEE_URL").rstrip("/")  # e.g. http://fittrackee:5000
FITTRACKEE_EMAIL = _required("FITTRACKEE_EMAIL")
FITTRACKEE_PASSWORD = _required("FITTRACKEE_PASSWORD")
DEFAULT_SPORT_ID = _int("DEFAULT_SPORT_ID", 1)
# Shared secret clients must send (see _authorized).
INCOMING_TOKEN = os.getenv("INCOMING_TOKEN", "")
MAX_BYTES = _int("MAX_UPLOAD_MB", 20) * 1024 * 1024
CONNECT_TIMEOUT = _int("CONNECT_TIMEOUT", 5)  # short, so a down FitTrackee fails fast
TIMEOUT = _int("REQUEST_TIMEOUT", 60)
SPOOL_DIR = Path(os.getenv("SPOOL_DIR", "/data/spool"))
FAILED_DIR = SPOOL_DIR / "failed"
RETRY_INTERVAL = _int("RETRY_INTERVAL", 60)

app = Flask(__name__)
app.config["MAX_CONTENT_LENGTH"] = MAX_BYTES


# --- FitTrackee client -------------------------------------------------------------------------

class FitTrackeeUnavailable(Exception):
    """FitTrackee could not be reached or failed in a way that is worth retrying later."""


_token = None
_token_lock = threading.Lock()


def _get_token(stale: str | None = None) -> str:
    """Return a cached auth token, logging in when there is none or when `stale` is the current one."""
    global _token
    with _token_lock:
        if _token is not None and _token != stale:
            return _token
        try:
            r = requests.post(
                f"{FITTRACKEE_URL}/api/auth/login",
                json={"email": FITTRACKEE_EMAIL, "password": FITTRACKEE_PASSWORD},
                timeout=(CONNECT_TIMEOUT, TIMEOUT),
            )
        except requests.RequestException as e:
            raise FitTrackeeUnavailable(f"login request failed: {e}") from e
        if r.status_code != 200:
            raise FitTrackeeUnavailable(f"login failed: HTTP {r.status_code} {r.text[:200]!r}")
        try:
            _token = r.json()["auth_token"]
        except (ValueError, KeyError) as e:
            raise FitTrackeeUnavailable(f"unexpected login response: {r.text[:200]!r}") from e
        log.info("Logged in to FitTrackee")
        return _token


def _upload(token: str, gpx: bytes, filename: str, data: dict) -> requests.Response:
    try:
        return requests.post(
            f"{FITTRACKEE_URL}/api/workouts",
            headers={"Authorization": f"Bearer {token}"},
            files={"file": (filename, gpx, "application/gpx+xml")},
            data={"data": json.dumps(data)},
            timeout=(CONNECT_TIMEOUT, TIMEOUT),
        )
    except requests.RequestException as e:
        raise FitTrackeeUnavailable(f"upload request failed: {e}") from e


def deliver(gpx: bytes, filename: str, data: dict) -> requests.Response:
    """Upload to FitTrackee.

    Returns the response when FitTrackee gave a final answer (2xx, or a 4xx rejecting the
    workout). Raises FitTrackeeUnavailable when the upload should be retried later.
    """
    token = _get_token()
    r = _upload(token, gpx, filename, data)
    if r.status_code == 401:  # token expired
        r = _upload(_get_token(stale=token), gpx, filename, data)
    if r.status_code == 401 or r.status_code >= 500 or r.status_code in (408, 429):
        raise FitTrackeeUnavailable(f"upload failed: HTTP {r.status_code} {r.text[:200]!r}")
    return r


# --- Retry queue -------------------------------------------------------------------------------
# Each queued upload is <id>.gpx plus <id>.json (metadata). The .json is written last, so the
# retry loop only sees complete entries.

_wake_retrier = threading.Event()


def _write_atomic(path: Path, content: bytes) -> None:
    tmp = path.with_name(f".{path.name}.tmp")
    tmp.write_bytes(content)
    os.replace(tmp, path)


def _queued() -> list[Path]:
    try:
        return sorted(SPOOL_DIR.glob("*.json"))
    except OSError:
        return []


def enqueue(gpx: bytes, filename: str, data: dict, reason: str) -> str:
    qid = f"{time.strftime('%Y%m%dT%H%M%S')}-{uuid.uuid4().hex[:8]}"
    meta = {
        "filename": filename,
        "data": data,
        "received_at": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
        "attempts": 1,
        "last_error": reason,
    }
    _write_atomic(SPOOL_DIR / f"{qid}.gpx", gpx)
    _write_atomic(SPOOL_DIR / f"{qid}.json", json.dumps(meta).encode())
    return qid


def _move_to_failed(qid: str) -> None:
    FAILED_DIR.mkdir(parents=True, exist_ok=True)
    for suffix in (".gpx", ".json"):
        src = SPOOL_DIR / f"{qid}{suffix}"
        if src.exists():
            os.replace(src, FAILED_DIR / src.name)


def drain_queue() -> None:
    entries = _queued()
    if not entries:
        return
    log.info("Retrying %d queued upload(s)", len(entries))
    for i, meta_path in enumerate(entries):
        qid = meta_path.stem
        try:
            meta = json.loads(meta_path.read_text())
            gpx = meta_path.with_suffix(".gpx").read_bytes()
        except (OSError, ValueError) as e:
            log.error("Queued upload %s is unreadable (%s); moved to %s", qid, e, FAILED_DIR)
            _move_to_failed(qid)
            continue

        try:
            r = deliver(gpx, meta["filename"], meta["data"])
        except FitTrackeeUnavailable as e:
            meta["attempts"] = meta.get("attempts", 0) + 1
            meta["last_error"] = str(e)
            _write_atomic(meta_path, json.dumps(meta).encode())
            log.warning(
                "FitTrackee still unavailable (%s); %d upload(s) remain queued, next try in %ss",
                e, len(entries) - i, RETRY_INTERVAL,
            )
            return  # no point trying the others now

        if r.ok:
            meta_path.unlink(missing_ok=True)
            meta_path.with_suffix(".gpx").unlink(missing_ok=True)
            log.info("Queued upload %s delivered (HTTP %s, %d attempt(s))",
                     qid, r.status_code, meta.get("attempts", 0) + 1)
        else:
            meta["last_error"] = f"HTTP {r.status_code} {r.text[:500]!r}"
            _write_atomic(meta_path, json.dumps(meta).encode())
            _move_to_failed(qid)
            log.error("FitTrackee rejected queued upload %s: HTTP %s %s; moved to %s",
                      qid, r.status_code, r.text[:500], FAILED_DIR)


def _retry_loop() -> None:
    while True:
        _wake_retrier.wait(RETRY_INTERVAL)
        _wake_retrier.clear()
        try:
            drain_queue()
        except Exception:
            log.exception("Unexpected error while retrying queued uploads")


def _startup() -> None:
    log.info("FitTrackee URL: %s", FITTRACKEE_URL)
    if not INCOMING_TOKEN:
        log.warning("INCOMING_TOKEN is not set: anyone who can reach this service can upload")
    try:
        SPOOL_DIR.mkdir(parents=True, exist_ok=True)
        probe = SPOOL_DIR / ".write-test"
        probe.write_bytes(b"")
        probe.unlink()
    except OSError as e:
        log.error("Queue directory %s is not writable (%s): uploads cannot be queued while "
                  "FitTrackee is down", SPOOL_DIR, e)
    pending = len(_queued())
    log.info("Queue directory: %s (%d upload(s) waiting), retry every %ss",
             SPOOL_DIR, pending, RETRY_INTERVAL)
    threading.Thread(target=_retry_loop, name="retry-queue", daemon=True).start()
    if pending:
        _wake_retrier.set()


# --- HTTP endpoints ----------------------------------------------------------------------------

def _authorized() -> bool:
    if not INCOMING_TOKEN:
        return True
    supplied = request.headers.get("X-Api-Key") or request.args.get("token", "")
    auth = request.headers.get("Authorization", "")
    if auth.lower().startswith("bearer "):
        supplied = auth[7:]
    elif request.authorization and request.authorization.password:
        supplied = request.authorization.password  # HTTP Basic: any user, token as password
    return hmac.compare_digest(supplied.encode(), INCOMING_TOKEN.encode())


@app.get("/health")
def health():
    return jsonify(status="ok", queued=len(_queued()))


@app.post("/")
@app.post("/upload")
def receive():
    if not _authorized():
        log.warning("Rejected unauthorized request from %s", request.remote_addr)
        return jsonify(error="unauthorized"), 401

    # Accept a multipart form with a file field, or a raw body. Only touch request.files for
    # multipart: for any other content type (curl --data-binary sends form-urlencoded) Flask
    # would parse the body as a form and get_data() would then return nothing.
    if request.mimetype == "multipart/form-data":
        if not request.files:
            return jsonify(error="multipart request without a file field"), 400
        f = next(iter(request.files.values()))
        gpx, filename = f.read(), f.filename or "activity.gpx"
    else:
        gpx, filename = request.get_data(), request.args.get("filename", "activity.gpx")

    log.info("Received %s (%d bytes) from %s", filename, len(gpx), request.remote_addr)
    if not gpx.strip():
        log.warning("Rejected %s: empty body", filename)
        return jsonify(error="empty body"), 400
    if b"<gpx" not in gpx[:4096]:
        log.warning("Rejected %s: payload does not look like a GPX file", filename)
        return jsonify(error="payload does not look like a GPX file"), 400

    try:
        sport_id = int(request.args.get("sport_id", DEFAULT_SPORT_ID))
    except ValueError:
        return jsonify(error="sport_id must be an integer"), 400
    data = {"sport_id": sport_id}
    if request.args.get("notes"):
        data["notes"] = request.args["notes"]
    if request.args.get("title"):
        data["title"] = request.args["title"]

    try:
        r = deliver(gpx, filename, data)
    except FitTrackeeUnavailable as e:
        log.warning("FitTrackee unavailable (%s); queueing %s", e, filename)
        try:
            qid = enqueue(gpx, filename, data, str(e))
        except OSError as oe:
            log.error("Could not queue %s: %s", filename, oe)
            return jsonify(error="FitTrackee is unavailable and the upload could not be queued"), 503
        log.info("Queued %s as %s", filename, qid)
        return jsonify(
            status="queued",
            id=qid,
            detail="FitTrackee is unavailable; the workout will be uploaded when it is back",
        ), 202

    if r.ok:
        log.info("FitTrackee accepted %s (HTTP %s)", filename, r.status_code)
        _wake_retrier.set()  # FitTrackee is up: flush anything still queued
    else:
        log.warning("FitTrackee rejected %s: HTTP %s %s", filename, r.status_code, r.text[:500].strip())
    try:
        body = r.json()
    except ValueError:
        body = {"raw": r.text[:500]}
    return jsonify(body), r.status_code


_startup()
