# Spotidal

Copies your Spotify playlists to TIDAL, in the terminal.

> This is the **light** version, in progress on the `light` branch.
> Still to come: YouTube playlists.

## Use

Needs Python 3.11+ and [Poetry](https://python-poetry.org/).

```bash
poetry install
poetry run spotidal
```

That opens a screen with two tabs, **Spotify → TIDAL** and **TIDAL → FLAC**. In both, type to
filter, `space` to choose, or paste a playlist link and press `enter`. `ctrl+s` starts the
sync or the download; `ctrl+p` previews a sync without changing TIDAL.

Or without the screen:

```bash
poetry run spotidal sync '<spotify playlist link>' --dry-run   # look first
poetry run spotidal sync '<spotify playlist link>'
poetry run spotidal download '<tidal playlist link, or its name>' --mp3
poetry run spotidal convert                                    # every downloaded FLAC to MP3
```

Keep the quotes: the shell trips over the `?` in shared links. `--help` after a command
lists its options.

### Sync

The TIDAL playlist **with the same name** is made to match the source: same tracks, same
order. If that would remove tracks from it, you are shown which and asked first.

### Download and MP3

Needs a TIDAL account with an active subscription, and two programs:

```bash
brew install ffmpeg
pipx install tidekeeper
```

Files go to `<folder>/flac/<playlist>/<artist> - <title>.flac`, and the MP3 (320 kbps) to the
same place under `<folder>/mp3`. The folder is `~/Music/Spotidal` until you choose another.
What is already there is skipped, so running it again only gets what is missing.

The first download opens a TIDAL login of its own; it can be another account than the one with
the playlists. `spotidal download --login` changes it. Only whole, lossless files are kept: a
30 s preview, a cut file or a lossy version is reported as failed.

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
