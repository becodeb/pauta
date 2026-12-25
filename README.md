# Pauta

Pauta is an open-source web app (MIT) that lets TikTok creators upload, or import by URL, their own videos, review each post in a composer that follows TikTok's [Content Sharing Guidelines](https://developers.tiktok.com/doc/content-sharing-guidelines), and publish it now or at a scheduled time. It signs in with TikTok (Login Kit) and posts through the Content Posting API (Direct Post, `PULL_FROM_URL`).

Pauta is independent of TikTok. Anyone can use it; be/code uses it for its own account like any other user.

> **Legal text:** the Terms of Service and Privacy Policy under `pauta/templates/legal/` are a **draft pending review by the project owner**. Review them (and your own legal obligations) before running a public instance.

## How it works

1. **Sign in with TikTok** (`user.info.basic`, `video.upload`, `video.publish`). No passwords. Tokens stay on the server and are refreshed (with refresh-token rotation) when needed.
2. **Add a video**: upload (mp4, mov, webm; streamed; capped by `MEDIA_MAX_MB`) or import from an `https` URL (size cap, content-type and magic-byte check, SSRF guard that rejects private, loopback and link-local addresses, also after redirects and DNS resolution).
3. **Review and confirm** in the composer, then **Publish now** or **Schedule** (your time zone is converted to UTC).
4. A scheduler thread runs every minute, publishes due posts with exactly the settings the creator confirmed, polls TikTok for the result and retries transient failures with backoff. It never double-posts: a post is claimed with a single conditional update, and an unknown outcome is marked failed instead of being retried.

Media lives in `$DATA_DIR/media/<user>/`. TikTok pulls it from `/m/<id>/<expiry>/<hmac>.mp4`, a signed, short-lived URL. Files are deleted after posting or after `MEDIA_TTL_DAYS` (default 7). That is also the longest you can schedule ahead.

### Drafts and the API

Automation can **prepare** posts but never consent to them. A personal API token creates *drafts*: a video (imported by URL), a prefilled caption, a suggested privacy level (shown as text, never preselected), suggested toggles and a proposed time. Drafts appear under **Pendientes de confirmar / Pending confirmation** (with a count badge on the dashboard), each as a full composer card with its own "Confirm and schedule" button. There is no "confirm all". The scheduler only ever picks up `scheduled` posts, so a draft is never published.

## Self-hosting

Requirements: Python 3.11+ (3.13 in the image), or Docker. One process, one gunicorn worker (the scheduler thread must be unique).

```
docker build -t pauta .
docker run -p 8080:8080 -v pauta-data:/data \
  -e BASE_URL=https://pauta.example.com -e SECRET_KEY=... \
  -e TIKTOK_CLIENT_KEY=... -e TIKTOK_CLIENT_SECRET=... pauta
```

The image honors `PORT` (Coolify injects 80) and runs as uid 10001. If you bind-mount `/data`, make it writable for that user.

| Variable | Default | Meaning |
|---|---|---|
| `TIKTOK_CLIENT_KEY`, `TIKTOK_CLIENT_SECRET` | none | Your TikTok app credentials. Login is disabled until both are set. |
| `BASE_URL` | `http://localhost:$PORT` | Public URL, no trailing slash. Used for the OAuth redirect and the signed media URLs. `https` turns on `Secure` cookies and HSTS. |
| `SECRET_KEY` | generated in `$DATA_DIR/secret_key` | Signs the media URLs. Set it explicitly if you run more than one instance. |
| `DATA_DIR` | `/data` | SQLite database (`pauta.sqlite3`), media and scheduler lock. Mount a persistent volume here. |
| `MEDIA_MAX_MB` | `300` | Maximum size per video. |
| `MEDIA_TTL_DAYS` | `7` | Days a video is kept; also the scheduling horizon. |
| `VIDEO_SOURCE` | `pull_from_url` | `pull_from_url` (TikTok downloads the signed URL; needs the domain or URL prefix verified in your TikTok app) or `file_upload` (Pauta uploads the file in chunks; no verification needed). |
| `TIKTOK_AUDITED` | off | Set to `1` once TikTok approved your Direct Post audit; it removes the "only private posts" notice. |
| `MAX_VIDEOS_PER_USER` | `10` | Stored videos per user (drafts count). |
| `DRAFT_PREFILL_TOGGLES` | off | Pre-check the interaction, AI and commercial boxes from a draft's suggestions. Off by default, see "Limitations". |
| `PAUSED_USERS` | empty | Comma-separated Pauta user ids whose scheduled posts are not sent: they stay scheduled with their consent and settings. Cancel or reschedule overdue ones before removing an id, or they go out on the next tick. |
| `ONE_TAP_USERS` | empty | Comma-separated Pauta user ids whose quick-approval list shows one "Approve + Public" button and pre-checks comments from the draft. Opt-in per account; it departs from TikTok's no-default privacy guideline, so leave it empty on an app under audit. |
| `NO_VIDEO_LIMIT_USERS` | empty | Comma-separated Pauta user ids without the `MAX_VIDEOS_PER_USER` limit. |
| `MIN_FREE_MB` | 2048 | New videos are refused (API: HTTP 507 `disk_low`) when `DATA_DIR` has less free disk than this. |
| `PAUTA_SCHEDULER` | on | `0` disables the scheduler thread (used by tests). |
| `CONTACT_EMAIL` | `becodestudio@gmail.com` | Shown in the legal pages and footer. |

Run locally without Docker:

```
python3 -m venv .venv && .venv/bin/pip install -r requirements.txt
DATA_DIR=./data BASE_URL=http://localhost:8080 .venv/bin/gunicorn -c gunicorn.conf.py wsgi:app
```

`GET /healthz` returns `ok` when the database answers.

### TikTok app setup

1. Create an app in the [TikTok developer portal](https://developers.tiktok.com/) and add the **Login Kit** and **Content Posting API** products (enable *Direct Post*).
2. Scopes: `user.info.basic`, `video.upload`, `video.publish`.
3. Redirect URI: `${BASE_URL}/callback`.
4. Verify your domain (or URL prefix): TikTok gives you a `tiktok<code>.txt` file. Put it in `$DATA_DIR/verify/`; Pauta serves it at `/<name>`. This is required for `PULL_FROM_URL`.
5. Fill in the Terms (`/terms`) and Privacy (`/privacy`) URLs. Until the audit passes, TikTok only allows private (`SELF_ONLY`) posts from unaudited clients, and the account must be private; the composer says so.

## API

Create a token under **Mis datos / My data** (shown once, stored only as a SHA-256 hash). Send it as `Authorization: Bearer pauta_...`. JSON in, JSON out. Browser cookies are never read on `/api/`.

**A token can create drafts, list its owner's drafts and posts, and delete its owner's drafts. It can never confirm, schedule or publish.** This is deliberate: TikTok requires the creator's consent in the posting experience, so that step exists only in the web composer, behind a browser session and a CSRF token. `POST|PUT|PATCH /api/v1/{drafts,posts}/<id>/{confirm,schedule,publish}` answer `403 consent_required`.

| Method and path | What it does |
|---|---|
| `POST /api/v1/drafts` | Import the video and create a draft. Returns `201` with the draft and its `review_url`. |
| `GET /api/v1/drafts` | Your pending drafts. |
| `GET /api/v1/posts?status=&limit=` | Your posts in any state, newest first (`limit` up to 100). |
| `GET /api/v1/posts/<id>` | One post (status, `fail_reason`, `tiktok_status`, ...). |
| `DELETE /api/v1/drafts/<id>` | Delete a draft and its video. Other states return `409 not_a_draft`. |

`POST /api/v1/drafts` body:

```json
{
  "video_url": "https://media.example.com/ep1.mp4",
  "caption": "Episode 1 #pauta",
  "suggested_privacy": "PUBLIC_TO_EVERYONE",
  "allow_comment": true, "allow_duet": false, "allow_stitch": false,
  "commercial": false, "brand_organic": false, "brand_content": false,
  "aigc": true,
  "schedule_at": "2026-12-08T18:30",
  "tz": "America/Argentina/Buenos_Aires"
}
```

Only `video_url` is required. `suggested_privacy` is one of `PUBLIC_TO_EVERYONE`, `MUTUAL_FOLLOW_FRIENDS`, `FOLLOWER_OF_CREATOR`, `SELF_ONLY`; the creator still has to pick one. `schedule_at` is a local time in `tz` (default `UTC`) and must fall within the video's retention window when confirmed. Errors look like `{"error": "invalid_fields", "fields": ["caption_too_long"]}`; import failures are `media_url_private`, `media_url_https`, `media_not_video`, `media_too_large`, and so on. At most 50 open drafts per user.

## Content Sharing Guidelines checklist

| Requirement | Where |
|---|---|
| Show the creator's nickname and avatar from `creator_info` | Composer header (`composer.html`) |
| Handle "cannot post now" (`creator_info` errors, re-login) | Composer and pending page show the reason and no form |
| Check the maximum video duration | `composer.validate` (server) and `composer.js` (preview) |
| Preview of the video | `<video>` in every composer |
| Editable caption, 2200 UTF-16 units | Composer, validated server side |
| Privacy select from `privacy_level_options`, **no default** | `<select>` starts on a disabled placeholder; a draft's suggestion is text only |
| Comment, duet, stitch toggles, unchecked, disabled when the creator disabled them | Composer |
| Commercial content disclosure with *Your brand* and *Branded content*, labels, branded content cannot be private | Composer, JS and server |
| AI-generated content label (`is_aigc`) | Composer |
| Music Usage Confirmation, plus Branded Content Policy when branded | Declaration text with links, switches with the toggle |
| Explicit consent before every post | Required checkbox; consent time and version stored per post |
| Processing notice after posting | Composer text and status page |
| Status polling | `/posts/<id>` and the scheduler |
| Only-private notice before the audit | Banner when options are only `SELF_ONLY` or `TIKTOK_AUDITED` is off |
| No watermark or promotional text added | Pauta sends the video and caption unchanged |

## Tests

```
python3 -m venv .venv && .venv/bin/pip install -r requirements.txt   # once
.venv/bin/python -m unittest discover -s tests
```

TikTok is replaced by a fake HTTP client; no network or credentials are needed.

## Limitations

- A video is kept `MEDIA_TTL_DAYS` days, so posts can be scheduled at most that far ahead. Raise it (and disk space) for longer calendars.
- Direct Post of public videos needs TikTok's audit. Until then everything is private.
- TikTok tokens are stored in SQLite in plain text (file mode 600), like most small self-hosted apps. Protect `DATA_DIR`; full-disk or volume encryption is recommended. Tokens are never logged.
- Draft suggestions for interactions, AI label and commercial disclosure are shown as text and are **not** pre-checked, to keep the composer's defaults compliant. `DRAFT_PREFILL_TOGGLES=1` pre-checks them; check with TikTok's reviewers before enabling it on an audited app.
- Imports run inside the request (up to a few minutes for big files). The API has no rate limiting beyond the open-draft cap; put a reverse proxy in front if you expose it widely.
- Single process by design (SQLite and one scheduler). There is no email or push notification: pending drafts show as a badge on the dashboard and the API returns a `review_url`.

## Contributing and license

See [CONTRIBUTING.md](CONTRIBUTING.md). MIT, see [LICENSE](LICENSE).
