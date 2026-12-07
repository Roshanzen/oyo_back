import re

NEPAL_MOBILE_REGEX = re.compile(r'^(98|97)\d{8}$')


def normalize_nepal_delivery_phone(raw_phone: str | None) -> str:
    """
    Strip formatting and country code (+977 / 977) and validate Nepal 10-digit
    mobile format (98XXXXXXXX or 97XXXXXXXX). Returns the 10-digit string or ''.
    """
    if not raw_phone:
        return ''
    digits = re.sub(r'\D', '', str(raw_phone).strip())
    if digits.startswith('977') and len(digits) == 13:
        digits = digits[3:]
    elif digits.startswith('0') and len(digits) == 11:
        digits = digits[1:]
    if NEPAL_MOBILE_REGEX.match(digits):
        return digits
    return ''
