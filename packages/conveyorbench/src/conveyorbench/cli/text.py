"""Terminal-safe rendering of untrusted values."""


def safe_text(value: object) -> str:
    return "".join(c if c.isprintable() else ascii(c)[1:-1] for c in str(value))


def display_values(value):
    if isinstance(value, str):
        return safe_text(value)
    if isinstance(value, list):
        return [display_values(v) for v in value]
    if isinstance(value, dict):
        return {safe_text(k): display_values(v) for k, v in value.items()}
    return value
