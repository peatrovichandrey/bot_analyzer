import unittest

from src.invite_links import parse_invite_hash, parse_public_username


class InviteLinkParsingTest(unittest.TestCase):
    def test_parses_t_me_plus_link(self):
        self.assertEqual(parse_invite_hash("https://t.me/+abc_DEF-123"), "abc_DEF-123")

    def test_parses_joinchat_link(self):
        self.assertEqual(parse_invite_hash("t.me/joinchat/abcDEF123"), "abcDEF123")

    def test_invite_hash_rejects_public_chat_link(self):
        self.assertIsNone(parse_invite_hash("https://t.me/public_channel"))

    def test_parses_public_chat_link(self):
        self.assertEqual(parse_public_username("https://t.me/ru_python"), "ru_python")

    def test_parses_public_chat_username(self):
        self.assertEqual(parse_public_username("@ru_python"), "ru_python")

    def test_public_username_rejects_invite_link(self):
        self.assertIsNone(parse_public_username("https://t.me/+abc_DEF-123"))


if __name__ == "__main__":
    unittest.main()
