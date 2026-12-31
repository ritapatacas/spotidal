# AGENTS.md

Spotidal **light** (branch `light`): a small command-line app that copies playlists to
TIDAL. Python 3.11+, Poetry. The full app is on `dev` and will move to its own repository,
`spotidal-extended`; this branch then becomes `main` here. **Never merge `light` into
`dev`**: it deletes most of that app. Share fixes with `git cherry-pick`.

| File | Role |
|---|---|
| `cli.py` | arguments, prompts, report |
| `tui.py` | the Textual screen (`spotidal` without arguments); runs `cli.sync_all` in a thread |
| `progress.py` | progress bars, drawn by tqdm or by the screen |
| `config.py` | paths and credentials, all under `~/.config/spotidal-light/` |
| `auth.py` | Spotify and TIDAL sessions |
| `spotify.py` | reads a source playlist |
| `sync.py` | the sync itself; does not know where the tracks came from |
| `search.py`, `match.py` | finding a source track on TIDAL |
| `tidal.py` | reading and writing TIDAL playlists |
| `store.py` | SQLite memory of matches and misses, and the cache of playlist lists |

Rules: the code outside `cli.py` and `tui.py` never asks for input or draws bars itself: it takes
a callback, or uses `progress.py`. source tracks are dicts shaped like Spotify's; a new source gives them that shape
and a prefixed `id`. Never remove tracks from a TIDAL playlist without confirmation, and
never empty one. A failed search is not a "not found". Playlist lists come from the cache
until the user asks for fresh ones; the TIDAL tracks about to be edited never do. Tests must
not touch the real `~/.config/spotidal-light`. Never read or print credentials.

Planned: TIDAL to FLAC (from `td_downloader.py` and `preview_guard.py` on `dev`), FLAC to
MP3 (`flac_to_mp3.py` on `dev`), YouTube playlists (new).

Check: `poetry run python -m unittest discover -s tests`
