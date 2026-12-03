# music-server

Personal music server: paste video/track/playlist URLs, and it downloads the
audio with yt-dlp + ffmpeg, tags it, files it as `Artist/Title.mp3`, records it
in SQLite, and serves a web page and API to browse and download the library.

```
music-server/
  docker-compose.yml        runs the service
  Dockerfile                the image (Python + ffmpeg + Deno)
  requirements.txt          Python dependencies
  .env.example              copy to .env and edit
  app/                      the Python code (layout below)
  data/                     created at runtime; music files land in data/music
```

Not built yet: Cloudflare tunnel, Android sync app, playlist files,
organization actions, cloud backup, streaming.

---

## Quick start (Windows, Docker Desktop)

1. Install **Docker Desktop** (WSL2 backend). Nothing else is needed on the PC:
   Python, ffmpeg, yt-dlp and Deno all live inside the image.
2. In this folder, copy the settings file and set a password:
   ```
   copy .env.example .env
   notepad .env
   ```
   Change `MUSIC_PASSWORD`. Leave the rest as is for local testing.
3. Build and start:
   ```
   docker compose up --build
   ```
4. Open <http://localhost:8000>, log in, paste a video URL, press **Add**.

Downloaded files appear in `data/music/<Artist>/<Title>.mp3` on your PC. The
database lives in a Docker volume (`music-db`), not in `data/`.

Stop with `Ctrl+C`. Run in the background with `docker compose up -d --build`
and watch logs with `docker compose logs -f`.

## What the first pass does

* **Web page** (`/`): add URLs, watch download progress, browse and search the
  library, download one track or everything as a zip, delete a track.
* **Intake pipeline**, one action per URL: yt-dlp downloads the best audio ->
  ffmpeg converts it (MP3 by default) -> title/artist are cleaned -> ID3v2.3 tags
  and cover art are written -> the file is moved to `Artist/Title.mp3` -> one row
  is added to the SQLite `tracks` table.
* **Duplicates** are refused before any audio downloads (same site + same item id).
* **Playlist URLs** download every item (see "Multiple links and playlists").
* **Login**: one password for the browser, plus an optional bearer token for
  programs.

## Settings (`.env`)

| Variable | Default | Meaning |
|---|---|---|
| `MUSIC_PASSWORD` | (required) | Password for the web login. The server will not start without it. |
| `API_TOKEN` | empty | Bearer token for scripts/the future app. Empty disables token access. |
| `SESSION_SECRET` | empty | Cookie signing key. Empty = generated once and stored in the db volume. |
| `COOKIE_SECURE` | `false` | Set `true` once served over HTTPS (for example behind Cloudflare). |
| `AUDIO_FORMAT` | `mp3` | `mp3`, `m4a`, `opus`, `flac`, or `best` (keep the original stream, no re-encode). |
| `MUSIC_PORT` | `8000` | Host port. Change it if 8000 is taken. |

Cover art and the source-URL tag are only written for MP3. Other formats get
title/artist/album tags.

## API

Every endpoint except the pages and `/health` needs the login cookie **or**
`Authorization: Bearer <API_TOKEN>`. There is no `/api` prefix: the service is
the API, and the HTML page at `/` is the only exception.
The interactive docs page at <http://localhost:8000/docs> is public (it only
describes the endpoints; calling them still needs a login or token).

| Method | Path | Purpose |
|---|---|---|
| POST | `/ingest` | `{"urls": ["...", "..."]}` queues one job per URL (HTTP 202); each URL can be a track or a playlist |
| GET | `/jobs`, `/jobs/{id}` | job status: `queued`, `running`, `done`, `failed` |
| GET | `/tracks?q=` | list/search tracks |
| GET | `/tracks/{id}` | one track |
| GET | `/tracks/{id}/download` | the audio file (supports HTTP Range) |
| GET | `/database` | consistent copy of the SQLite database (`library.db`) |
| GET | `/database.csv` | the whole tracks table as CSV (`library.csv`) |
| GET | `/downloads/zip?ids=1,2` | zip of chosen tracks; omit `ids` for everything |
| DELETE | `/tracks/{id}` | delete file and row |
| GET | `/health` | unauthenticated liveness check |

Example with a token (PowerShell: use `curl.exe`):

```
curl -H "Authorization: Bearer YOUR_TOKEN" -H "Content-Type: application/json" ^
     -d "{\"urls\": [\"https://www.youtube.com/watch?v=...\"]}" http://localhost:8000/ingest
```

## Code layout (`app/`)

| File | Role |
|---|---|
| `main.py` | builds the FastAPI app (`create_app` factory), wires everything |
| `config.py` | all settings, read from environment variables |
| `auth.py` | password login, session cookie, bearer token check |
| `db.py` | SQLite connection, schema + migrations, track queries |
| `jobs.py` | in-memory job queue and the single background worker |
| `routes/pages.py` | login, logout, main page, health check |
| `routes/__init__.py` | the central router: assembles every endpoint and applies auth to the API groups in one place |
| `routes/ingest.py` | `POST /ingest`, `GET /jobs`, `GET /jobs/{id}` |
| `routes/tracks.py` | `GET /tracks`, `GET /tracks/{id}`, `DELETE /tracks/{id}` |
| `routes/downloads.py` | `GET /tracks/{id}/download`, `GET /downloads/zip`, `GET /database`, `GET /database.csv` |
| `routes/deps.py` | shared helpers (settings lookup, "track or 404") |
| `services/ytdlp.py` | the only code that talks to yt-dlp |
| `services/tagging.py` | metadata cleanup and tag writing (mutagen) |
| `services/library.py` | safe file names, placement, hashing, safe lookup |
| `services/ingest.py` | the pipeline that ties the above together |
| `services/zipstream.py` | streamed zip downloads |
| `web/` | static HTML, CSS, JavaScript |

Changing the database later: add a SQL step to `MIGRATIONS` in `db.py`; it is
applied automatically on startup, using SQLite's `user_version`.

## Multiple links and playlists

The page takes one URL per line; the API takes a list. Each URL becomes one job.
yt-dlp expands a playlist URL into its items, and each item is tagged, filed and
saved as soon as it finishes. A YouTube link containing `&list=...` is treated as
the whole playlist.

- An item that is already in the library is skipped and listed on the job.
- An item that fails (unavailable video, bad file) is listed on the job and the
  remaining items still download.
- A job is `done` if at least one track was added or nothing went wrong, and
  `failed` if nothing was added and something went wrong.
- Jobs run one at a time, in the order submitted.

## Keeping yt-dlp working

Sites change often and yt-dlp releases fixes often. If downloads start failing,
rebuild with the newest version:

```
docker compose build --no-cache
docker compose up -d
```

YouTube also needs a JavaScript runtime plus the `yt-dlp-ejs` helper. The
Dockerfile installs both (Deno and `yt-dlp[default]`).

## Known limits of the first pass

* **Jobs are in memory.** Restarting the server forgets the job list and any
  queued downloads. Finished tracks are safe (file + database row).
* **One download at a time** (a single worker), by design.
* **Single videos only**, no playlists.
* **Title/artist cleanup is light.** It strips noise like "(Official Video)" and
  splits "Artist - Title". Proper organization/tagging is a later action.
* **Not hardened for the public internet yet.** Before exposing it through
  Cloudflare: set `COOKIE_SECURE=true`, use a strong password, and note that the
  server will fetch whatever URL a logged-in user submits (including addresses
  on your home network). The container also runs as root; a non-root user is a
  later improvement.
* **Windows bind mount:** if file names ever misbehave, the folder is only used
  for audio files; the SQLite database deliberately lives in a Docker volume.
