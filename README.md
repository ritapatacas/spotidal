# Spotidal

Transfers your Spotify playlists to TIDAL.
Bridging the gap in the music streaming wars, one playlist at a time.

## TL;DR

```bash
pip install poetry
poetry install
poetry run spotidal
```

First run will ask for your Spotify credentials — see [Credentials](#credentials).
Also read [Requirements](#requirements): downloads need external tools that Poetry does not install.

## What it does

A local, single-user, interactive terminal app (Python 3.11+).

- **Search**, **select** and save Spotify playlists
- **Sync** them to TIDAL, with a log of tracks that were not found (`not_found.yml`)
- **Download** tracks from TIDAL (by id, URL or playlist) through an external downloader
- **Index** the downloaded files in a SQLite music library; a file watcher keeps it in step with the disk
- **Doctors**: diagnostics for missing tracks, MP3 quality, playlist consistency and tmp cleanup
- **Genre enrichment** from Discogs (unattended) and Rate Your Music (semi-assisted, in a visible Chrome window)
- **Rekordbox**: export (XML + m3u8, per playlist selection, with automatic backup) and BPM/key import — see [docs/rekordbox-import.md](docs/rekordbox-import.md)
- **Traktor** `.nml` export
- **FLAC → MP3** conversion and audio normalization (ffmpeg)
- **Local search web UI** (loopback only, `127.0.0.1:8383`): browse tracks, DJ mix suggestions (Camelot) and a `/review` page for the playlist-consistency audit
- **Soulseek** (slskd) candidate selection logic — work in progress

## Requirements

Installed by `poetry install`: the Python dependencies in `pyproject.toml`.

**Not** installed by Poetry:

- `tidal-dl-ng` / `tidekeeper` — the actual downloader, invoked as a subprocess. Downloads fail without it.
- `ffmpeg` and `ffprobe` — MP3 conversion, normalization and the MP3 quality doctor.
- Google Chrome via Playwright — only for the Rate Your Music harvest: `poetry run playwright install chrome`.

## Usage

```bash
poetry run spotidal                    # interactive menu
poetry run spotidal doctor             # same as `doctor all`
poetry run spotidal doctor playlists   # also: missing | mp3 | all
poetry run spotidal nightly --check    # which Spotify/TIDAL accounts? (changes nothing)
poetry run spotidal nightly            # unattended catch-up: db <- Spotify, retry TIDAL, download what is missing
poetry run spotidal harvest            # Discogs genre harvest
poetry run spotidal harvest rym [selection|all|<playlist>] [--retry-unmatched] [--max-pages N]
```

## Credentials

### Spotify

You need your `username`, a `client ID` and a `client secret`:

1. Find your `username` in your account settings or profile URL.
2. Log in at [Spotify for Developers](https://developer.spotify.com/) and go to `Dashboard` > `Create App`.
3. Fill in a `Name` and `Description`, set both `Website` and `Redirect URIs` to `http://127.0.0.1:8888/callback`, and check the `Web API` box.
4. Copy the `Client ID` and `Client Secret` from the app settings.

### TIDAL

Obtained automatically — just open the link shown in your browser and accept the connection.

### Credentials file

Stored in `~/.config/spotidal/credentials.yml` (never commit it):

```yaml
spotify:
  client_id: <your_client_id>
  client_secret: <your_client_secret>
  username: <your_username>
  redirect_uri: http://127.0.0.1:8888/callback
  scope: playlist-read-private, user-library-read
  requests_timeout: 2

tidal:
  access_token: <your_access_token>
  refresh_token: <your_refresh_token>
  session_id: <your_session_id>
  token_type: Bearer
```

## Where state lives

User state is under `~/.config/spotidal/`: `settings.json`, `playlists.json`, `selection.json`,
`not_found.yml`, `credentials.yml`, `logs/` and `rym-profile/`.
The SQLite database and audio files live under your configured `downloadPath` (default `~/Spotidal`).

## Docs

- [AGENTS.md](AGENTS.md) — orientation for contributors and AI agents
- [docs/agents/](docs/agents/) — architecture, data model, workflows, conventions, status
- [docs/rekordbox-import.md](docs/rekordbox-import.md)

## Credits

This project began as a fork of [spotify_to_tidal](https://github.com/spotify2tidal), combined with the [python-tidal](https://github.com/tamland/python-tidal) algorithm.
It was built for personal use and learning purposes. Downloads are done with `tidal-dl-ng` / `tidekeeper`.
Thanks to everyone involved!

_Does this project solve a major problem?_
_Will this automation end anyone's suffering?_
_Probably not._
_But did I enjoy it building it...?_
