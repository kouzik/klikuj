DEFAULT_EXERCISE = "kliky"

# key -> (label, 1, 2-4, 0 / 5+). The 0 / 5+ form is also the genitive plural ("počet kliků"),
# the 2-4 form is also the accusative plural ("přidat kliky").
EXERCISES: dict[str, tuple[str, str, str, str]] = {
    "kliky": ("Kliky", "klik", "kliky", "kliků"),
    "drepy": ("Dřepy", "dřep", "dřepy", "dřepů"),
}


def normalize_exercise(exercise: str | None) -> str:
    return exercise if exercise in EXERCISES else DEFAULT_EXERCISE


def exercise_label(exercise: str | None) -> str:
    return EXERCISES[normalize_exercise(exercise)][0]


def reps(n: int, exercise: str | None = DEFAULT_EXERCISE) -> str:
    """Czech plural forms: 1 klik, 2-4 kliky, 0 / 5+ kliků (same pattern for dřepy)."""
    _, one, few, many = EXERCISES[normalize_exercise(exercise)]
    n = abs(int(n))
    if n == 1:
        return one
    if 2 <= n <= 4:
        return few
    return many


def reps_gen(exercise: str | None) -> str:
    """Genitive plural: 'kliků' / 'dřepů'."""
    return EXERCISES[normalize_exercise(exercise)][3]


def reps_acc(exercise: str | None) -> str:
    """Accusative plural: 'kliky' / 'dřepy'."""
    return EXERCISES[normalize_exercise(exercise)][2]
