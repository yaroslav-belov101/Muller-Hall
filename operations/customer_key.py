import hashlib
import re
import unicodedata


def customer_key(phone):
    """Стабильный идентификатор по номеру, не подтверждение личности.
    Российские 8/+7 и 10-значные мобильные приводятся к одному виду.
    """
    if not phone or not re.fullmatch(r"[+\d\s()\-]+", phone):
        return ""
    digits = "".join(str(unicodedata.decimal(c)) for c in phone if c.isdecimal())
    if not phone.strip().startswith("+") and len(digits) == 10 and digits.startswith("9"):
        digits = "7" + digits
    if not phone.strip().startswith("+") and len(digits) == 11 and digits.startswith("8"):
        digits = "7" + digits[1:]
    if not 10 <= len(digits) <= 15:
        return ""
    return hashlib.sha256(("muller-guest-v1:" + digits).encode()).hexdigest()
