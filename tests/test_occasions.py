from datetime import date

from charbot.occasions import NATIONAL_DAYS, RELIGIOUS_DAYS, occasions


def test_ordinary_day_has_none():
    assert occasions(date(2026, 12, 3)) == []  # a Thursday


def test_religious_national_and_friday_combine_in_order():
    assert occasions(date(2026, 12, 10)) == ["Üç Ayların Başlangıcı ve Regaib Kandili"]
    assert occasions(date(2027, 1, 22)) == ["Berat Kandili", "Cuma"]
    assert occasions(date(2026, 12, 4)) == ["Cuma"]
    assert occasions(date(2027, 4, 23)) == ["23 Nisan Ulusal Egemenlik ve Çocuk Bayramı", "Cuma"]
    assert occasions(date(2028, 10, 29)) == ["29 Ekim Cumhuriyet Bayramı"]


def test_table_weekdays_match_the_diyanet_tables():
    # Weekdays as printed in Diyanet's tables; a mistyped date would break these.
    weekday = {
        date(2026, 12, 10): 3, date(2027, 1, 4): 0, date(2027, 1, 22): 4,
        date(2027, 2, 8): 0, date(2027, 3, 5): 4, date(2027, 3, 9): 1,
        date(2027, 5, 16): 6, date(2027, 6, 6): 6, date(2027, 8, 13): 4,
        date(2027, 12, 2): 3, date(2027, 12, 24): 4, date(2028, 1, 28): 4,
        date(2028, 2, 26): 5, date(2028, 5, 5): 4, date(2028, 5, 25): 3,
        date(2028, 11, 18): 5,
    }
    for day, wd in weekday.items():
        assert day in RELIGIOUS_DAYS and day.weekday() == wd, day
    for day, name in RELIGIOUS_DAYS.items():
        assert 2026 <= day.year <= 2028 and name.strip()
    assert all(name.strip() for name in NATIONAL_DAYS.values())
