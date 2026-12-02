"""Replay League: the dynasty offseason with traded picks and the taxi squad (replay_picks' live ownership during the
rookie draft, trades during it, the taxi squad across a rollover). Engine level, on two fake seasons."""
from collections import Counter
from dataclasses import replace

import pytest

import tests.replay_fakes as fakes
from services import (replay_draft, replay_game as rg, replay_offseason as off, replay_picks as picks,
                      replay_pick_odds, replay_picks_fit, replay_state as rs, replay_styles as st, replay_taxi,
                      replay_trades as rt)
from tests.test_replay_offseason import FIRST, SECOND, SEED, complete, rolled, small

S = SECOND.season


def seed_of(settings: rs.Settings, state: rs.State) -> int:
    return rs.season_seed(SEED, settings, state)


def data_of(state: rs.State, data=SECOND):
    return off.with_carried(data, state.carried)


def know_of(state: rs.State, settings: rs.Settings, data=SECOND):
    return rg.knowledge(state, settings, data_of(state, data), seed=seed_of(settings, state))


def user_id(state: rs.State) -> int:
    return rs.user_team(state).id


def order(settings: rs.Settings) -> list[int]:
    """Round one's original teams of the S rookie draft."""
    new, state = rolled(settings)
    return [team for round_, team in state.slots if round_ == 1]


def owners(state: rs.State, slots) -> list[int]:
    """The team making each pick of the running draft, as the engine reads it."""
    return [replay_draft.slot(state, n)[1] for n in range(1, len(slots) + 1)]


# ---------------- step 1: traded picks decide the rookie draft ----------------

def test_odd_ownership_drafts_through_for_the_user_and_the_cpus():
    """A CPU holds all of another CPU's picks and the user's round 2; the user holds a third CPU's rounds 1, 3 and 4:
    the user has two picks in rounds 1, 3 and 4 and none in round 2, one CPU has none, another two a round and
    three in round 2."""
    settings = small()
    first = order(settings)
    user = user_id(complete(settings))
    x, y, z = [team for team in first if team != user][:3]
    moves = ({picks.pick_id(S, r, x): y for r in (1, 2, 3, 4)} | {picks.pick_id(S, r, z): user for r in (1, 3, 4)}
             | {picks.pick_id(S, 2, user): y})
    done = complete(settings)
    for pid, team in moves.items():
        done = picks.transfer(done, pid, team)

    new, state = rolled(settings, state=done)
    slots = state.slots
    expected = [moves.get(picks.pick_id(S, round_, team), team) for round_, team in slots]
    assert owners(state, slots) == expected
    drafted = rg.auto_draft(state, new, data_of(state), seed_of(new, state))

    made = {pick.overall: pick.team_id for pick in drafted.picks}
    assert [made[n] for n in range(1, len(slots) + 1)] == expected
    by_team = Counter((pick.team_id, pick.round) for pick in drafted.picks)
    assert [by_team[(user, r)] for r in (1, 2, 3, 4)] == [2, 0, 2, 2]
    assert [by_team[(y, r)] for r in (1, 2, 3, 4)] == [2, 3, 2, 2] and not any(team == x for team, _ in by_team)
    assert by_team[(z, 2)] == 1 and not any(by_team[(z, r)] for r in (1, 3, 4))
    assert drafted.phase == "cutdown" and dict(drafted.pick_owners) == {}          # the S keys are gone


def test_owners_are_live_a_pick_traded_mid_draft_moves_the_clock():
    settings = small()
    done = complete(settings)
    new = off.next_settings(settings, S, None)
    begun = off.begin(done, new, SECOND.as_of(0), seed_of(new, done), old=FIRST)   # nobody has picked yet
    clock = rs.team(begun, replay_draft.on_the_clock(begun, new))
    user = user_id(begun)
    other = next(t.id for t in begun.teams if t.id not in (user, clock.id))
    first = picks.pick_id(S, 1, begun.slots[0][1])

    assert replay_draft.on_the_clock(picks.transfer(begun, first, user), new) == user
    assert replay_draft.on_the_clock(picks.transfer(begun, first, other), new) == other
    assert dict(begun.pick_owners) == dict(done.pick_owners)                        # kept across the rollover


def test_the_window_during_the_draft_is_its_unused_picks_then_the_next_two():
    settings = small()
    new, state = rolled(settings)                       # the CPUs have picked up to the user's first turn
    user, made = user_id(state), len(state.picks)
    owned = picks.owned(state, new, user)
    on_clock = picks.pick_id(S, *state.slots[made])

    assert picks.seasons(new, state) == range(S, S + 3) and picks.seasons(new) == range(S + 1, S + 4)
    assert owned[0] == on_clock and {picks.parse(pid).season for pid in owned} == {S, S + 1, S + 2}
    assert [pid for pid in owned if picks.parse(pid).season == S] == [
        picks.pick_id(S, round_, team) for round_, team in state.slots[made:] if team == user]
    if made:
        used = picks.pick_id(S, *state.slots[0])
        with pytest.raises(ValueError, match="made already"):
            picks.check(state, new, rs.team(state, state.slots[0][1]), (used,))
    with pytest.raises(ValueError, match="rookie drafts"):
        picks.check(state, new, rs.user_team(state), (picks.pick_id(S + 3, 1, user),))


def test_a_pick_of_the_running_draft_is_valued_and_labelled_at_its_exact_place():
    settings = small()
    new, state = rolled(settings)
    made = len(state.picks)
    places = range(made + 1, len(state.slots) + 1)
    ids = [picks.pick_id(S, *state.slots[n - 1]) for n in places]
    values = [picks.value(state, new, None, pid) for pid in ids]

    assert values == [round(replay_picks_fit.at(picks.curve(), n), 1) for n in places]
    assert values == sorted(values, reverse=True) and values[0] > values[-1]
    n = made + 1
    round_ = state.slots[n - 1][0]
    assert f"{S} pick {round_}.{n - (round_ - 1) * settings.teams:02d} (" in picks.label(state, ids[0])
    assert picks.label(state, picks.pick_id(S + 1, 1, user_id(state))).startswith(f"{S + 1} round 1 (")


# ---------------- step 2: trades during the rookie draft ----------------

def _accepted(state, new, know, user, deals):
    """The first (cpu, give, get) the CPU takes, as evaluate says."""
    for cpu, give, get in deals:
        if rt.evaluate(state, new, know, user, cpu, give, get).accepted:
            return cpu, give, get
    raise AssertionError("no CPU took any of the deals")


def test_the_user_trades_his_pick_on_the_clock_and_the_cpus_pick_on():
    settings = small()
    new, state = rolled(settings)
    data, know, user = data_of(state), know_of(state, new), user_id(state)
    made = len(state.picks)
    mine = picks.pick_id(S, *state.slots[made])
    later = [(n, picks.pick_id(S, *state.slots[n - 1])) for n in range(made + 2, len(state.slots) + 1)]
    deals = [(replay_draft.slot(state, n)[1], (mine,), (pid,)) for n, pid in later
             if replay_draft.slot(state, n)[1] != user]
    cpu, give, get = _accepted(state, new, know, user, deals)

    after, verdict, _ = rg.propose_trade(state, new, data, seed_of(new, state), cpu, give, get)

    assert verdict.accepted and verdict.your_drops == verdict.their_drops == ()
    assert after.picks[made].team_id == cpu                          # the CPU made the pick it got, at once
    assert picks.owner(after, get[0]) == user
    clock = replay_draft.on_the_clock(after, new)
    assert clock == user or after.phase != "draft"
    assert after.offers[-1].status == "accepted" and after.offers[-1].week == 0


def test_trading_for_the_pick_on_the_clock_puts_the_user_on_it():
    """Engine level: the CPU's pick on the clock changes hands, so the user is on the clock and the CPUs wait."""
    settings = small()
    done = complete(settings)
    new = off.next_settings(settings, S, None)
    begun = off.begin(done, new, SECOND.as_of(0), seed_of(new, done), old=FIRST)
    user = user_id(begun)
    cpu_first = next(n for n in range(1, len(begun.slots) + 1) if replay_draft.slot(begun, n)[1] != user)
    traded = begun
    for n in range(1, cpu_first + 1):                    # every pick up to the CPU's is the user's now
        traded = picks.transfer(traded, picks.pick_id(S, *begun.slots[n - 1]), user)

    assert replay_draft.on_the_clock(traded, new) == user
    ran = rg._cpus_pick(traded, new, data_of(traded), seed_of(new, traded))
    assert ran.picks == () and replay_draft.on_the_clock(ran, new) == user


def test_nobody_is_dropped_in_a_draft_trade_and_drops_are_refused():
    settings = small()
    new, state = rolled(settings)
    know, user = know_of(state, new), user_id(state)
    cpu = next(t for t in state.teams if not t.is_user)
    mine = picks.owned(state, new, user)[0]

    verdict = rt.evaluate(state, new, know, user, cpu.id, (mine,), cpu.roster[:3])
    with pytest.raises(ValueError, match="Nobody is dropped"):
        rt.evaluate(state, new, know, user, cpu.id, (mine,), cpu.roster[:1], (rs.user_team(state).roster[0],))

    assert verdict.your_drops == () and verdict.their_drops == ()       # rosters may run over until the cut-down


@pytest.mark.parametrize("phase, kind", [("draft", "keeper"), ("draft", "startup"), ("cutdown", "rookie"),
                                         ("keepers", "keeper"), ("complete", "rookie")])
def test_no_trades_outside_the_rookie_draft_in_the_offseason(phase, kind):
    settings = small()
    new, state = rolled(settings)
    shut = replace(state, phase=phase, draft_kind=kind)

    assert not rt.open_now(shut, new)
    with pytest.raises(ValueError, match="Trades are open"):
        rt.trading(shut, new)


def test_a_keeper_league_never_trades_in_its_draft():
    settings = small(mode="keeper")
    new, state = rolled(settings)
    drafting = rg.choose_keepers(state, new, SECOND, [], seed=seed_of(new, state))

    assert drafting.phase == "draft" and not rt.open_now(drafting, new)


def test_the_race_during_the_draft_is_last_seasons_finish():
    """A playoff team contends, the bottom half of the rest rebuilds (replay_outlook, no ages here), and last season's
    read carries into the new season until its race forms."""
    settings = small()
    new, state = rolled(settings)
    places = {row.team_id: row.place for row in state.history[-1].standings}
    out = max(places, key=places.get)
    made = next(team for team, place in places.items() if place <= new.playoff_teams)

    assert st.rebuilding(state, new, out) and not st.contending(state, new, out)
    assert st.contending(state, new, made) and not st.rebuilding(state, new, made)
    started = replace(state, phase="open", week=1)
    assert st.rebuilding(started, new, out) and st.contending(started, new, made)


def test_trades_during_the_draft_have_no_hindsight():
    settings = small()
    changed = fakes.future_changed(SECOND, after_week=1)      # week 1 projections and preseason tags are known
    new, state = rolled(settings)
    _, same = rolled(settings, data=changed)
    user = user_id(state)
    cpu = next(t for t in state.teams if not t.is_user)
    deal = (picks.owned(state, new, user)[:1], (cpu.roster[0], picks.owned(state, new, cpu.id)[0]))

    assert same == state
    assert (rt.evaluate(state, new, know_of(state, new), user, cpu.id, *deal, explain=True)
            == rt.evaluate(same, new, know_of(same, new, changed), user, cpu.id, *deal, explain=True))


# ---------------- step 3: the taxi squad across seasons ----------------

def _with_taxi(settings: rs.Settings) -> tuple[rs.State, dict[int, tuple[int, int]]]:
    """The complete first season with each team's first FIRST-season rookie (a sophomore in S: still eligible) and
    first FIRST-season sophomore (a third-year player in S: stale) moved to its taxi squad."""
    done, moved = complete(settings), {}
    for team in done.teams:
        young = next((pid for pid in team.roster if fakes.is_rookie(pid, FIRST.season)), None)
        old = next((pid for pid in team.roster if fakes.is_rookie(pid, FIRST.season - 1)), None)
        if young is None or old is None:
            continue
        done = rs.with_team(done, replace(team, roster=tuple(p for p in team.roster if p not in (young, old)),
                                          taxi=(young, old)))
        moved[team.id] = (young, old)
    return done, moved


def test_taxi_players_stay_over_a_rollover_and_everyones_stale_ones_come_up():
    """The user's too: nothing can be activated or dropped during the rookie draft, so a stale taxi player would
    shut him out of its trades with no way out."""
    settings = small(taxi=2)
    done, moved = _with_taxi(settings)
    new, state = rolled(settings, state=done)
    know = know_of(state, new)
    user = rs.user_team(state)

    assert user.id in moved and len(moved) >= 3
    for team in (t for t in state.teams if t.id in moved):
        young, old = moved[team.id]
        assert team.taxi == (young,) and old in team.roster
        assert not replay_taxi.blocked_reason(state, know, team.id)
    cpu = next(t for t in state.teams if not t.is_user)
    rt.evaluate(state, new, know, user.id, cpu.id, picks.owned(state, new, user.id)[:1],
                picks.owned(state, new, cpu.id)[:1])              # no "activate him first": the user can trade


def test_offers_still_pending_lapse_when_the_rookie_draft_ends_and_one_naming_a_pick_when_it_is_made():
    new, state = rolled(small())
    user, cpu = rs.user_team(state), next(t for t in state.teams if not t.is_user)
    next_up = picks.pick_id(new.season, *state.slots[len(state.picks)])      # the pick on the clock
    later = picks.pick_id(new.season + 1, 1, cpu.id)
    offers = (rs.Offer(901, 0, cpu.id, user.id, (next_up,), (user.roster[0],), "pending"),
              rs.Offer(902, 0, cpu.id, user.id, (later,), (user.roster[1],), "pending"),
              rs.Offer(903, 0, cpu.id, user.id, (later,), (user.roster[2],), "declined"))
    state = replace(state, offers=offers)
    data, seed = data_of(state), seed_of(new, state)

    one = rg.auto_pick(state, new, data, seed) if replay_draft.on_the_clock(state, new) == user.id else \
        replay_draft.run_cpu_picks(state, new, data.as_of(0), seed)
    done = rg.auto_draft(state, new, data, seed)

    assert {o.id: o.status for o in one.offers if o.id == 901} == {901: "expired"}      # its pick was made
    assert {o.id: o.status for o in done.offers} == {901: "expired", 902: "expired", 903: "declined"}


def test_a_pick_the_draft_ran_out_of_rookies_for_cannot_be_traded():
    new, state = rolled(small())
    last_round, team = state.slots[-1]
    short = replace(state, slots=state.slots[:-1])                # one rookie fewer than picks

    with pytest.raises(ValueError, match="ran out of rookies"):
        picks.check(short, new, rs.team(short, picks.slot_owner(state, last_round, team)),
                    (picks.pick_id(new.season, last_round, team),))


def test_a_pick_on_the_board_is_worth_no_more_than_the_rookie_it_can_still_become():
    new, state = rolled(small())
    know = know_of(state, new)
    board = [pid for team in state.teams for pid in picks.owned(state, new, team.id) if picks.draft_place(state, pid)]
    left = sorted((v.chart for pid, v in know.by_id.items()
                   if know.experience.get(pid) == 0 and pid not in rs.rostered(state)), reverse=True)

    curve, capped = picks.values(state, new, board), picks.values(state, new, board, know)

    assert board and all(capped[pid] <= curve[pid] for pid in board) and any(capped[pid] < curve[pid] for pid in board)
    for pid in board:
        ahead = picks.draft_place(state, pid) - len(state.picks)
        assert capped[pid] <= (left[ahead - 1] if ahead <= len(left) else 0.0) + 0.05


def test_a_cpu_does_not_pay_for_players_it_will_cut_right_after_the_draft():
    """Nobody is cut in a draft trade, but the cut-down follows: a throw-in below the CPU's cut line adds nothing."""
    new, state = rolled(small())
    know = know_of(state, new)
    user = rs.user_team(state)
    pick = tuple(picks.owned(state, new, user.id)[:1])
    scrubs = sorted(user.roster, key=lambda p: (know.by_id[p].chart, p))[:3]
    chart = lambda pid: (-know.by_id[pid].chart, pid)             # noqa: E731
    checked = 0
    for cpu in (t for t in state.teams if not t.is_user):
        asked = (min(cpu.roster, key=lambda p: (abs(know.by_id[p].chart - picks.value(state, new, know, pick[0])), p)),)
        after = [p for p in cpu.roster if p not in asked] + scrubs
        stays = [p for p in scrubs if p in sorted(after, key=chart)[:new.roster_size]]
        if len(stays) == len(scrubs):
            continue                                              # every throw-in would make this roster
        padded = rt.evaluate(state, new, know, user.id, cpu.id, (*pick, *scrubs), asked)
        kept_only = rt.evaluate(state, new, know, user.id, cpu.id, (*pick, *stays), asked)
        assert padded.score == pytest.approx(kept_only.score, abs=0.05), cpu.name      # the CPU's own score
        checked += 1
    assert checked


def test_cpus_stash_rookies_on_open_taxi_spots_before_cutting():
    settings = small(taxi=2)
    new, state = rolled(settings)
    drafted = rg.auto_draft(state, new, data_of(state), seed_of(new, state))
    know = know_of(drafted, new)

    cpus = [t for t in drafted.teams if not t.is_user]
    assert all(len(t.roster) == new.roster_size for t in cpus)
    assert sum(len(t.taxi) for t in cpus) == 2 * len(cpus)
    assert all(replay_taxi.eligible(know, pid) for t in cpus for pid in t.taxi)
    assert any(SECOND.experience[pid] == 0 for t in cpus for pid in t.taxi)


def test_the_user_cuts_down_with_the_taxi_squad_and_the_season_starts_once_he_fits():
    settings = small(taxi=2)
    new, state = rolled(settings)
    data = data_of(state)
    seed = seed_of(new, state)
    drafted = rg.auto_draft(state, new, data, seed)
    know = know_of(drafted, new)
    user = rs.user_team(drafted)
    rookies = [pid for pid in user.roster if replay_taxi.eligible(know, pid)]
    over = off.over_limit(drafted, new)
    assert drafted.phase == "cutdown" and over >= 2 and len(rookies) >= 2

    stashed = rg.taxi_place(drafted, new, data, rookies[0], seed=seed)
    assert off.over_limit(stashed, new) == over - 1 and stashed.phase == "cutdown"
    back = rg.taxi_activate(stashed, new, data, rookies[0], seed=seed)         # no open spot needed in the cut-down
    assert off.over_limit(back, new) == over and rookies[0] in rs.user_team(back).roster
    for pid in [p for p in rs.user_team(back).roster if p not in rookies][:over - 1]:
        back = rg.drop(back, new, data, pid, seed=seed)
    assert back.phase == "cutdown" and off.over_limit(back, new) == 1
    started = rg.taxi_place(back, new, data, rookies[1], seed=seed)
    assert (started.phase, started.week) == ("open", 1) and rookies[1] in rs.user_team(started).taxi


def test_a_cpu_with_a_stale_taxi_player_declines_with_the_taxi_reason():
    settings = small(taxi=2)
    new, state = rolled(settings)
    know, user = know_of(state, new), user_id(state)
    cpu = next(t for t in state.teams if not t.is_user)
    stale = next(pid for pid in cpu.roster if not replay_taxi.eligible(know, pid))
    blocked = rs.with_team(state, replace(cpu, roster=tuple(p for p in cpu.roster if p != stale), taxi=(stale,)))

    verdict = rt.evaluate(blocked, new, know, user, cpu.id, picks.owned(blocked, new, user)[:1],
                          picks.owned(blocked, new, cpu.id)[-1:], explain=True)

    assert not verdict.accepted and verdict.decline == "decline_rule_taxi"


def test_during_the_draft_next_years_pick_loses_a_year_and_is_worth_less_than_this_drafts_average_pick():
    settings = small()
    new, state = rolled(settings)
    user = user_id(state)

    next_first = picks.value(state, new, None, picks.pick_id(S + 1, 1, user))
    after = picks.value(state, new, None, picks.pick_id(S + 2, 1, user))

    odds = replay_pick_odds.slot_odds(state, new, None)[user]
    even = (1 / new.teams,) * new.teams
    assert next_first == round(picks._expected(odds, 1, new.teams) * picks.YEAR_DISCOUNT, 1)
    assert after == round(picks._expected(even, 1, new.teams) * picks.YEAR_DISCOUNT ** 2, 1)
    this_round = [replay_picks_fit.at(picks.curve(), n) for n in range(1, new.teams + 1)]
    assert next_first < sum(this_round) / len(this_round)       # a first of average place in the draft running now
