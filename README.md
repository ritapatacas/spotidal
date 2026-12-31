# Spotidal

Copies your Spotify playlists to TIDAL, in the terminal.

> This is the **light** version, in progress on the `light` branch.
> Still to come: downloading TIDAL playlists as FLAC, FLAC to MP3, and YouTube playlists.

## Use

Needs Python 3.11+ and [Poetry](https://python-poetry.org/).

```bash
poetry install
poetry run spotidal
```

That opens a screen with your Spotify playlists: type to filter, `space` to choose, or paste
a playlist link and press `enter`. **Preview** (`ctrl+p`) searches and reports without
changing TIDAL; **Sync** (`ctrl+s`) does it.

Or without the screen, for scripts:

```bash
poetry run spotidal sync 'https://open.spotify.com/playlist/<id>' --dry-run   # look first
poetry run spotidal sync 'https://open.spotify.com/playlist/<id>'
```

Keep the quotes: the shell trips over the `?` in shared links.

| Option | |
|---|---|
| `--dry-run` | search and report, change nothing on TIDAL |
| `--name NAME` | name of the TIDAL playlist (default: the same name) |
| `--retry` | search again for tracks that were not found in the last 7 days |
| `--fresh` | ask Spotify and TIDAL for everything again |
| `--yes` | do not ask before removing tracks |

The TIDAL playlist **with the same name** is made to match the source: same tracks, same
order. If that would remove tracks from it, you are shown which and asked first.

### Cache

The lists of your playlists, with their number of tracks, are saved, so opening the screen or syncing does not load them
again. After creating, renaming or changing playlists, press `ctrl+r` (**Fresh**) or use `--fresh`.
A Spotify playlist's tracks are loaded again only when it changed. The tracks of the TIDAL
playlist being synced are always read, because they are about to be edited.

## Credentials

The first run asks for a Spotify client id and secret:

1. In [Spotify for Developers](https://developer.spotify.com/), go to `Dashboard` > `Create App`.
2. Set the `Redirect URI` to `http://127.0.0.1:8888/callback` and check `Web API`.
3. Copy the `Client ID` and `Client Secret` from the app settings.

Spotify and TIDAL then each open a login page in the browser.

Everything is kept in `~/.config/spotidal-light/` (`SPOTIDAL_LIGHT_HOME` changes it). It
holds your credentials: never commit it. See `example_credentials.yml` for the format.
