# music-server

Personal music server. The library is one folder: the music, sorted into
folders, plus `library.db`, the database that describes every track. The
database is the source of truth: tags and file names are written from it.

The server shows the library on a web page and through an API, downloads new
tracks from URLs into `_INTAKE`, lets you review and edit every track (one
editor for intake and library tracks), keeps the playlists in `_PLAYLISTS`, and
serves files, zips and the database.

```
music.f1forhelp.dev/
  docker-compose.yml        runs the service
  Dockerfile                the image (Python + ffmpeg + Deno)
  requirements.txt          Python dependencies
  .env.example              copy to .env and edit
  app/                      the Python code (layout below)
  data/music/               THE LIBRARY (bind mount, see below)
```

## The library folder

`data/music` (next to the compose file) is mounted into the container at
`/data/music`. It holds:

```
data/music/
  library.db       the database (schema version 2)
  Chinese/ Electronic/ English/ Game/ Japanese/ Uncategorized/
  _INTAKE/         downloaded tracks waiting for review
    .tmp/          scratch space for downloads (cleared at every start)
    .edit/         the editor's work folder (never cleared automatically)
  _ARCHIVE/        kept for history, not synced by default
  _PLAYLISTS/      playlist files, written by the server (see Playlists)
```

The server refuses to start if `library.db` is missing or has a different
schema version, so it never creates an empty library by accident.

Every track has a permanent 4-digit hex song ID and its file is named
`Title [id].ext`. Characters Windows forbids in a title become full-width
look-alikes in the file name.

Edit `library.db` by hand (DB Browser for SQLite) only while the server is
stopped, or close DB Browser after saving: the server waits up to 30 seconds
for a lock and then gives up on that action.

## Quick start

1. Install **Docker Desktop**. Python, ffmpeg, yt-dlp and Deno live inside the
   image.
2. Put the library (library.db and the folders) directly in `data/music`.
3. Copy the settings file and set a password:
   ```
   copy .env.example .env
   notepad .env
   ```
4. `docker compose up --build`
5. Open <http://localhost:8001> and log in.

Background mode: `docker compose up -d --build`, logs: `docker compose logs -f`.

## Settings (`.env`)

| Variable | Default | Meaning |
|---|---|---|
| `MUSIC_PASSWORD` | (required) | Web login password. The server will not start without it. |
| `API_TOKEN` | empty | Bearer token for programs (the Android app, curl). Empty disables token access. |
| `SESSION_SECRET` | empty | Signs the login cookie. Empty = a new random key at every start, so you log in again after a restart. |
| `COOKIE_SECURE` | `false` | Set `true` once served over HTTPS (Cloudflare). |
| `AUDIO_FORMAT` | `mp3` | Format for new downloads: `mp3`, `m4a`, `opus`, `flac`, or `best` (no re-encode). |
| `MUSIC_PORT` | `8001` | Host port. |

## Web page

* **Top bar:** Library and Playlists tabs, **Log** (the activity log: every
  save, move, delete, playlist change, download result and error, newest
  first, kept in this browser, last 300 entries) and ⋮ (API docs, Log out).
* **Add tracks:** paste URLs, one per line. Playlist URLs add every item; a
  video link that also names a playlist (`watch?v=...&list=...`) adds only the
  video. Running and queued downloads show with a Cancel button; finished ones
  fold under "N finished". The Downloads ⋮ has Clear finished, Show/Hide
  finished and Cancel all.
* **Library toolbar** (stays at the top while scrolling): search, **Filters**
  (folder: "All except _ARCHIVE" is the default, then _INTAKE and _ARCHIVE folders, then the library; status; genre; album; sort: folder
  and file name, recently added, recently changed, title, artist, album,
  folder then title, longest first; Reset filters), ⋮ (Download shown as zip,
  Database .db/.csv, Reset filters), the **Intake** button (shows only
  `_INTAKE` tracks, with their count) and **Playlist mode**. Search, filters
  and sort are remembered in this browser.
* **Tracks:** click or tap a row to open the editor. Each row has Play and ⋮
  (Edit, Download, Copy song ID). Rows are drawn 100 at a time ("Show more").
  On a phone-sized screen the table becomes two-line cards. The Columns button
  (table header, desktop) chooses which fields show.
* **Playlist mode:** a banner chooses the playlist; every row gets a + at the
  far left. Tracks already in that playlist show ✓ (pressing it adds the track
  again). "Undo last" removes the most recent addition. Only active tracks can
  be added.
* **Player:** plays through the list it was started from (the library as
  filtered, or a playlist via ▶ Play in the Playlists tab), with ⏮ ⏭.

## Editor

One editor for every track: reviewing a new track in `_INTAKE` and editing a
library track are the same thing. Nothing is saved until Submit. ‹ Previous
and Next › step through the library list as it is shown (unsaved changes are
not saved; the first press warns). On a phone the editor fills the screen.

* **Cover (left):** the current embedded cover. Replace it by uploading an
  image, or by giving an image link or a video link (that video's thumbnail is
  used). Or remove it. A new cover is only a preview until Submit. Every new
  cover is converted to JPEG with ffmpeg.
* **Fields:** title, artist (several as `A/B`), album and genre (lists from the
  albums and genres tables), year, track, disc, comment, source URL, notes.
  New albums, genres and folders are added in DB Browser, not here.
* **Folder:** locked until title, artist and genre are filled in. Choices:
  every library folder, `_INTAKE` (to review again later), `_ARCHIVE/_Misc`
  (the only archive target) and Delete. The status follows the folder:
  `_INTAKE` = intake, `_ARCHIVE/...` = archived, anything else = active. The
  resulting status and path are shown before you submit.
* **Delete:** asks for confirmation, removes the file and keeps the row with
  status `deleted`. Deleted tracks cannot be edited or restored.

Submit is all or nothing. The changed file is prepared as a copy in
`_INTAKE/.edit` (tags and cover written there), swapped into place, and only
then is the database committed; the original file is kept until the commit
has succeeded. If anything fails, the database is rolled back and the original
file stays where it was. The server never overwrites another file. If a crash
ever leaves files in `_INTAKE/.edit`, the server logs them at startup; check
them by hand.

## Playlists

The Playlists tab (top of the page) has two parts.

**Manual playlists** (tables `playlists` and `playlist_tracks`): create, rename,
archive or unarchive, switch sync on or off, reorder (drag a row, or the up and
down buttons) and remove tracks. Every change is saved at once. Playlists are
archived, never deleted. Only active tracks can be added; the same track may
appear more than once. A track that is later archived, deleted or moved back
to `_INTAKE` stays in the playlist (shown greyed) but is left out of the file.

**Folder playlists:** one switch per folder (`folders.playlist`). A folder
playlist holds the folder and its subfolders, active tracks only, and is never
edited by hand.

Files, all UTF-8, one relative path per line, no `#EXTM3U` or `#EXTINF` lines:

```
_PLAYLISTS/Name.m3u8                      manual, active
_PLAYLISTS/_ARCHIVE/Name.m3u8             manual, archived (never synced)
_PLAYLISTS/Folders/Game - Hollow Knight.m3u8   folder playlist ("/" becomes " - ")
```

e.g. `../Electronic/_Misc/Title [05ce].mp3`, so they keep working when the
library folder is copied to another device.

The server owns `_PLAYLISTS/`: at startup and after every edit, delete,
playlist change or folder switch it rewrites the files whose content changed
and removes `.m3u8` files there that no playlist produces any more (renamed,
archived, folder switched off). Other files in it are left alone. Changes made
in DB Browser are picked up at the next start.

## Intake

One job per URL. For each downloaded item:

1. yt-dlp downloads the best audio, ffmpeg converts it (`AUDIO_FORMAT`), and the
   thumbnail is embedded as cover art.
2. The site's metadata is stored as given: the title exactly as the site
   gives it (no cleanup, no "Artist - Title" split), so the file name is built
   from the original title. Artist and year are filled only from the site's own
   artist and release-year fields, never from the channel name; otherwise they
   stay empty. Album and genre stay empty; the site's album text, if any, goes
   into `notes`.
3. In one database transaction: the track takes `meta.next_song_id` (which then
   goes up by one), gets a row with status `intake` and folder `_INTAKE`, a
   `source_ids` row (site + the site's id), its tags are written from the
   database, the file moves to `_INTAKE/Title [id].ext`, and its size and hash
   are stored. If anything fails, all of it is undone and the song ID is not
   used up.

There is no duplicate check: the same URL can be added again. Downloads run
one at a time.

Cancel: a queued job never starts. A running job stops at the next check
(while downloading, and before each item is saved); the item in progress is
discarded (no file, no row, no song ID used) and items saved before stay. The job list lives in memory and is forgotten on restart;
finished tracks are safe.

## Tags written into files

From library.db (`v_tracks`): title, artist, album, album artist (from the
albums table), year, track, disc, genre, and comment (`source_url | comment`).
An empty field removes that tag. Other tags are left alone. Cover art is
embedded at intake and otherwise changed only by the editor.

* MP3 and WAV: ID3v2.3, old ID3v1 removed. Several artists (`A/B` in the
  database) are written the ID3v2.3 way, as one `A/B` value.
* FLAC, Ogg, Opus: Vorbis comments, one ARTIST entry per artist.
* M4A: MP4 atoms.

## Track statuses

| Status | Meaning |
|---|---|
| `intake` | in `_INTAKE`, not yet reviewed |
| `active` | in the library |
| `archived` | in `_ARCHIVE` |
| `deleted` | file removed, row kept as a record |

## API

Every endpoint except the pages, `/health` and `/docs` needs the login cookie
or `Authorization: Bearer <API_TOKEN>`. There is no `/api` prefix. Interactive
docs: <http://localhost:8001/docs>.

| Method | Path | Purpose |
|---|---|---|
| POST | `/ingest` | `{"urls": ["..."]}` queues one job per URL (HTTP 202) |
| GET | `/jobs`, `/jobs/{id}` | job status: `queued`, `running`, `done`, `failed`, `cancelled` |
| POST | `/jobs/{id}/cancel` | cancel a queued or running job |
| GET | `/tracks` | list tracks; filters `q`, `folder` (`(no-archive)` = all but `_ARCHIVE`), `status`, `genre`, `album`; `sort` = path, added, updated, title, artist, album, folder, length |
| GET | `/tracks/{song_id}` | one track |
| POST | `/tracks/{song_id}` | edit (multipart form): fields, `folder`, `cover_action` keep/replace/remove, `cover` file. A field left out is kept; sent empty is cleared |
| DELETE | `/tracks/{song_id}` | delete the file, keep the row as `deleted` |
| GET | `/tracks/{song_id}/cover` | the embedded cover image (404 if none) |
| POST | `/covers/fetch` | `{"url": "..."}` returns a JPEG from an image or video link (editor preview; saves nothing) |
| GET | `/tracks/{song_id}/download` | the audio file (supports HTTP Range) |
| GET | `/folders`, `/genres`, `/albums` | the library's structure, with track counts |
| GET, POST | `/playlists` | list manual playlists; create one `{"name": "..."}` |
| GET, POST | `/playlists/{id}` | one playlist with its tracks; change `name`, `status`, `sync`, `notes` |
| PUT | `/playlists/{id}/tracks` | set the whole order `{"song_ids": [...]}` (reorder, remove) |
| POST | `/playlists/{id}/tracks` | add tracks at the end `{"song_ids": [...]}` |
| GET | `/playlists/{id}/file` | the playlist's .m3u8 |
| GET, POST | `/folder-playlists` | folders with their playlist switch; set one `{"folder": "...", "playlist": true}` |
| GET | `/downloads/zip` | zip of tracks; same filters as `/tracks`, or `ids=0001,05ce` |
| GET | `/database` | consistent copy of library.db |
| GET | `/database.csv` | every track as CSV |
| GET | `/health` | unauthenticated liveness check |

`status` accepts `intake`, `active`, `archived`, `deleted` or `all`; without it,
deleted tracks are left out. `genre=(none)` / `album=(none)` find tracks without one.

## Code layout (`app/`)

| File | Role |
|---|---|
| `main.py` | builds the FastAPI app, checks library.db, starts the download worker |
| `config.py` | all settings, read from environment variables |
| `auth.py` | password login, session cookie, bearer token check |
| `db.py` | SQLite connection, startup check, read queries |
| `jobs.py` | in-memory job queue and the single background worker |
| `routes/__init__.py` | the central router; applies auth to every API group |
| `routes/pages.py` | login, logout, main page, health check |
| `routes/ingest.py` | `/ingest`, `/jobs`, job cancel |
| `routes/tracks.py` | `/tracks`, edit, delete, cover, `/covers/fetch` |
| `routes/library.py` | `/folders`, `/genres`, `/albums` |
| `routes/downloads.py` | file, zip and database downloads |
| `routes/playlists.py` | `/playlists...`, `/folder-playlists` |
| `routes/deps.py` | shared helpers (settings lookup, "track or 404") |
| `services/ytdlp.py` | the only code that talks to yt-dlp |
| `services/tagging.py` | first-pass track info (as the site gives it), thumbnail embedding |
| `services/covers.py` | read, convert (ffmpeg to JPEG), fetch and write cover art |
| `services/editor.py` | one-step edit (fields, folder/status, cover) and delete |
| `services/playlists.py` | playlist changes and the .m3u8 writer |
| `services/tagwriter.py` | makes a file match its database row: tags, move/rename, size + hash |
| `services/intake.py` | the intake pipeline |
| `services/library.py` | safe lookup of files inside the library folder |
| `services/zipstream.py` | streamed zip downloads |
| `web/` | static HTML, CSS, JavaScript |

## Keeping yt-dlp working

If downloads start failing, rebuild with the newest yt-dlp:

```
docker compose build --no-cache
docker compose up -d
```

## Not built yet

Bulk edits, restoring deleted tracks, creating albums/genres/folders from the
page, the updated Android app (sync uses the sync flags stored now), backups.
