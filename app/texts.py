def kliky(n: int) -> str:
    """Czech plural forms: 1 klik, 2-4 kliky, 0 / 5+ kliků."""
    n = abs(int(n))
    if n == 1:
        return "klik"
    if 2 <= n <= 4:
        return "kliky"
    return "kliků"
