"""Derived search data. These fields contain personal data, not anonymized identifiers."""
import re
import unicodedata


def search_name(value):
    normalized = unicodedata.normalize("NFKC", value or "").casefold().replace("ё", "е")
    return " ".join(normalized.split())[:480]


def search_phone(value):
    return "".join(str(unicodedata.decimal(c)) for c in value or "" if c.isdecimal())[:32]


def phone_query(value):
    """Do not search phone fragments from mixed name/number queries."""
    return search_phone(value) if re.fullmatch(r"[+\d\s()\-]+", value or "") else ""
