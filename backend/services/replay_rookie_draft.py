"""Replay League: a dynasty league's yearly rookie draft (its order and the cut-down after it: replay_offseason).

The pool is every unrostered player in his first NFL season, `SeasonData.experience` 0: a preseason fact, so the
draft knows nothing a real one would not. It is ranked by the season's rookie-draft ADP, then the redraft ADP,
then the week-1 projection. A CPU takes the best rookie by that rank, as it drafts a startup: the rank plus
Normal(0, sigma x its chaos) noise, times its lean for the position; no roster-construction rules (rosters may run
over the limit until the cut-down). Imports only the state and the pool: replay_draft dispatches to it.
"""
from services import replay_state as rs
from services.replay_pool import PoolPlayer, SeasonData
from services.replay_state import Settings, State

SIGMA_BASE, SIGMA_PER_PICK = 2.0, 0.11   # a rookie's draft-slot spread: the startup draft's rule (replay_draft)
MIN_DRAW = 0.5
WINDOW = 3                              # rounds of the best rookies left a CPU looks at


def rookie_pool(state: State, known: SeasonData) -> list[PoolPlayer]:
    """Unrostered rookies (`known.experience` 0), best first: by rookie ADP, then ADP, then week-1 projection."""
    taken = rs.rostered(state)

    def key(player: PoolPlayer) -> tuple:
        rookie = known.rookie_adp.get(player.player_id)
        return (rookie is None, rookie or 0.0, player.adp is None, player.adp or 0.0,
                -known.projection(player.player_id, 1), player.player_id)
    return sorted((p for p in known.players.values()
                   if known.experience.get(p.player_id) == 0 and p.player_id not in taken), key=key)


def is_rookie(known: SeasonData, player_id: int) -> bool:
    return known.experience.get(player_id) == 0


def cpu_pick(state: State, settings: Settings, known: SeasonData, seed: int, team: rs.Team, overall: int) -> int:
    """The rookie `team` takes at pick `overall` (the user's team: no noise, no lean)."""
    pool = rookie_pool(state, known)
    if not pool:
        raise ValueError("No rookie is left to draft.")
    window = pool[:WINDOW * settings.teams]
    chaos = 0.0 if team.is_user else team.chaos * rs.DRAFT_CHAOS_SCALE[settings.difficulty]
    noise = rs.rng(seed, "rookie draft", settings.season, overall).standard_normal(len(window))

    def score(index: int) -> float:
        player = window[index]
        # His place in the draft, for listed and unlisted rookies alike (the pool is in rookie-ADP order, the
        # unlisted after): a listed rookie's fixed ADP beside an unlisted one's shrinking place in the pool had
        # CPUs pass over listed rookies once half the list was gone.
        rank = float(overall + index)
        draw = max(MIN_DRAW, rank + float(noise[index]) * (SIGMA_BASE + SIGMA_PER_PICK * rank) * chaos)
        return draw * team.lean.get(player.position, 1.0)
    return window[min(range(len(window)), key=lambda i: (score(i), i))].player_id
