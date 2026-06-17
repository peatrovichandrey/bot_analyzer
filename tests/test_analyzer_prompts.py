import unittest
from datetime import datetime

from src.analyzer import PROMPT_TEMPLATE, build_prompt, build_retry_prompt, parse_threads, parse_ids_from_list
from src.models import Message


def sample_messages():
    return [
        Message(
            id=101,
            sender_id=1,
            sender_name="Ivan",
            text="Нужно выбрать API и сделать интеграцию.",
            date=datetime(2026, 1, 2, 3, 4),
        ),
        Message(
            id=102,
            sender_id=2,
            sender_name="Petr",
            text="Давайте на OpenRouter.",
            date=datetime(2026, 1, 2, 3, 5),
        ),
        Message(
            id=103,
            sender_id=3,
            sender_name="Maria",
            text="Согласна, OpenRouter норм.",
            date=datetime(2026, 1, 2, 3, 6),
        ),
    ]


class BuildPromptTest(unittest.TestCase):
    def test_includes_message_ids(self):
        prompt = build_prompt(sample_messages(), "Тестовый чат")
        self.assertIn("[101]", prompt)
        self.assertIn("[102]", prompt)
        self.assertIn("[103]", prompt)

    def test_includes_chat_title(self):
        prompt = build_prompt(sample_messages(), "Python & Bots")
        self.assertIn("Python & Bots", prompt)

    def test_includes_message_count(self):
        prompt = build_prompt(sample_messages(), "Чат")
        self.assertIn("3 шт", prompt)

    def test_shows_media_type_tag_for_text_with_media(self):
        msgs = [
            Message(id=1, sender_id=1, sender_name="A", text="Смотри файл",
                     date=datetime.now(), has_media=True, media_type="документ"),
        ]
        prompt = build_prompt(msgs, "Чат")
        self.assertIn("[1] [", prompt)
        self.assertIn("] A: Смотри файл [документ]", prompt)

    def test_no_tag_when_text_is_media_type(self):
        msgs = [
            Message(id=1, sender_id=1, sender_name="A", text="[фото]",
                     date=datetime.now(), has_media=True, media_type="фото"),
        ]
        prompt = build_prompt(msgs, "Чат")
        text = "A: [фото]"
        self.assertIn(text, prompt)
        self.assertEqual(prompt.count("[фото]"), 1)

    def test_no_tag_for_text_only_messages(self):
        lines = build_prompt(sample_messages(), "Чат").split("\n")
        for m in sample_messages():
            self.assertTrue(any(str(m.id) in l and "[" not in l.split(":")[1] for l in lines))

    def test_formats_timestamp(self):
        prompt = build_prompt(sample_messages(), "Чат")
        self.assertIn("02.01 03:04", prompt)


class BuildRetryPromptTest(unittest.TestCase):
    def test_contains_messages(self):
        prompt = build_retry_prompt(sample_messages())
        self.assertIn("[101]", prompt)
        self.assertIn("[102]", prompt)

    def test_asks_for_ids(self):
        prompt = build_retry_prompt(sample_messages())
        self.assertIn("ID", prompt)


class ParseThreadsTest(unittest.TestCase):
    def test_valid_json(self):
        raw = '{"threads": [{"message_ids": [101, 102], "comment": "Решили API"}]}'
        result = parse_threads(raw, {101, 102, 103})
        self.assertEqual(len(result), 1)
        self.assertEqual(result[0].message_ids, [101, 102])
        self.assertEqual(result[0].comment, "Решили API")

    def test_filters_invalid_ids(self):
        raw = '{"threads": [{"message_ids": [101, 999], "comment": "Тест"}]}'
        result = parse_threads(raw, {101, 102})
        self.assertEqual(len(result), 1)
        self.assertEqual(result[0].message_ids, [101])

    def test_skips_empty_comment(self):
        raw = '{"threads": [{"message_ids": [101], "comment": ""}]}'
        result = parse_threads(raw, {101})
        self.assertEqual(len(result), 0)

    def test_empty_threads(self):
        raw = '{"threads": []}'
        result = parse_threads(raw, {101})
        self.assertEqual(len(result), 0)

    def test_invalid_json(self):
        result = parse_threads("not json at all", {101})
        self.assertEqual(len(result), 0)

    def test_strips_markdown_fences(self):
        raw = '```json\n{"threads": [{"message_ids": [101], "comment": "ОК"}]}\n```'
        result = parse_threads(raw, {101})
        self.assertEqual(len(result), 1)

    def test_multiple_threads(self):
        raw = (
            '{"threads": ['
            '{"message_ids": [101], "comment": "Ветка 1"}, '
            '{"message_ids": [102, 103], "comment": "Ветка 2"}'
            "]}"
        )
        result = parse_threads(raw, {101, 102, 103})
        self.assertEqual(len(result), 2)

    def test_supports_singular_key(self):
        raw = '{"thread": {"message_ids": [101], "comment": "Тест"}}'
        result = parse_threads(raw, {101})
        self.assertEqual(len(result), 1)

    def test_supports_message_id_singular(self):
        raw = '{"threads": [{"message_id": 101, "comment": "Один"}]}'
        result = parse_threads(raw, {101})
        self.assertEqual(len(result), 1)

    def test_supports_string_ids(self):
        raw = '{"threads": [{"message_ids": ["101", "102"], "comment": "Строки"}]}'
        result = parse_threads(raw, {101, 102})
        self.assertEqual(len(result), 1)


class ParseIdsFromListTest(unittest.TestCase):
    def test_parses_comma_separated(self):
        self.assertEqual(parse_ids_from_list("101, 102, 103", {101, 102, 103}), [101, 102, 103])

    def test_filters_invalid(self):
        self.assertEqual(parse_ids_from_list("101, 999", {101}), [101])

    def test_empty(self):
        self.assertEqual(parse_ids_from_list("", {101}), [])

    def test_handles_text_around(self):
        self.assertEqual(parse_ids_from_list("Важные: 101, 102", {101, 102}), [101, 102])


class PromptContentTest(unittest.TestCase):
    def test_template_contains_json(self):
        self.assertIn("JSON", PROMPT_TEMPLATE)

    def test_template_contains_threads(self):
        self.assertIn("threads", PROMPT_TEMPLATE)

    def test_template_contains_comment(self):
        self.assertIn("comment", PROMPT_TEMPLATE)

    def test_template_mentions_document(self):
        self.assertIn("документ", PROMPT_TEMPLATE)


if __name__ == "__main__":
    unittest.main()
