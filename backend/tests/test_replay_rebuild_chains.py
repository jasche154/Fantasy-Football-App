"""Replay League: no buying from one dynasty CPU and selling to another for a profit the outlooks created.

A rebuilder (CPU 9) marks its old players down and picks up, a contender (CPU 2) the reverse (replay_styles.AGE_CAP,
PICK_LEAN; replay_trade_value.REBUILD_LOSS_WEIGHT). Two chains, every user payment a package of his players with or
without one of his picks as small change, every return likewise from the buying CPU:
- veteran: the user buys one of the rebuilder's old players as cheaply as the rebuilder takes, then sells him to the
  contender as dearly as the contender pays;
- pick: the user buys the contender's next first or second as cheaply as it takes, then sells it to the rebuilder.
The gain is (most he gets) / (least he pays) - 1. Two different CPUs already leave the user ahead before any outlook
(their rosters, needs and lineups differ: +18% on a veteran here); the outlooks must add nothing past one CPU's
round-trip ceiling (test_replay_styles.TRIP_CEILING) on top of that, plus OUTLOOK_ADDS: what brokering between a
contender and a rebuilder is allowed to pay. Measured at the shipped caps with picks priced over the slots they may
fall in (replay_pick_odds: an even first is worth 194, not the old mid-round 134): the veteran chain adds at most
0.7 points (shark to contender, 17.6% -> 18.3%); the pick chain adds 9.7 points for most pairs (0.3% -> 10.0%) and
11.7 at most (shark to contender, 11.5% -> 23.2%). The earlier "+0.4% at most" was an accident of the old price
level: no package the test tries crossed an accept line. The pick chain is the feature itself (a contender sells
its picks a little cheap, a rebuilder pays its veterans for them at half the lineup loss, REBUILD_LOSS_WEIGHT), and
no single cap brings it under 2%: only all three outlook terms off does. So the allowance is the measured level
with a little room, a guard against the next change making it worse. 0.06 on the age cap already added +9.6% to a
contender-to-contender veteran chain, so the caps sit at 0.02. (The levels in this paragraph are the earlier
curve's; the next one has today's.)

Re-measured in December 2026 on the rookie pick curve refitted without the rookies a thin startup list leaves out
(replay_picks_fit: 1.02 from 307 to 355, an even first worth more): the gains move in steps, by which package crosses
an accept line, and other pairs stepped up to the level the highest chain already had. Pick chain: 23.1% for most
pairs (14.5% without outlooks, 23.1% contender to contender either way), the most added 15.9 points (balanced to
shark, 7.2% -> 23.1%). Veteran chain: 20.9% at most, under the 22.2% it reaches without any outlook, the most added
6.4 points (shark to contender, 14.5% -> 20.9%). Halving PICK_LEAN takes the veteran pair back to 14.4% but leaves
every pick chain at 23.1%, and the top of neither chain moves, so the caps stay and the allowances are the measured
level again; MOST is the new guard: no outlook chain may pass what the best chain gains (it was 23.2% before the
refit).
"""
import itertools
from dataclasses import replace

import pytest

from services import (replay_dynasty_age, replay_outlook as ro, replay_personas as rp, replay_picks as picks,
                      replay_state as rs, replay_styles as st, replay_trade_value as tv, replay_trades as rt)
from services.replay_pool import SKILL
from tests.test_replay_styles import TRIP_CEILING
from tests.test_replay_trades import NEEDS_RB, RICH, SETTINGS, USER, league, with_persona

DYNASTY = replace(SETTINGS, mode="dynasty")
REBUILDER, CONTENDER = NEEDS_RB, RICH
SLACK = 0.005                   # rounding of chart sums
OUTLOOK_ADDS = {"veteran": 0.07, "pick": 0.165}   # points the outlooks may add to a chain (measured: 0.064, 0.159)
MOST = {"veteran": 0.225, "pick": 0.235}          # the most any chain may gain (measured: 0.209 / 0.222 without, 0.231)


@pytest.fixture(autouse=True)
def outlooks(monkeypatch):
    monkeypatch.setattr(ro, "outlooks", lambda state, settings, know=None: {
        team.id: {REBUILDER: ro.REBUILD, CONTENDER: ro.CONTEND}.get(team.id, ro.HOLD) for team in state.teams})
    monkeypatch.setattr(replay_dynasty_age, "multiplier", lambda position, age: 0.6 if age >= 30 else 1.3)


def _skill(state, know, team_id: int) -> list[int]:
    return sorted((p for p in rs.team(state, team_id).roster if know.by_id[p].position in SKILL),
                  key=lambda p: -know.by_id[p].chart)


def _worth(state, know, ids) -> float:
    return sum(know.by_id[p].chart if p >= 0 else picks.value(state, DYNASTY, know, p) for p in ids)


def _accepted(state, know, to_team: int, give, get) -> bool:
    """Does the CPU take the user's proposal (his worst players dropped when he needs the room)?"""
    extra = sum(p >= 0 for p in get) - sum(p >= 0 for p in give)
    user = rs.user_team(state)
    worst = sorted((p for p in user.roster if p not in give and know.by_id[p].position in SKILL),
                   key=lambda p: know.by_id[p].chart)
    drops = tuple(worst[:max(0, extra - (DYNASTY.roster_size - len(user.roster)))])
    try:
        return rt.evaluate(state, DYNASTY, know, USER, to_team, give, get, drops).accepted
    except ValueError:
        return False


def _payments(state, know, team_id: int, value: float, small_change) -> list[tuple[int, ...]]:
    players = [p for p in _skill(state, know, team_id) if know.by_id[p].chart <= 1.3 * value][:5]
    base = [(), *((p,) for p in players), *itertools.combinations(players, 2)]
    return [b + c for b in base for c in [(), *((q,) for q in small_change)]
            if b + c and 0.6 * value <= _worth(state, know, b + c) <= 1.4 * value]


def _chain(state, know, item: int, seller: int, buyer: int) -> float | None:
    value = _worth(state, know, (item,))
    mine = [q for q in picks.owned(state, DYNASTY, USER) if q != item]
    paid = [_worth(state, know, g) for g in _payments(state, know, USER, value, mine)
            if _accepted(state, know, seller, g, (item,))]
    if not paid:
        return None
    if item >= 0:
        user = rs.user_team(state)
        kept = sorted(user.roster, key=lambda p: (know.by_id[p].position in SKILL, know.by_id[p].chart))[1:]
        held = replace(rs.team(state, seller), roster=tuple(p for p in rs.team(state, seller).roster if p != item))
        moved = rs.with_team(rs.with_team(state, held), replace(user, roster=(*kept, item)))
    else:
        moved = picks.transfer(state, item, USER)
    theirs = [q for q in picks.owned(moved, DYNASTY, buyer) if q != item]
    got = [_worth(moved, know, h) for h in _payments(moved, know, buyer, value, theirs)
           if _accepted(moved, know, buyer, (item,), h)]
    return max(got) / min(paid) - 1 if got else None


def _worst(seller_persona: str, buyer_persona: str, kind: str) -> float | None:
    state, know = league(settings=DYNASTY)
    know = replace(know, age=dict.fromkeys(know.by_id, 33))
    state = with_persona(with_persona(state, REBUILDER, seller_persona), CONTENDER, buyer_persona)
    if kind == "veteran":
        found = [_chain(state, know, x, REBUILDER, CONTENDER) for x in _skill(state, know, REBUILDER)[:4]]
    else:
        found = [_chain(state, know, picks.pick_id(DYNASTY.season + 1, r, CONTENDER), CONTENDER, REBUILDER) for r in (1, 2)]
    found = [gain for gain in found if gain is not None]
    return max(found) if found else None


PAIRS = sorted({*((p, "contender") for p in rp.PERSONAS), *(("balanced", p) for p in rp.PERSONAS)})


@pytest.mark.parametrize("kind", ["veteran", "pick"])
@pytest.mark.parametrize(("seller", "buyer"), PAIRS)
def test_a_two_cpu_chain_gains_no_more_than_one_cpus_ceiling_over_the_old_rules(seller, buyer, kind, monkeypatch):
    """The rebuilder's persona against the most generous buyer (a contender), and each buyer against a balanced one."""
    new = _worst(seller, buyer, kind)
    monkeypatch.setattr(st, "AGE_CAP", 0.0)
    monkeypatch.setattr(st, "PICK_LEAN", 0.0)
    monkeypatch.setattr(tv, "REBUILD_LOSS_WEIGHT", tv.LINEUP_LOSS_WEIGHT)
    old = _worst(seller, buyer, kind)

    assert new is not None and old is not None
    ceiling = max(TRIP_CEILING[seller], TRIP_CEILING[buyer])
    assert new <= max(old, ceiling) + OUTLOOK_ADDS[kind] + SLACK, (seller, buyer, kind, old, new)
    assert new <= MOST[kind], (seller, buyer, kind, new)
