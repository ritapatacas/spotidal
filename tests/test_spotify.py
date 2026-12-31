import unittest

from spotidal import spotify

ID = "37i9dQZF1DXcBWIGoYBM5M"


class FakeSpotify:
    def __init__(self, count):
        self.items = [{"track": {"id": str(i), "type": "track"}} for i in range(count)]
        self.items += [{"track": None}, {"track": {"id": "e", "type": "episode"}}]

    def playlist(self, id_, fields):
        return {"id": id_, "name": "mix", "description": ""}

    def playlist_items(self, id_, fields, limit, offset, additional_types):
        end = offset + limit
        return {"items": self.items[offset:end], "next": "x" if end < len(self.items) else None}


class TestSpotify(unittest.TestCase):

    def test_playlist_id(self):
        for reference in (
            ID, f"spotify:playlist:{ID}", f"https://open.spotify.com/playlist/{ID}?si=abc",
            f"https://open.spotify.com/intl-pt/playlist/{ID}", f"open.spotify.com/user/me/playlist/{ID}",
        ):
            self.assertEqual(spotify.playlist_id(reference), ID, reference)
        for reference in ("", "mix", f"https://open.spotify.com/album/{ID}", f"https://example.com/playlist/{ID}"):
            self.assertIsNone(spotify.playlist_id(reference), reference)

    def test_every_page_is_read_in_order_without_episodes(self):
        _, tracks = spotify.get_playlist(FakeSpotify(250), ID)
        self.assertEqual([track["id"] for track in tracks], [str(i) for i in range(250)])


if __name__ == "__main__":
    unittest.main()
