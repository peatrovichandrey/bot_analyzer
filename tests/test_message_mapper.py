import unittest
from datetime import datetime
from types import SimpleNamespace

from src.message_mapper import get_sender_name, get_media_type, to_message


class SenderNameTest(unittest.TestCase):
    def test_maps_user_sender_name(self):
        sender = SimpleNamespace(first_name="Ivan", last_name="Petrov")
        self.assertEqual(get_sender_name(sender, 42), "Ivan Petrov")

    def test_maps_chat_sender_title(self):
        sender = SimpleNamespace(title="Team Chat")
        self.assertEqual(get_sender_name(sender, 42), "Team Chat")


class MediaTypeTest(unittest.TestCase):
    def test_photo(self):
        msg = SimpleNamespace(photo="some", video=None, document=None, sticker=None,
                              voice=None, audio=None, animation=None, video_note=None)
        self.assertEqual(get_media_type(msg), "фото")

    def test_video(self):
        msg = SimpleNamespace(photo=None, video="some", document=None, sticker=None,
                              voice=None, audio=None, animation=None, video_note=None)
        self.assertEqual(get_media_type(msg), "видео")

    def test_document(self):
        msg = SimpleNamespace(photo=None, video=None, document="some", sticker=None,
                              voice=None, audio=None, animation=None, video_note=None)
        self.assertEqual(get_media_type(msg), "документ")

    def test_no_media(self):
        msg = SimpleNamespace(photo=None, video=None, document=None, sticker=None,
                              voice=None, audio=None, animation=None, video_note=None)
        self.assertIsNone(get_media_type(msg))


class ToMessageTest(unittest.TestCase):
    def test_skips_empty_text_no_media(self):
        raw_message = SimpleNamespace(
            text="", id=1, sender_id=42, sender=None, date=datetime.now(),
            photo=None, video=None, document=None, sticker=None,
            voice=None, audio=None, animation=None, video_note=None,
        )
        self.assertIsNone(to_message(raw_message))

    def test_maps_text_message(self):
        dt = datetime(2026, 1, 2, 3, 4)
        raw_message = SimpleNamespace(
            id=7,
            sender_id=42,
            sender=SimpleNamespace(first_name="Ivan", last_name=None),
            text="Hello",
            date=dt,
            photo=None, video=None, document=None, sticker=None,
            voice=None, audio=None, animation=None, video_note=None,
        )

        message = to_message(raw_message)

        self.assertIsNotNone(message)
        self.assertEqual(message.id, 7)
        self.assertEqual(message.sender_id, 42)
        self.assertEqual(message.sender_name, "Ivan")
        self.assertEqual(message.text, "Hello")
        self.assertEqual(message.date, dt)
        self.assertFalse(message.has_media)

    def test_includes_media_only_photo(self):
        raw_message = SimpleNamespace(
            id=10,
            sender_id=5,
            sender=SimpleNamespace(first_name="A", last_name=None),
            text="",
            date=datetime.now(),
            photo="some_photo", video=None, document=None, sticker=None,
            voice=None, audio=None, animation=None, video_note=None,
        )

        message = to_message(raw_message)

        self.assertIsNotNone(message)
        self.assertTrue(message.has_media)
        self.assertEqual(message.media_type, "фото")
        self.assertEqual(message.text, "[фото]")

    def test_includes_media_with_text(self):
        raw_message = SimpleNamespace(
            id=11,
            sender_id=5,
            sender=SimpleNamespace(first_name="A", last_name=None),
            text="Смотри",
            date=datetime.now(),
            photo="some_photo", video=None, document=None, sticker=None,
            voice=None, audio=None, animation=None, video_note=None,
        )

        message = to_message(raw_message)

        self.assertIsNotNone(message)
        self.assertTrue(message.has_media)
        self.assertEqual(message.media_type, "фото")
        self.assertEqual(message.text, "Смотри")

    def test_document_media_type(self):
        raw_message = SimpleNamespace(
            id=12,
            sender_id=5,
            sender=SimpleNamespace(first_name="A", last_name=None),
            text="",
            date=datetime.now(),
            photo=None, video=None, document="some_file", sticker=None,
            voice=None, audio=None, animation=None, video_note=None,
        )

        message = to_message(raw_message)

        self.assertIsNotNone(message)
        self.assertTrue(message.has_media)
        self.assertEqual(message.media_type, "документ")
        self.assertEqual(message.text, "[документ]")


class EntitiesToHtmlTest(unittest.TestCase):
    def test_no_entities(self):
        from src.message_mapper import entities_to_html
        self.assertEqual(entities_to_html("Hello", None), "Hello")
        self.assertEqual(entities_to_html("Hello", []), "Hello")

    def test_escapes_text(self):
        from src.message_mapper import entities_to_html
        self.assertEqual(entities_to_html("<b>text</b>", None), "&lt;b&gt;text&lt;/b&gt;")

    def test_bold(self):
        from telethon.tl.types import MessageEntityBold
        from src.message_mapper import entities_to_html
        ent = MessageEntityBold(offset=0, length=5)
        self.assertEqual(entities_to_html("Hello world", [ent]),
                         "<b>Hello</b> world")

    def test_italic(self):
        from telethon.tl.types import MessageEntityItalic
        from src.message_mapper import entities_to_html
        ent = MessageEntityItalic(offset=6, length=5)
        self.assertEqual(entities_to_html("Hello world", [ent]),
                         "Hello <i>world</i>")

    def test_multiple_entities(self):
        from telethon.tl.types import (MessageEntityBold, MessageEntityItalic)
        from src.message_mapper import entities_to_html
        bold = MessageEntityBold(offset=0, length=5)
        italic = MessageEntityItalic(offset=6, length=5)
        self.assertEqual(entities_to_html("Hello world", [bold, italic]),
                         "<b>Hello</b> <i>world</i>")

    def test_text_url(self):
        from telethon.tl.types import MessageEntityTextUrl
        from src.message_mapper import entities_to_html
        ent = MessageEntityTextUrl(offset=0, length=5, url="https://x.com")
        self.assertEqual(entities_to_html("click", [ent]),
                         '<a href="https://x.com">click</a>')

    def test_code(self):
        from telethon.tl.types import MessageEntityCode
        from src.message_mapper import entities_to_html
        ent = MessageEntityCode(offset=0, length=8)
        self.assertEqual(entities_to_html("print(1)", [ent]),
                         "<code>print(1)</code>")

    def test_escapes_inside_tag(self):
        from telethon.tl.types import MessageEntityBold
        from src.message_mapper import entities_to_html
        ent = MessageEntityBold(offset=0, length=5)
        self.assertEqual(entities_to_html("a < b", [ent]),
                         "<b>a &lt; b</b>")

    def test_escapes_url(self):
        from telethon.tl.types import MessageEntityTextUrl
        from src.message_mapper import entities_to_html
        ent = MessageEntityTextUrl(offset=0, length=4, url='x.com/"a"')
        self.assertEqual(entities_to_html("link", [ent]),
                         '<a href="x.com/&quot;a&quot;">link</a>')


if __name__ == "__main__":
    unittest.main()
