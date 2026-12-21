# fitotrack2fittrackee

Receives a GPX file via `POST /upload` (or `/`) and forwards it to a
[FitTrackee](https://docs.fittrackee.org/) instance as a new workout. Meant to run in the same
Docker network as FitTrackee, behind a reverse proxy that handles TLS.

## Run

```yaml
services:
  gpx-forwarder:
    image: ghcr.io/mjisoton/fitotrack2fittrackee:latest
    restart: unless-stopped
    environment:
      FITTRACKEE_URL: http://fittrackee:5000
      FITTRACKEE_EMAIL: ${FITTRACKEE_EMAIL}
      FITTRACKEE_PASSWORD: ${FITTRACKEE_PASSWORD}
      INCOMING_TOKEN: ${INCOMING_TOKEN}   # generate with: openssl rand -hex 32
    volumes:
      - gpx-spool:/data/spool
    expose:
      - "8000"

volumes:
  gpx-spool:
```

To publish it on the host instead, map to the container's `PORT`: `ports: ["8430:8000"]`.

The image is private: `docker login ghcr.io` with a GitHub token that has `read:packages`.

Test:

```sh
curl -X POST "https://your-host/upload?token=$INCOMING_TOKEN" --data-binary @track.gpx
```

## Configuration

| Variable | Default | Description |
|---|---|---|
| `FITTRACKEE_URL` | required | Internal URL of FitTrackee |
| `FITTRACKEE_EMAIL` | required | FitTrackee account email |
| `FITTRACKEE_PASSWORD` | required | FitTrackee account password |
| `INCOMING_TOKEN` | | Shared secret callers must send (strongly recommended) |
| `PORT` | `8000` | Port inside the container |
| `DEFAULT_SPORT_ID` | `1` | FitTrackee sport id for new workouts |
| `MAX_UPLOAD_MB` | `20` | Maximum upload size |
| `CONNECT_TIMEOUT` | `5` | Seconds to connect to FitTrackee |
| `REQUEST_TIMEOUT` | `60` | Seconds to wait for FitTrackee's response |
| `SPOOL_DIR` | `/data/spool` | Queue for uploads while FitTrackee is down |
| `RETRY_INTERVAL` | `60` | Seconds between retries of the queue |
| `THREADS` | `4` | Request-handling threads |
| `LOG_LEVEL` | `INFO` | Log level |

Send the token as `?token=<token>`, as the password in HTTP Basic auth, or in an
`Authorization: Bearer` or `X-Api-Key` header. Optional query parameters: `sport_id`, `title`,
`notes`, `filename`.

## When FitTrackee is down

If FitTrackee is unreachable or failing, the upload is saved in `SPOOL_DIR`, the client gets
`202 queued`, and it is retried every `RETRY_INTERVAL` seconds. Uploads FitTrackee rejects
(e.g. invalid GPX) are returned to the client, or moved to `SPOOL_DIR/failed/` if they were
queued. Keep `SPOOL_DIR` on a volume; a bind mount must be writable by UID 10001.

`GET /health` returns the number of queued uploads.

## Logs

`docker logs <container>`: info and access log on stdout, warnings and errors on stderr.
Tokens in query strings are never logged.
