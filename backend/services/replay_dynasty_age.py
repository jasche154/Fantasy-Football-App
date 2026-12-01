"""Replay League: what a player's age is worth to a dynasty league.

`multiplier(position, age)` is how much more (above 1) or less (below 1) the dynasty market pays for a player of
that age at that position than a one-season league does: young players carry years of value, old ones are near the
end. Dynasty values (services/replay_dynasty.py) and rebuilding CPUs (services/replay_styles.py) read it.
"""


def multiplier(position: str, age: int | None) -> float:
    """The age multiple on a one-season value. Placeholder: 1.0 until the curve is fitted; unknown age is 1.0."""
    return 1.0
