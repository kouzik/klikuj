"""Per-user quick-add buttons: parsing, validation and (de)serialisation."""

from .config import DEFAULT_QUICK_COUNTS, MAX_ENTRY, QUICK_COUNT_SLOTS


def parse_form(values: list[str]) -> list[int]:
    """Validate the submitted values; return them sorted. Raises ValueError with a user-facing message."""
    if len(values) != QUICK_COUNT_SLOTS:
        raise ValueError(f"Vyplň přesně {QUICK_COUNT_SLOTS} počty.")
    counts: list[int] = []
    for raw in values:
        try:
            n = int(raw.strip())
        except ValueError:
            raise ValueError("Každý počet musí být celé číslo.") from None
        if not 1 <= n <= MAX_ENTRY:
            raise ValueError(f"Každý počet musí být mezi 1 a {MAX_ENTRY}.")
        counts.append(n)
    if len(set(counts)) != len(counts):
        raise ValueError("Počty se nesmí opakovat.")
    return sorted(counts)


def serialize(counts: list[int]) -> str:
    return ",".join(str(n) for n in counts)


def load(stored: str | None) -> list[int]:
    """Counts stored for a user; NULL or anything malformed falls back to the defaults."""
    if not stored:
        return list(DEFAULT_QUICK_COUNTS)
    try:
        return parse_form(stored.split(","))
    except ValueError:
        return list(DEFAULT_QUICK_COUNTS)
