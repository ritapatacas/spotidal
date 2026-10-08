import unittest
from types import SimpleNamespace
from unittest.mock import patch

from spotidal.controller import accounts


class TestMask(unittest.TestCase):

    def test_email(self):
        self.assertEqual(accounts.mask_email("rita@example.com"), "ri***@ex***.com")

    def test_no_at_sign(self):
        self.assertEqual(accounts.mask_email("ritapatacas"), "ri***")

    def test_empty(self):
        self.assertEqual(accounts.mask_email(None), "")

    def test_the_full_address_never_appears(self):
        masked = accounts.mask_email("someone.private@mail.pt")
        self.assertNotIn("someone.private", masked)


class TestDescribe(unittest.TestCase):

    def test_lines_identify_the_account_without_the_secret_parts(self):
        user = SimpleNamespace(
            id=84900506, username="rita@example.com", email="rita@example.com",
            profile_metadata={"firstName": "Rita", "countryCode": "PT", "created": "2019-03-04T10:00:00.000+0000"},
        )
        session = SimpleNamespace(user=user)
        with patch("spotidal.controller.nightly.tidal_subscription", return_value=(True, "ACTIVE (HIFI)")):
            text = "\n".join(accounts.describe(session))
        self.assertIn("84900506", text)
        self.assertIn("2019-03-04", text)
        self.assertIn("ACTIVE (HIFI)", text)
        self.assertNotIn("rita@example.com", text)


if __name__ == "__main__":
    unittest.main()
