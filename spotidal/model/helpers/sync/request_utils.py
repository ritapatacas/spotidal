import asyncio
import requests
import sys
import spotipy
import tidalapi
import traceback
from ....view.text import Text as t

# Answers that waiting cannot change: the playlist/track is gone or not ours.
PERMANENT_HTTP_STATUSES = {403, 404}


def http_status(error):
    return getattr(error, "http_status", None) or getattr(
        getattr(error, "response", None), "status_code", None
    )


def is_permanent_error(error):
    return http_status(error) in PERMANENT_HTTP_STATUSES


# seconds to wait before retry number n (n = retries still left). Rate limits (429) need
# long waits; a 5xx on one request rarely improves after minutes, so it gives up sooner.
RATE_LIMIT_SCHEDULE = {5: 1, 4: 10, 3: 60, 2: 5 * 60, 1: 10 * 60}
SERVER_ERROR_SCHEDULE = {5: 1, 4: 5, 3: 15, 2: 30, 1: 60}


def retry_schedule(error):
    status = http_status(error)
    return SERVER_ERROR_SCHEDULE if status and 500 <= status < 600 else RATE_LIMIT_SCHEDULE


async def repeat_on_request_error(function, *args, remaining=5, **kwargs):
    # utility to repeat calling the function up to 5 times if an exception is thrown
    try:
        return await function(*args, **kwargs)
    except (
        tidalapi.exceptions.TooManyRequests,
        requests.exceptions.RequestException,
        spotipy.exceptions.SpotifyException,
    ) as e:
        if is_permanent_error(e):
            print(t.log(f"{str(e)} occurred; retrying cannot help"))
            raise
        if remaining:
            print(t.log(f"{str(e)} occurred, retrying {remaining} times"))
        else:
            print(t.log(f"{str(e)} could not be recovered"))

        if (
            isinstance(e, requests.exceptions.RequestException)
            and not e.response is None
        ):
            print(t.log(f"response message: {e.response.text}"))
            print(t.log(f"response headers: {e.response.headers}"))

        if not remaining:
            print(t.log("aborting sync"))
            print(t.log(f"the following arguments were provided\n\n {str(args)}"))
            print(traceback.format_exc())
            # raise, not sys.exit: an unrecoverable request must fail this one
            # job, not kill a run that has hours of other work to do
            raise
        # sleep variable length of time depending on retry number
        await asyncio.sleep(retry_schedule(e).get(remaining, 1))
        return await repeat_on_request_error(
            function, *args, remaining=remaining - 1, **kwargs
        )
