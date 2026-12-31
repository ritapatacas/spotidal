"""What earlier runs already found out, in a small SQLite file:
source track id -> TIDAL track id, which tracks were not on TIDAL, and a cache of
what Spotify and TIDAL answered, kept until `clear_cache` ("fresh")."""
import json
import sqlite3
import time

RETRY_AFTER_S = 7 * 24 * 3600


class Store:
    def __init__(self, path):
        self._db = sqlite3.connect(path)
        with self._db:
            self._db.execute(
                "CREATE TABLE IF NOT EXISTS matches (source_id TEXT PRIMARY KEY, tidal_id INTEGER NOT NULL)"
            )
            self._db.execute(
                "CREATE TABLE IF NOT EXISTS not_found (source_id TEXT PRIMARY KEY, retry_at REAL NOT NULL)"
            )
            self._db.execute(
                "CREATE TABLE IF NOT EXISTS cache (key TEXT PRIMARY KEY, value TEXT NOT NULL)"
            )

    def cached(self, key):
        """The saved value, or None."""
        row = self._db.execute("SELECT value FROM cache WHERE key = ?", (key,)).fetchone()
        return json.loads(row[0]) if row else None

    def cache(self, key, value):
        with self._db:
            self._db.execute("INSERT OR REPLACE INTO cache VALUES (?, ?)", (key, json.dumps(value)))

    def clear_cache(self):
        """Forget the answers, not the matches."""
        with self._db:
            self._db.execute("DELETE FROM cache")

    def known(self, source_ids) -> dict:
        """{source_id: tidal_id} for the ids that were matched before."""
        known = {}
        for source_id in source_ids:
            row = self._db.execute(
                "SELECT tidal_id FROM matches WHERE source_id = ?", (source_id,)
            ).fetchone()
            if row:
                known[source_id] = row[0]
        return known

    def save_matches(self, matches: dict):
        with self._db:
            self._db.executemany("INSERT OR REPLACE INTO matches VALUES (?, ?)", matches.items())
            self._db.executemany(
                "DELETE FROM not_found WHERE source_id = ?", [(key,) for key in matches]
            )

    def save_not_found(self, source_ids):
        retry_at = time.time() + RETRY_AFTER_S
        with self._db:
            self._db.executemany(
                "INSERT OR REPLACE INTO not_found VALUES (?, ?)",
                [(source_id, retry_at) for source_id in source_ids],
            )

    def recently_not_found(self, source_id) -> bool:
        return self._db.execute(
            "SELECT 1 FROM not_found WHERE source_id = ? AND retry_at > ?",
            (source_id, time.time()),
        ).fetchone() is not None

    def close(self):
        self._db.close()
