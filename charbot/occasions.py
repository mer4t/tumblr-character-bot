"""Special days in Turkey: religious days, national holidays and Fridays."""
from __future__ import annotations

from datetime import date

# From the official Diyanet İşleri Başkanlığı tables ("Dini Günler", 2026, 2027 and
# 2028 at vakithesaplama.diyanet.gov.tr), read 2026-12-03. A kandil is the evening of
# its date. 2028 kandils that Diyanet still lists with two candidate dates are left out
# until the table settles; extend this when it does, and before the end of 2028.
RELIGIOUS_DAYS: dict[date, str] = {
    date(2026, 12, 10): "Üç Ayların Başlangıcı ve Regaib Kandili",
    date(2027, 1, 4): "Miraç Kandili",
    date(2027, 1, 22): "Berat Kandili",
    date(2027, 2, 8): "Ramazan'ın ilk günü",
    date(2027, 3, 5): "Kadir Gecesi",
    date(2027, 3, 8): "Ramazan Bayramı Arefesi",
    date(2027, 3, 9): "Ramazan Bayramı (1. gün)",
    date(2027, 3, 10): "Ramazan Bayramı (2. gün)",
    date(2027, 3, 11): "Ramazan Bayramı (3. gün)",
    date(2027, 5, 15): "Kurban Bayramı Arefesi",
    date(2027, 5, 16): "Kurban Bayramı (1. gün)",
    date(2027, 5, 17): "Kurban Bayramı (2. gün)",
    date(2027, 5, 18): "Kurban Bayramı (3. gün)",
    date(2027, 5, 19): "Kurban Bayramı (4. gün)",
    date(2027, 6, 6): "Hicri Yılbaşı",
    date(2027, 6, 15): "Aşure Günü",
    date(2027, 8, 13): "Mevlid Kandili",
    date(2027, 11, 29): "Üç Ayların Başlangıcı",
    date(2027, 12, 2): "Regaib Kandili",
    date(2027, 12, 24): "Miraç Kandili",
    date(2028, 1, 28): "Ramazan'ın ilk günü",
    date(2028, 2, 25): "Ramazan Bayramı Arefesi",
    date(2028, 2, 26): "Ramazan Bayramı (1. gün)",
    date(2028, 2, 27): "Ramazan Bayramı (2. gün)",
    date(2028, 2, 28): "Ramazan Bayramı (3. gün)",
    date(2028, 5, 4): "Kurban Bayramı Arefesi",
    date(2028, 5, 5): "Kurban Bayramı (1. gün)",
    date(2028, 5, 6): "Kurban Bayramı (2. gün)",
    date(2028, 5, 7): "Kurban Bayramı (3. gün)",
    date(2028, 5, 8): "Kurban Bayramı (4. gün)",
    date(2028, 5, 25): "Hicri Yılbaşı",
    date(2028, 6, 3): "Aşure Günü",
    date(2028, 11, 18): "Üç Ayların Başlangıcı",
}

# Fixed-date national holidays (month, day).
NATIONAL_DAYS: dict[tuple[int, int], str] = {
    (4, 23): "23 Nisan Ulusal Egemenlik ve Çocuk Bayramı",
    (5, 19): "19 Mayıs Atatürk'ü Anma, Gençlik ve Spor Bayramı",
    (8, 30): "30 Ağustos Zafer Bayramı",
    (10, 29): "29 Ekim Cumhuriyet Bayramı",
}

FRIDAY = "Cuma"


def occasions(day: date) -> list[str]:
    """Today's special days in Turkey, most significant first ([] on an ordinary day)."""
    found = []
    if day in RELIGIOUS_DAYS:
        found.append(RELIGIOUS_DAYS[day])
    if (day.month, day.day) in NATIONAL_DAYS:
        found.append(NATIONAL_DAYS[(day.month, day.day)])
    if day.weekday() == 4:
        found.append(FRIDAY)
    return found
