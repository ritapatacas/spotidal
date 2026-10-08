"""`spotidal accounts`: which TIDAL account is the app's session, and which is
tidekeeper's (the downloader)? Read-only; tokens are used but never printed."""
import tidalapi

from ..model.helpers import td_downloader


def mask_email(value):
    """'someone@example.com' -> 'so***@ex***.com' (enough to recognise it)."""
    value = str(value or "")
    if "@" not in value:
        return value[:2] + "***" if value else ""
    name, _, domain = value.partition("@")
    host, _, tld = domain.rpartition(".")
    return f"{name[:2]}***@{host[:2]}***.{tld}"


def describe(session):
    """Lines describing the account a tidalapi session belongs to."""
    from .nightly import tidal_subscription

    user = session.user
    meta = getattr(user, "profile_metadata", None) or {}
    created = str(meta.get("created") or "")[:10]
    lines = [
        f"user id       : {user.id}",
        f"username      : {mask_email(getattr(user, 'username', ''))}",
        f"email         : {mask_email(getattr(user, 'email', ''))}",
        f"first name    : {meta.get('firstName') or '?'}",
        f"country       : {meta.get('countryCode') or '?'}",
        f"created       : {created or '?'}",
        f"subscription  : {tidal_subscription(session)[1]}",
    ]
    return lines


def tidekeeper_session():
    """A tidalapi session using tidekeeper's token (not saved anywhere)."""
    from tidal_dl.paths import PATHS
    from tidal_dl.settings import TOKEN

    TOKEN.read(PATHS.getTokenPath())
    if not TOKEN.accessToken:
        return None
    session = tidalapi.Session()
    ok = session.load_oauth_session(
        token_type="Bearer",
        access_token=TOKEN.accessToken,
        refresh_token=TOKEN.refreshToken,
    )
    return session if ok else None


def run_accounts_cli():
    td_downloader.NONINTERACTIVE = True  # never open a login from here
    from ..model import auth

    for label, opener in (
        ("the app (playlists)", auth.get_td_session),
        ("tidekeeper (downloads)", tidekeeper_session),
    ):
        print(f"\n{label}")
        try:
            session = opener()
            if not session:
                print("  not logged in, or the saved token was rejected")
                continue
            for line in describe(session):
                print("  " + line)
        except Exception as error:
            print(f"  could not read it: {type(error).__name__}: {error}")
    return 0
