import os
import sys
import unittest

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

from src.period import Period, parse_period


class ParsePeriodTest(unittest.TestCase):
    def test_plain_number_is_days(self):
        p = parse_period("3")
        self.assertEqual(p, Period(hours=72))

    def test_hours_full_form(self):
        self.assertEqual(parse_period("12 часов"), Period(hours=12))
        self.assertEqual(parse_period("1 час"), Period(hours=1))
        self.assertEqual(parse_period("2 часа"), Period(hours=2))

    def test_hours_short(self):
        self.assertEqual(parse_period("12ч"), Period(hours=12))
        self.assertEqual(parse_period("6 ч"), Period(hours=6))

    def test_days(self):
        self.assertEqual(parse_period("5 дней"), Period(hours=120))
        self.assertEqual(parse_period("1 день"), Period(hours=24))
        self.assertEqual(parse_period("2 дня"), Period(hours=48))
        self.assertEqual(parse_period("5д"), Period(hours=120))

    def test_weeks(self):
        self.assertEqual(parse_period("1 неделя"), Period(hours=168))
        self.assertEqual(parse_period("2 недели"), Period(hours=336))
        self.assertEqual(parse_period("1н"), Period(hours=168))

    def test_english_units(self):
        self.assertEqual(parse_period("2 days"), Period(hours=48))
        self.assertEqual(parse_period("6 hours"), Period(hours=6))
        self.assertEqual(parse_period("1 week"), Period(hours=168))

    def test_returns_none_for_garbage(self):
        self.assertIsNone(parse_period(""))
        self.assertIsNone(parse_period("abc"))
        self.assertIsNone(parse_period("вчера"))

    def test_large_days_supported(self):
        self.assertEqual(parse_period("300д"), Period(hours=300 * 24))
        self.assertEqual(parse_period("100 дней"), Period(hours=100 * 24))

    def test_clamps_to_max(self):
        p = parse_period("9999 дней")
        self.assertEqual(p, Period(hours=24 * 365))

    def test_zero_rejected(self):
        self.assertIsNone(parse_period("0 часов"))


class PeriodLabelTest(unittest.TestCase):
    def test_hours_label(self):
        self.assertEqual(Period(hours=1).label, "1 час")
        self.assertEqual(Period(hours=2).label, "2 часа")
        self.assertEqual(Period(hours=5).label, "5 часов")
        self.assertEqual(Period(hours=12).label, "12 часов")

    def test_days_label(self):
        self.assertEqual(Period(hours=24).label, "1 день")
        self.assertEqual(Period(hours=48).label, "2 дня")
        self.assertEqual(Period(hours=72).label, "3 дня")
        self.assertEqual(Period(hours=24 * 5).label, "5 дней")

    def test_weeks_label(self):
        self.assertEqual(Period(hours=168).label, "1 неделя")
        self.assertEqual(Period(hours=336).label, "2 недели")


if __name__ == "__main__":
    unittest.main()
