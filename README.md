# fitotrack2fittrackee

Small HTTP service that receives a GPX file via `POST` and forwards it to a
[FitTrackee](https://docs.fittrackee.org/) instance as a new workout. It is meant to run in the
same Docker network as FitTrackee, behind a reverse proxy that handles TLS.

## How it works

1. A client (e.g. FitoTrack) POSTs a GPX file to `/` or `/upload`.
2. The service logs in to FitTrackee (`POST /api/auth/login`) and caches the token.
3. It uploads the file with `POST /api/workouts` and returns FitTrackee's response.

## Configuration

| Variable | Required | Default | Description |
|---|---|---|---|
| `FITTRACKEE_URL` | yes | | Internal URL of FitTrackee, e.g. `http://fittrackee:5000` |
| `FITTRACKEE_EMAIL` | yes | | FitTrackee account email |
| `FITTRACKEE_PASSWORD` | yes | | FitTrackee account password |
| `INCOMING_TOKEN` | no, but strongly recommended | | Shared secret callers must present |
| `DEFAULT_SPORT_ID` | no | `1` | FitTrackee sport id for new workouts |
| `MAX_UPLOAD_MB` | no | `20` | Maximum upload size |
| `REQUEST_TIMEOUT` | no | `60` | Seconds to wait for FitTrackee |
| `LOG_LEVEL` | no | `INFO` | Python log level |

Generate a token with `openssl rand -hex 32`.

## Authentication of incoming requests

If `INCOMING_TOKEN` is set, send it in one of these ways:

- `?token=<token>` query parameter (for clients that cannot set headers)
- HTTP Basic auth with the token as the password: `https://user:<token>@host/upload`
- `Authorization: Bearer <token>` or `X-Api-Key: <token>`

Query strings may appear in reverse-proxy logs.

## Optional query parameters

`sport_id`, `title`, `notes`, `filename`.

## Run

```yaml
services:
  gpx-forwarder:
    image: ghcr.io/mjisoton/fitotrack2fittrackee:latest   # or pin e.g. :1.2.3
    restart: unless-stopped
    environment:
      FITTRACKEE_URL: http://fittrackee:5000
      FITTRACKEE_EMAIL: ${FITTRACKEE_EMAIL}
      FITTRACKEE_PASSWORD: ${FITTRACKEE_PASSWORD}
      INCOMING_TOKEN: ${INCOMING_TOKEN}
    expose:
      - "8000"
```

The image is private. Log in first with `docker login ghcr.io` using a GitHub personal access
token that has `read:packages`.

Test:

```sh
curl -X POST "https://your-host/upload?token=$INCOMING_TOKEN" --data-binary @track.gpx
```

Health check: `GET /health`.

## Versioning and releases

This project uses [Semantic Versioning](https://semver.org/). Every push/merge to `main`
triggers `.github/workflows/release.yml`, which:

1. Computes the next version `X.Y.Z` from [Conventional Commits](https://www.conventionalcommits.org/)
   since the last tag:
   - `fix:` bumps the patch version
   - `feat:` bumps the minor version
   - `feat!:`, `fix!:` or a `BREAKING CHANGE:` footer bumps the major version
   - anything else bumps the patch version
2. Creates the git tag `vX.Y.Z` and a GitHub release.
3. Builds the image and pushes `ghcr.io/mjisoton/fitotrack2fittrackee:X.Y.Z` and `:latest`.

Only full three-number versions are published. There are no `X.Y` or `X` tags.

If you squash-merge, the PR title becomes the commit message, so write it in conventional-commit form.
