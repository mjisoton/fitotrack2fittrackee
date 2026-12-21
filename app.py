import hmac
import json
import logging
import os
import threading

import requests
from flask import Flask, jsonify, request

logging.basicConfig(level=os.getenv("LOG_LEVEL", "INFO"))
log = logging.getLogger("gpx-forwarder")

FITTRACKEE_URL = os.environ["FITTRACKEE_URL"].rstrip("/")  # e.g. http://fittrackee:5000
FITTRACKEE_EMAIL = os.environ["FITTRACKEE_EMAIL"]
FITTRACKEE_PASSWORD = os.environ["FITTRACKEE_PASSWORD"]
DEFAULT_SPORT_ID = int(os.getenv("DEFAULT_SPORT_ID", "1"))
# Shared secret clients must send (Authorization: Bearer <token> or X-Api-Key).
INCOMING_TOKEN = os.getenv("INCOMING_TOKEN", "")
MAX_BYTES = int(os.getenv("MAX_UPLOAD_MB", "20")) * 1024 * 1024
TIMEOUT = int(os.getenv("REQUEST_TIMEOUT", "60"))

app = Flask(__name__)
app.config["MAX_CONTENT_LENGTH"] = MAX_BYTES

_token = None
_lock = threading.Lock()


def _login():
    global _token
    r = requests.post(
        f"{FITTRACKEE_URL}/api/auth/login",
        json={"email": FITTRACKEE_EMAIL, "password": FITTRACKEE_PASSWORD},
        timeout=TIMEOUT,
    )
    r.raise_for_status()
    _token = r.json()["auth_token"]
    log.info("Logged in to FitTrackee")


def _upload(gpx: bytes, filename: str, data: dict):
    return requests.post(
        f"{FITTRACKEE_URL}/api/workouts",
        headers={"Authorization": f"Bearer {_token}"},
        files={"file": (filename, gpx, "application/gpx+xml")},
        data={"data": json.dumps(data)},
        timeout=TIMEOUT,
    )


def forward(gpx: bytes, filename: str, data: dict):
    with _lock:
        if _token is None:
            _login()
        r = _upload(gpx, filename, data)
        if r.status_code == 401:  # token expired
            _login()
            r = _upload(gpx, filename, data)
        return r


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
    return jsonify(status="ok")


@app.post("/")
@app.post("/upload")
def receive():
    if not _authorized():
        return jsonify(error="unauthorized"), 401

    # Accept a raw body, or a multipart form with a "file" field.
    if request.files:
        f = next(iter(request.files.values()))
        gpx, filename = f.read(), f.filename or "activity.gpx"
    else:
        gpx, filename = request.get_data(), request.args.get("filename", "activity.gpx")

    if not gpx.strip():
        return jsonify(error="empty body"), 400
    if b"<gpx" not in gpx[:4096]:
        return jsonify(error="payload does not look like a GPX file"), 400

    data = {"sport_id": int(request.args.get("sport_id", DEFAULT_SPORT_ID))}
    if request.args.get("notes"):
        data["notes"] = request.args["notes"]
    if request.args.get("title"):
        data["title"] = request.args["title"]

    try:
        r = forward(gpx, filename, data)
    except requests.RequestException as e:
        log.error("FitTrackee unreachable: %s", e)
        return jsonify(error="upstream unavailable"), 502

    log.info("FitTrackee responded %s", r.status_code)
    try:
        body = r.json()
    except ValueError:
        body = {"raw": r.text[:500]}
    return jsonify(body), r.status_code
