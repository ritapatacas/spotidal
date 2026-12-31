import getpass
import webbrowser

import requests
import spotipy
import tidalapi
from requests.adapters import HTTPAdapter

from . import config
from .text import Text as t

SPOTIFY_SCOPES = "playlist-read-private playlist-read-collaborative"
SPOTIFY_REDIRECT_URI = "http://127.0.0.1:8888/callback"
TIDAL_TIMEOUT_S = 10


def ask_in_terminal() -> tuple[str, str]:
    return input("Spotify client id: "), getpass.getpass("Spotify client secret: ")


def open_spotify(ask=ask_in_terminal) -> spotipy.Spotify:
    """`ask` returns (client id, client secret) when none are saved yet."""
    credentials = config.load_credentials().get("spotify")
    if not credentials:
        print(t.log("Spotify credentials needed (see README: Credentials)"))
        client_id, client_secret = (value.strip() for value in ask())
        if not client_id or not client_secret:
            raise RuntimeError("no Spotify credentials given")
        credentials = {
            "client_id": client_id,
            "client_secret": client_secret,
            "redirect_uri": SPOTIFY_REDIRECT_URI,
        }
        config.save_credentials("spotify", credentials)
    config.ensure_config_dir()
    auth = spotipy.SpotifyOAuth(
        client_id=credentials["client_id"],
        client_secret=credentials["client_secret"],
        redirect_uri=credentials.get("redirect_uri", SPOTIFY_REDIRECT_URI),
        scope=SPOTIFY_SCOPES,
        requests_timeout=10,
        cache_handler=spotipy.CacheFileHandler(cache_path=str(config.SPOTIFY_TOKEN)),
    )
    auth.get_access_token(as_dict=False)
    if config.SPOTIFY_TOKEN.exists():
        config.SPOTIFY_TOKEN.chmod(0o600)
    return spotipy.Spotify(auth_manager=auth, requests_timeout=10)


class _TimeoutAdapter(HTTPAdapter):
    """tidalapi sends its requests without a timeout, so an unreachable TIDAL
    would hang the app forever at startup."""

    def send(self, request, **kwargs):
        if kwargs.get("timeout") is None:
            kwargs["timeout"] = TIDAL_TIMEOUT_S
        return super().send(request, **kwargs)


def _restore(session, saved) -> bool:
    http = session.request_session
    http.mount("https://", _TimeoutAdapter())
    try:
        return session.load_oauth_session(
            token_type=saved["token_type"],
            access_token=saved["access_token"],
            refresh_token=saved["refresh_token"],
        )
    except (requests.ConnectionError, requests.Timeout) as error:
        # offline: a new login would hang the same way
        raise ConnectionError(
            f"TIDAL is unreachable (no response in {TIDAL_TIMEOUT_S}s); "
            "check your network/VPN and try again"
        ) from error
    except Exception as error:
        print(t.warning(f"the saved TIDAL session did not load ({type(error).__name__})"))
        return False
    finally:
        http.mount("https://", HTTPAdapter())


def open_tidal() -> tidalapi.Session:
    saved = config.load_credentials().get("tidal")
    session = tidalapi.Session()
    if not (saved and saved.get("access_token") and _restore(session, saved)):
        session = tidalapi.Session()
        login, future = session.login_oauth()
        url = login.verification_uri_complete
        if not url.startswith("https://"):
            url = "https://" + url
        print(t.log(f"log in to TIDAL in the browser: {url}"))
        webbrowser.open(url)
        future.result()
    # also after a restore: tidalapi may have refreshed the token
    config.save_credentials("tidal", {
        "token_type": session.token_type,
        "access_token": session.access_token,
        "refresh_token": session.refresh_token,
    })
    return session
