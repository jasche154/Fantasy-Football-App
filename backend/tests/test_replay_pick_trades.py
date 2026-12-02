"""Replay League: trading rookie draft picks in a dynasty league (services/replay_trades.py, replay_trade_value.py,
replay_trade_ai.py, replay_counter.py, replay_chat_offers.py, replay_views_league.py, the trade routes).

Leagues are test_replay_trades' (fakes.drafted_state() on its plain chart, the user is team 1) with mode "dynasty".
"""
import re
from dataclasses import replace

import pytest

from services import (
    replay_chat, replay_counter, replay_game as rg, replay_personas as rp, replay_picks as picks,
    replay_rebuild, replay_state as rs, replay_styles as st, replay_trade_ai as ai, replay_trades as rt, replay_views as views,
    replay_views_league as league_views,
)
from services.replay_pool import SKILL
from tests import replay_fakes as fakes
from tests.test_replay_styles import TRIP_CEILING, _adds_up, _setup, results
from tests.test_replay_trades import (
    NEEDS_RB, RB14, RICH, SCRUB, SCRUB2, SETTINGS, TE7, USER, league, with_persona,
)

DYNASTY = replace(SETTINGS, mode="dynasty")
NEXT = DYNASTY.season + 1
CPU = NEEDS_RB


def mine(round_: int = 1, season: int = NEXT) -> int:
    return picks.pick_id(season, round_, USER)


def theirs(round_: int = 1, team: int = CPU, season: int = NEXT) -> int:
    return picks.pick_id(season, round_, team)


def dynasty_league(**kwargs):
    state, know = league(settings=DYNASTY, **kwargs)
    return with_persona(state, CPU, "balanced"), know


def value(state, pick: int, know) -> float:
    """The pick's price as the trade screen gives it: with the week's Knowledge (each team's projected strength)."""
    return picks.value(state, DYNASTY, know, pick)


# ---------------- evaluate ----------------

def test_a_pick_is_its_value_on_the_side_that_gets_it_and_nothing_else():
    state, know = dynasty_league()

    plain = rt.evaluate(state, DYNASTY, know, USER, CPU, (RB14,), (TE7,))
    sweetened = rt.evaluate(state, DYNASTY, know, USER, CPU, (RB14, mine(2)), (TE7,))

    assert sweetened.value_give == pytest.approx(plain.value_give + value(state, mine(2), know))
    assert sweetened.give_values == (*plain.give_values, (mine(2), value(state, mine(2), know)))
    assert sweetened.score == pytest.approx(plain.score + value(state, mine(2), know), abs=0.05)
    assert (sweetened.your_gain, sweetened.their_gain, sweetened.their_drops) == (plain.your_gain, plain.their_gain,
                                                                                  plain.their_drops)


def test_a_cpu_pick_the_user_gets_counts_for_him_and_against_the_cpu():
    state, know = dynasty_league()

    plain = rt.evaluate(state, DYNASTY, know, USER, CPU, (RB14,), (TE7,))
    asked = rt.evaluate(state, DYNASTY, know, USER, CPU, (RB14,), (TE7, theirs(3)))

    assert asked.value_get == pytest.approx(plain.value_get + value(state, theirs(3), know))
    assert asked.get_values[-1] == (theirs(3), value(state, theirs(3), know)) and asked.score < plain.score


def test_picks_for_picks_and_a_pick_for_a_player_are_trades():
    state, know = dynasty_league()

    swap = rt.evaluate(state, DYNASTY, know, USER, CPU, (mine(1),), (theirs(2), theirs(3)))
    for_player = rt.evaluate(state, DYNASTY, know, USER, CPU, (mine(1),), (TE7,), (SCRUB,))

    assert swap.your_drops == () and swap.value_give == value(state, mine(1), know)
    assert for_player.your_drops == (SCRUB,)       # a pick takes no roster spot: the player arriving needs one


@pytest.mark.parametrize("give, get, settings, message", [
    ((mine(1),), (TE7,), SETTINGS, "dynasty leagues only"),
    ((RB14,), (theirs(1),), fakes.fake_settings(mode="keeper"), "dynasty leagues only"),
    ((theirs(1),), (TE7,), DYNASTY, "doesn't own"),
    ((RB14,), (mine(1),), DYNASTY, "doesn't own"),
    ((RB14, mine(1, NEXT + 3)), (TE7,), DYNASTY, "rookie drafts can be traded"),
    ((RB14, picks.pick_id(NEXT, 5, USER)), (TE7,), DYNASTY, "no such pick"),
    ((mine(1), mine(1)), (TE7,), DYNASTY, "more than once"),
])
def test_a_pick_the_team_cannot_trade_is_refused(give, get, settings, message):
    state, know = dynasty_league()

    with pytest.raises(ValueError, match=message):
        rt.evaluate(state, settings, know, USER, CPU, give, get, (SCRUB,))


def test_a_value_decline_with_picks_adds_up_to_the_shortfall():
    state, know = dynasty_league()

    verdict = rt.evaluate(state, DYNASTY, know, USER, CPU, (mine(3),), (TE7, theirs(1)), (SCRUB,))

    sentence = next(r for r in verdict.reasons if r.startswith(rt.VALUE_REASONS))
    total, left = _adds_up(sentence)
    assert not verdict.accepted and abs(total - left) <= 2, sentence


def test_a_cpu_asked_only_for_picks_says_no_without_naming_a_player():
    state, know = dynasty_league()

    verdict = rt.evaluate(state, DYNASTY, know, USER, CPU, (mine(4),), (theirs(1),), explain=True)

    assert not verdict.accepted and verdict.decline in ("decline_value", "decline_close")
    assert verdict.decline_player is None


# ---------------- carrying a deal out ----------------

def test_a_done_deal_moves_the_picks_and_logs_them_by_label():
    state, know = dynasty_league()
    label = picks.label(state, theirs(3))

    done, verdict = rt.propose(state, DYNASTY, know, CPU, (RB14, mine(2)), (TE7, theirs(3)))

    assert verdict.accepted
    assert picks.owner(done, mine(2)) == CPU and picks.owner(done, theirs(3)) == USER
    assert mine(2) in picks.owned(done, DYNASTY, CPU) and theirs(3) in picks.owned(done, DYNASTY, USER)
    event = done.events[0]
    assert label in event.text and picks.label(state, mine(2)) in event.text
    assert event.player_ids == (RB14, TE7) and set(done.traded) == {RB14, TE7}
    assert done.offers[-1].give == (RB14, mine(2)) and done.offers[-1].status == "accepted"


def test_a_pick_that_moved_expires_every_other_pending_offer_naming_it():
    state, know = dynasty_league()
    waiting = rt.record_offer(state, RICH, USER, (rs.team(state, RICH).roster[0],), (mine(2),), "pending")

    done, verdict = rt.propose(waiting, DYNASTY, know, CPU, (RB14, mine(2)), (TE7,))

    assert verdict.accepted and done.offers[0].status == "expired"


def test_a_pick_traded_away_can_be_traded_back_at_once():
    """A pick has no re-trade lock: it is a draft right, not a player who could be flipped for his week."""
    state, know = dynasty_league()
    done, _ = rt.propose(state, DYNASTY, know, CPU, (RB14, mine(2)), (TE7,))

    back = rt.evaluate(done, DYNASTY, know, USER, CPU, (SCRUB2,), (mine(2),))

    assert not any("Traded in the last" in reason for reason in back.reasons)


def test_a_state_with_traded_picks_and_pick_offers_round_trips():
    state, know = dynasty_league()
    done, _ = rt.propose(state, DYNASTY, know, CPU, (RB14, mine(2)), (TE7, theirs(3)))

    assert rs.state_from_json(rs.to_json(done)) == done


def test_accepting_a_cpu_offer_with_picks_moves_them():
    state, know = dynasty_league()
    offered = rt.record_offer(state, CPU, USER, (TE7, theirs(4)), (RB14,), "pending", kind="want")

    done = rt.respond(offered, DYNASTY, know, offered.offers[-1].id, accept=True)

    assert picks.owner(done, theirs(4)) == USER and done.offers[-1].status == "accepted"


# ---------------- pricing styles ----------------

def test_a_contender_in_a_playoff_spot_prices_picks_low_and_one_out_of_it_high():
    state, know = dynasty_league()
    know = replace(know, age={})                         # the record alone: a young roster would hold, not rebuild
    contender = with_persona(state, CPU, "contender")
    winning, losing = results(contender, CPU, [True] * 3), results(contender, CPU, [False] * 9)

    up = st.mind_for(winning, DYNASTY, know, rs.team(winning, CPU))
    down = st.mind_for(losing, DYNASTY, know, rs.team(losing, CPU))

    assert up.contending and st.pick_price(up, 100.0) == pytest.approx(100.0 * (1 - st.CONTEND_BENCH))
    assert down.rebuilding and st.pick_price(down, 100.0) == pytest.approx(100.0 * (1 + st.CONTEND_START))
    assert st.pick_price(st.mind_for(state, DYNASTY, know, rs.team(state, CPU)), 100.0) == 100.0   # balanced


# ---------------- the CPUs' own deals ----------------

def test_a_sweetener_is_the_pick_closest_to_the_gap_and_only_one_that_narrows_it():
    menu = [(10.0, -3), (40.0, -2), (130.0, -1)]

    assert ai._sweetener(menu, 35.0) == (40.0, -2) and ai._sweetener(menu, 100.0) == (130.0, -1)
    assert ai._sweetener(menu, 4.0) is None and ai._sweetener([], 50.0) is None and ai._sweetener(menu, -5.0) is None


def test_a_cpu_reaches_for_a_pick_only_in_its_pick_weeks_and_as_the_race_says(monkeypatch):
    """Contenders pay with picks and rebuilders ask for them (the user's included); nobody before the race forms."""
    state, know = dynasty_league()
    cpu, other, user = rs.team(state, CPU), rs.team(state, 2), rs.user_team(state)
    race = {"spot": set(), "out": set()}
    monkeypatch.setattr(ai.replay_styles, "in_spot", lambda state, settings, team, know=None: team in race["spot"])
    monkeypatch.setattr(ai.replay_styles, "rebuilding", lambda state, settings, team, know=None: team in race["out"])

    assert not ai._pays_in_picks(state, DYNASTY, know, cpu, other) and not ai._pays_in_picks(state, DYNASTY, know, user, cpu)
    race.update(spot={cpu.id}, out={other.id})
    assert ai._pays_in_picks(state, DYNASTY, know, cpu, other) and ai._pays_in_picks(state, DYNASTY, know, cpu, user)
    assert not ai._pays_in_picks(state, DYNASTY, know, other, cpu)      # a rebuilder keeps his picks
    assert ai._pays_in_picks(state, DYNASTY, know, user, other) and not ai._pays_in_picks(state, DYNASTY, know, user, cpu)
    weeks = [ai._dealing_picks(replace(state, week=week), cpu) for week in range(1, 201)]
    assert 0.3 < sum(weeks) / len(weeks) < 0.5 and weeks == [
        ai._dealing_picks(replace(state, week=week), cpu) for week in range(1, 201)]     # seeded: the same again


def test_cpu_built_deals_carry_at_most_one_pick_and_only_in_a_dynasty_league(monkeypatch):
    monkeypatch.setattr(ai, "_dealing_picks", lambda state, cpu: True)       # a pick week, both sides in the right race
    monkeypatch.setattr(ai, "_pays_in_picks", lambda state, settings, know, team, other: True)
    state, know = dynasty_league()
    sender, receiver = rs.team(state, 2), rs.team(state, CPU)

    found = ai._candidates(state, DYNASTY, know, sender, receiver)
    plain = ai._candidates(state, SETTINGS, know, sender, receiver)

    with_picks = [deal for deal in found if picks.split((*deal[0], *deal[1]))[1]]
    assert with_picks and all(len(picks.split((*give, *get))[1]) == 1 for give, get in with_picks)
    assert [deal for deal in found if deal not in with_picks] == plain


def _season_offers(seed: int, weeks: int = 5) -> list[rs.Offer]:
    data, state = fakes.fake_season(), fakes.drafted_state(DYNASTY)
    for _ in range(weeks):
        state = rg.advance(state, DYNASTY, data, seed, "play")
        state = rg.advance(state, DYNASTY, data, seed, "wednesday")
    return list(state.offers)


def test_cpus_put_picks_in_some_of_their_deals_and_offers():
    offers = [offer for seed in (3, 7, 8) for offer in _season_offers(seed)]
    carried = [offer for offer in offers if picks.split((*offer.give, *offer.get))[1]]

    assert carried and len(carried) < len(offers)
    # one pick in a deal the trade AI builds; a rebuilder's veteran sale pays up to replay_rebuild.MAX_PICKS
    assert all(len(picks.split((*o.give, *o.get))[1]) <= replay_rebuild.MAX_PICKS for o in carried)


# ---------------- no pumping value out of a CPU ----------------

def _verdict(state, know, give, get, drops=()):
    try:
        return rt.evaluate(state, DYNASTY, know, USER, CPU, give, get, drops)
    except ValueError:
        return None


def _skill(state, know, team_id: int, count: int) -> list[int]:
    return sorted((p for p in rs.team(state, team_id).roster if know.by_id[p].position in SKILL),
                  key=lambda p: -know.by_id[p].chart)[:count]


def _packages(ids: list[int]) -> list[tuple[int, ...]]:
    return [(p,) for p in ids] + [(a, b) for n, a in enumerate(ids[:4]) for b in ids[n + 1:4]]


def _chart(know, ids) -> float:
    return sum(know.by_id[p].chart for p in ids)


@pytest.mark.parametrize("persona", [*rp.PERSONAS, "rebuilding"])
def test_selling_a_pick_and_buying_it_back_never_leaves_the_user_ahead(persona):
    """The user sells his first for 1 or 2 of the CPU's players worth no more than it (dropping his worst), then buys
    the pick back with some of them: what he keeps on top of the pick is never more than the style's ceiling of it."""
    style = "contender" if persona == "rebuilding" else persona
    state, know = _setup(style, _skill(league()[0], league()[1], USER, 1)[0])
    if persona == "rebuilding":
        state = results(state, CPU, [False] * 9)          # out of the race (replay_outlook)
    worst = sorted((p for p in rs.user_team(state).roster if know.by_id[p].position in SKILL),
                   key=lambda p: know.by_id[p].chart)
    trips = 0
    for pick in (mine(1), mine(1, NEXT + 1)):
        start = value(state, pick, know)
        cheaper = [p for p in _skill(state, know, CPU, 15) if know.by_id[p].chart <= start][:6]
        for get in _packages(cheaper):
            sold = _verdict(state, know, (pick,), get, tuple(worst[:len(get)]))
            if sold is None or not sold.accepted:
                continue
            swapped = replace(rt._apply(state, DYNASTY, know, USER, CPU, (pick,), get, sold), traded={})
            # with what he received or with any of his own best players: whatever he pays, he keeps `get` less that
            # and the players he cut to make room, and his pick at its price once he holds it again (it follows his
            # team's strength: cutting players makes his own first dearer, a gain only on paper)
            own = [p for p in _skill(swapped, know, USER, 6) if p not in get]
            backs = [(b, found) for b in (*_packages(list(get)), *((p,) for p in own))
                     if (found := _verdict(swapped, know, b, (pick,))) and found.accepted]
            cut = _chart(know, sold.your_drops)
            kept = max((_chart(know, get) - _chart(know, b) - cut - start + value(
                rt._apply(swapped, DYNASTY, know, USER, CPU, b, (pick,), found), pick, know) for b, found in backs),
                default=None)
            if kept is not None:
                assert kept <= TRIP_CEILING[style] * start + 0.5, (persona, pick, get, backs)
            trips += 1
    assert trips, persona


@pytest.mark.parametrize("persona", [*rp.PERSONAS, "rebuilding"])
def test_buying_a_pick_and_selling_it_back_never_leaves_the_user_ahead(persona):
    """The user buys the CPU's first with 1 or 2 of his players, then sells it back for the best 1 or 2 of the CPU's
    players it takes: he never ends more than the style's ceiling above what he paid."""
    style = "contender" if persona == "rebuilding" else persona
    state, know = _setup(style, _skill(league()[0], league()[1], USER, 1)[0])
    if persona == "rebuilding":
        state = results(state, CPU, [False] * 9)          # out of the race (replay_outlook)
    pick, trips = theirs(1), 0
    for give in _packages(_skill(state, know, USER, 6)):
        bought = _verdict(state, know, give, (pick,))
        if bought is None or not bought.accepted:
            continue
        swapped = replace(rt._apply(state, DYNASTY, know, USER, CPU, give, (pick,), bought), traded={})
        roster = rs.user_team(swapped).roster
        spare = sorted((p for p in roster if know.by_id[p].position in SKILL), key=lambda p: know.by_id[p].chart)
        ends = [_chart(know, b) for b in _packages(_skill(swapped, know, CPU, 5))
                if (found := _verdict(swapped, know, (pick,), b, tuple(spare[:max(0, len(roster) + len(b) - DYNASTY.roster_size)])))
                and found.accepted]
        start = _chart(know, give)
        assert max(ends, default=start) - start <= TRIP_CEILING[style] * start + 0.5, (persona, give, ends)
        trips += 1
    assert trips, persona


def test_a_decline_is_explained_when_the_cpu_would_send_only_a_pick():
    """A side that sends no player has nobody to name in a lineup decline (it used to raise: max() of nothing)."""
    state, know = dynasty_league()
    mine = [p for p in rs.user_team(state).roster if know.by_id[p].position in SKILL]
    deals = [(team.id, (a, b)) for team in state.teams if not team.is_user
             for n, a in enumerate(mine) for b in mine[n + 1:]]

    verdicts = [rt.evaluate(state, DYNASTY, know, USER, cpu, give, (picks.pick_id(NEXT, 1, cpu),), explain=True)
                for cpu, give in deals]

    declined = [v for v in verdicts if not v.accepted]
    assert declined and all(v.decline for v in declined)
    assert {v.decline for v in declined} <= set(rt.DECLINE_KINDS)       # explained, each one: none raised


# ---------------- counters and chat ----------------

def test_a_counter_to_a_declined_deal_with_picks_never_looks_a_pick_up_as_a_player(monkeypatch):
    state, know = dynasty_league()
    state = with_persona(state, CPU, "dealer")
    monkeypatch.setattr(rp, "counter_rate", lambda persona: 1.0)
    declined, verdict = rt.propose(state, DYNASTY, know, CPU, (mine(4),), (TE7, theirs(1)), (SCRUB,))
    assert not verdict.accepted

    countered = replay_counter.counter_offer(declined, DYNASTY, know, declined.offers[-1], seed=1, user_drops=(SCRUB,))

    for offer in countered.offers[len(declined.offers):]:
        assert offer.kind == "counter" and rt.accept_verdict(countered, DYNASTY, know, offer, (SCRUB,)).accepted


def test_an_offer_asking_only_for_picks_gets_a_line_naming_the_pick():
    state, know = dynasty_league()
    offered = rt.record_offer(state, CPU, USER, (TE7,), (mine(1),), "pending", kind="want")

    labelled = replay_chat.label_offers(offered, know, 1, fakes.fake_season().as_of(1), DYNASTY)

    text = labelled.offers[-1].message
    assert text and "{" not in text and labelled.chat[-1].player_ids == ()


def test_a_decline_reply_about_a_pick_names_the_pick():
    state, know = dynasty_league()
    declined, verdict = rt.propose(state, DYNASTY, know, CPU, (mine(4),), (theirs(1),))

    replied = replay_chat.decline_reply(declined, know, 1, declined.offers[-1].id, verdict)

    text = replied.offers[-1].reply
    assert text and "{" not in text and not re.search(r"for \.|for $", text)


# ---------------- views ----------------

def _game(state):
    return views.Game(1, "Dynasty", DYNASTY, state, fakes.fake_season(), "2026-01-01T00:00:00", 7)


def test_the_trade_screen_lists_every_teams_picks_and_offers_show_picks_beside_players():
    state, know = dynasty_league()
    done, _ = rt.propose(state, DYNASTY, know, CPU, (RB14, mine(2)), (TE7, theirs(3)))
    waiting = rt.record_offer(done, CPU, USER, (theirs(1),), (mine(1),), "pending", kind="want")

    screen = league_views.trades(_game(waiting))

    assert len(screen["picks"]) == len(state.teams) * picks.TRADEABLE_YEARS * DYNASTY.rookie_rounds
    ref = next(p for p in screen["picks"] if p["id"] == theirs(3))
    assert set(ref) == {"id", "season", "round", "original_team", "owner", "label", "value"}
    assert (ref["season"], ref["round"], ref["original_team"]["team_id"], ref["owner"]["team_id"]) == (NEXT, 3, CPU, USER)
    assert ref["label"] == f"{NEXT} round 3 (via CPU 9)" and ref["value"] == value(waiting, theirs(3), _game(waiting).know)
    traded = screen["results"][0]
    assert [p["id"] for p in traded["give"]] == [RB14] and [p["id"] for p in traded["give_picks"]] == [mine(2)]
    assert [p["id"] for p in traded["get_picks"]] == [theirs(3)]
    offer = screen["offers"][0]
    assert offer["give"] == [] and [p["id"] for p in offer["give_picks"]] == [theirs(1)]
    if offer["verdict"]:
        assert [row["pick"]["id"] for row in offer["verdict"]["give_picks"]] == [mine(1)]


def test_a_verdict_shows_picks_apart_from_players():
    state, know = dynasty_league()
    found = rt.evaluate(state, DYNASTY, know, USER, CPU, (RB14, mine(2)), (TE7,))

    shown = league_views.verdict(_game(state), found)

    assert [row["player"]["id"] for row in shown["give"]] == [RB14] and shown["get_picks"] == []
    assert [(row["pick"]["id"], row["value"]) for row in shown["give_picks"]] == [(mine(2), value(state, mine(2), know))]


# ---------------- routes ----------------

@pytest.fixture(scope="module")
def client():
    from tests.test_replay_routes import _client
    yield from _client(fakes.fake_season())


def _new_game(client, mode: str) -> str:
    """A league drafted through the routes, then switched to `mode` in its stored settings (the create body's mode
    comes with the dynasty core)."""
    from database.db import get_session
    from database.models import ReplayLeague
    from tests.test_replay_routes import API, post

    created = post(client, "/games", {"season": fakes.SEASON, "seed": 5, "draft_slot": USER, "name": mode})
    game = f"/games/{created['game']['id']}"
    post(client, game + "/draft/auto", whole_draft="true")
    session = next(client.app.dependency_overrides[get_session]())
    row = session.get(ReplayLeague, created["game"]["id"])
    row.settings = rs.to_json(replace(rs.settings_from_json(row.settings), mode=mode))
    session.commit()
    session.close()
    assert client.get(API + game).status_code == 200
    return game


def test_the_routes_trade_picks_in_a_dynasty_league_and_refuse_them_elsewhere(client):
    from tests.test_replay_routes import get, post, refused

    game = _new_game(client, "dynasty")
    screen = get(client, game + "/trades")
    assert len(screen["picks"]) == DYNASTY.teams * picks.TRADEABLE_YEARS * DYNASTY.rookie_rounds
    deal = {"to_team": CPU, "give": [mine(1)], "get": [theirs(4)]}

    judged = post(client, game + "/trades/evaluate", deal)["verdict"]
    done = post(client, game + "/trades/propose", deal)

    assert [row["pick"]["id"] for row in judged["give_picks"]] == [mine(1)] and judged["give"] == []
    assert done["executed"] is True
    after = get(client, game + "/trades")
    owners = {p["id"]: p["owner"]["team_id"] for p in after["picks"]}
    assert owners[mine(1)] == CPU and owners[theirs(4)] == USER
    assert [p["id"] for p in after["results"][0]["give_picks"]] == [mine(1)]
    assert refused(client, game + "/trades/evaluate", deal)[0] == 422             # no longer his to give

    redraft = _new_game(client, "redraft")
    assert get(client, redraft + "/trades")["picks"] == []
    status, detail = refused(client, redraft + "/trades/propose", deal)
    assert status == 422 and "dynasty leagues only" in detail
