"""Replay League: what a dynasty CPU's outlook does to its prices and its deals (services/replay_styles.py's outlook
terms, replay_trade_value.py's lineup weight, replay_rebuild.py's veteran sales, the chat lines and the views).

Leagues are test_replay_trades' (12 teams, the user is team 1) in dynasty mode, with the outlooks set by hand
(`looks`) and every player of the seller's roster old (the market's multiple 0.6) and of the buyer's young (1.3).
"""
from dataclasses import replace

import pytest

from services import (replay_chat, replay_dynasty_age, replay_game as rg, replay_outlook as ro, replay_pick_odds, replay_picks as picks,
                      replay_rebuild as rb, replay_state as rs, replay_styles as st, replay_trade_value as tv,
                      replay_trades as rt, replay_views as views)
from tests import replay_fakes as fakes
from tests.test_replay_trades import NEEDS_RB, RICH, SETTINGS, USER, league

DYNASTY = replace(SETTINGS, mode="dynasty")
SELLER, BUYER = NEEDS_RB, RICH


@pytest.fixture
def looks(monkeypatch):
    """{team id: outlook} for the test to fill; everyone else holds. Ages: 30+ is old (0.6), 22- young (1.3)."""
    found: dict[int, str] = {}
    monkeypatch.setattr(ro, "outlooks", lambda state, settings, know=None: {
        team.id: found.get(team.id, ro.HOLD) if settings.mode == "dynasty" else ro.HOLD for team in state.teams})
    monkeypatch.setattr(replay_dynasty_age, "multiplier",
                        lambda position, age: 1.0 if age is None else 0.6 if age >= 30 else 1.3 if age <= 22 else 1.0)
    monkeypatch.setattr(rb, "SALE_CHANCE", 1.0)
    monkeypatch.setattr(rb, "OFFER_CHANCE", 1.0)
    # an even league: every team's pick priced alike (replay_pick_odds), so a sale turns on the outlooks and ages
    # these tests set, not on how strong the fake rosters happen to project
    monkeypatch.setattr(replay_pick_odds, "_strengths", lambda state, settings, know: dict.fromkeys(
        (team.id for team in state.teams), 100.0))
    return found


def setup(old: int = SELLER, young: int = BUYER, settings=DYNASTY, room: bool = False):
    """The league with `old`'s players 33 and `young`'s 21 (everyone else 26); `room`: the user's last player let go."""
    state, know = league(settings=settings)
    old_ids, young_ids = set(rs.held(rs.team(state, old))), set(rs.held(rs.team(state, young)))
    know = replace(know, age={pid: 33 if pid in old_ids else 21 if pid in young_ids else 26 for pid in know.by_id})
    if room:
        user = rs.user_team(state)
        state = rs.with_team(state, replace(user, roster=user.roster[:-1]))
    return state, know


def new_offers(before: rs.State, after: rs.State) -> list[rs.Offer]:
    return list(after.offers[len(before.offers):])


# ---------------- prices ----------------

def test_a_rebuilder_marks_old_players_down_and_young_ones_and_picks_up_a_contender_the_reverse(looks):
    state, know = setup()
    old, young = rs.team(state, SELLER).roster[0], rs.team(state, BUYER).roster[0]
    mind = st.plain("balanced")

    rebuild, contend = replace(mind, outlook=ro.REBUILD), replace(mind, outlook=ro.CONTEND)
    assert st.age_factor(know, rebuild, old) == pytest.approx(1 - st.AGE_CAP)       # 0.25 x (0.6 - 1), capped
    assert st.age_factor(know, rebuild, young) == pytest.approx(1 + st.AGE_CAP)
    assert st.age_factor(know, contend, old) == pytest.approx(1 + st.AGE_CAP)
    assert st.age_factor(know, mind, old) == 1.0 and st.age_factor(replace(know, age={}), rebuild, old) == 1.0
    assert st.price(know, rebuild, old) == pytest.approx(st.price(know, mind, old) * (1 - st.AGE_CAP))
    assert st.pick_price(rebuild, 100.0) == pytest.approx(100 * (1 + st.PICK_LEAN))
    assert st.pick_price(contend, 100.0) == pytest.approx(100 * (1 - st.PICK_LEAN))


def test_a_contender_persona_keeps_its_own_pick_terms_and_never_stacks_the_outlooks():
    base = replace(st.plain("contender"), outlook=ro.REBUILD)

    assert st.pick_price(replace(base, rebuilding=True), 100.0) == pytest.approx(100 * (1 + st.CONTEND_START))
    assert st.pick_price(replace(base, contending=True, outlook=ro.CONTEND), 100.0) == pytest.approx(100 * (1 - st.CONTEND_BENCH))


def test_a_rebuilder_feels_a_lineup_loss_at_half_weight():
    know = replace(fakes.fake_knowledge(1), age={})      # no ages: the outlook's age prices stay out of it
    sends = (know.values[0].player_id,)
    plain = tv.tally(know, st.plain("balanced"), sends, (), (), -5.0, 1.0, False)
    rebuild = tv.tally(know, replace(st.plain("balanced"), outlook=ro.REBUILD), sends, (), (), -5.0, 1.0, False)

    assert plain.lineup == rebuild.lineup < 0
    assert rebuild.score - plain.score == pytest.approx((tv.REBUILD_LOSS_WEIGHT - tv.LINEUP_LOSS_WEIGHT) * plain.lineup, abs=0.02)


def test_mind_for_carries_the_outlook_in_dynasty_leagues_only(looks):
    looks[SELLER] = ro.REBUILD
    state, know = setup()
    redraft_state, redraft_know = setup(settings=SETTINGS)

    assert st.mind_for(state, DYNASTY, know, rs.team(state, SELLER)).outlook == ro.REBUILD
    assert st.mind_for(redraft_state, SETTINGS, redraft_know, rs.team(redraft_state, SELLER)).outlook == ro.HOLD


# ---------------- CPU-CPU sales ----------------

def test_a_rebuilder_sells_one_veteran_to_a_contender_for_its_picks(looks):
    looks.update({SELLER: ro.REBUILD, BUYER: ro.CONTEND})
    state, know = setup()

    sold = rb.cpu_sales(state, DYNASTY, know, seed=3)

    deals = [o for o in new_offers(state, sold) if o.status == "accepted"]
    assert len(deals) == 1
    deal = deals[0]
    vet = deal.get[0] if deal.from_team == BUYER else deal.give[0]
    paid = deal.give if deal.from_team == BUYER else deal.get
    assert {deal.from_team, deal.to_team} == {SELLER, BUYER} and rb.is_veteran(know, vet)
    assert picks.split(paid)[1] and len(picks.players(paid)) <= 1
    assert vet in rs.team(sold, BUYER).roster and all(picks.owner(sold, p) == SELLER for p in picks.split(paid)[1])


def test_no_sale_without_ages_a_contender_a_dynasty_league_or_open_trades(looks):
    looks.update({SELLER: ro.REBUILD, BUYER: ro.CONTEND})
    state, know = setup()

    assert rb.cpu_sales(state, DYNASTY, replace(know, age={}), seed=3) is state
    assert rb.cpu_sales(*setup(settings=SETTINGS)[:1], SETTINGS, know, seed=3).offers == state.offers
    assert rb.cpu_sales(replace(state, week=DYNASTY.trade_deadline_week + 1), DYNASTY, know, seed=3).offers == state.offers
    looks[BUYER] = ro.HOLD
    assert rb.cpu_sales(state, DYNASTY, know, seed=3) is state


def test_a_sale_is_bounded_and_a_rebuilder_sells_at_most_one_veteran_a_week(looks, monkeypatch):
    looks.update({SELLER: ro.REBUILD, BUYER: ro.CONTEND, 3: ro.CONTEND})
    state, know = setup()
    calls = []
    real = rt.evaluate
    monkeypatch.setattr(rt, "evaluate", lambda *args, **kwargs: calls.append(args) or real(*args, **kwargs))

    sold = rb.cpu_sales(state, DYNASTY, know, seed=3)

    menu = len(picks.owned(state, DYNASTY, BUYER))
    assert len(rb._candidates(state, DYNASTY, know, [rs.team(state, SELLER)], [rs.team(state, BUYER)])) <= (
        rb.VETERANS * (1 + rb.YOUNG) * (menu + menu * (menu - 1) // 2))
    assert len([c for c in calls if c[3] in (BUYER, 3)]) <= rb.SALE_SCORED + 1         # + the one execute re-checks
    assert sum(SELLER in (o.from_team, o.to_team) for o in new_offers(state, sold)) <= 1


def test_a_veteran_named_in_a_recent_offer_cools_down(looks):
    state, know = setup()
    seller = rs.team(state, SELLER)
    vet = rb.veterans(state, know, seller)[0]
    offered = rt.record_offer(state, SELLER, USER, (vet,), (picks.pick_id(DYNASTY.season + 1, 1, USER),), "declined")

    assert vet not in rb.veterans(replace(offered, week=1 + rb.COOLDOWN_WEEKS - 1), know, seller)
    assert vet in rb.veterans(replace(offered, week=1 + rb.COOLDOWN_WEEKS), know, seller)
    assert rb.veterans(state, replace(know, age={}), seller) == []


def test_sales_never_see_the_future(looks):
    looks.update({SELLER: ro.REBUILD, BUYER: ro.CONTEND})
    week = 5
    data = fakes.fake_season()
    state = replace(fakes.drafted_state(DYNASTY), week=week)
    ages = {pid: 33 if pid in rs.held(rs.team(state, SELLER)) else 21 for pid in data.players}
    known = replace(fakes.fake_knowledge(week, DYNASTY, data), age=ages)
    changed = replace(fakes.fake_knowledge(week, DYNASTY, fakes.future_changed(data, after_week=week)), age=ages)

    assert rs.to_json(rb.cpu_sales(state, DYNASTY, known, 3)) == rs.to_json(rb.cpu_sales(state, DYNASTY, changed, 3))
    assert rs.to_json(rb.user_offer(state, DYNASTY, known, 3)) == rs.to_json(rb.user_offer(state, DYNASTY, changed, 3))


# ---------------- offers to the user ----------------

def test_a_rebuilder_offers_the_user_a_veteran_for_his_picks_and_accepting_it_works(looks):
    looks.update({SELLER: ro.REBUILD})
    state, know = setup(room=True)

    offered = rb.user_offer(state, DYNASTY, know, seed=3)

    offer = offered.offers[-1]
    assert (offer.from_team, offer.to_team, offer.kind, offer.status) == (SELLER, USER, "rebuild", "pending")
    assert len(offer.give) == 1 and rb.is_veteran(know, offer.give[0]) and picks.split(offer.get)[1]
    done = rt.respond(offered, DYNASTY, know, offer.id, accept=True)
    assert offer.give[0] in rs.user_team(done).roster
    assert all(picks.owner(done, p) == SELLER for p in picks.split(offer.get)[1])
    assert rt.respond(offered, DYNASTY, know, offer.id, accept=False).offers[-1].status == "declined"


def test_a_contender_offers_its_picks_for_the_veteran_of_a_rebuilding_user(looks):
    looks.update({USER: ro.REBUILD, BUYER: ro.CONTEND})
    state, know = setup(old=USER)

    offer = rb.user_offer(state, DYNASTY, know, seed=3).offers[-1]

    assert (offer.from_team, offer.kind) == (BUYER, "rebuild") and len(offer.get) == 1 and rb.is_veteran(know, offer.get[0])
    assert picks.split(offer.give)[1]


def test_no_rebuild_offer_when_the_user_has_one_this_week(looks):
    looks.update({SELLER: ro.REBUILD})
    state, know = setup(room=True)
    busy = rt.record_offer(state, 3, USER, (rs.team(state, 3).roster[0],), (rs.user_team(state).roster[0],), "pending")

    assert rb.user_offer(busy, DYNASTY, know, seed=3) is busy


def test_a_full_roster_still_gets_the_offer_and_accepting_it_takes_a_drop(looks):
    looks.update({SELLER: ro.REBUILD})
    state, know = setup()
    user = rs.user_team(state)
    assert len(user.roster) == DYNASTY.roster_size

    offered = rb.user_offer(state, DYNASTY, know, seed=3)

    offer = offered.offers[-1]
    assert (offer.from_team, offer.kind) == (SELLER, "rebuild") and rb.is_veteran(know, offer.give[0])
    with pytest.raises(ValueError):                                      # no drop named: the offer stays open
        rt.respond(offered, DYNASTY, know, offer.id, accept=True)
    drop = min((p for p in user.roster if know.by_id[p].position in rb.SKILL), key=lambda p: know.by_id[p].chart)
    done = rt.respond(offered, DYNASTY, know, offer.id, accept=True, user_drops=(drop,))
    assert offer.give[0] in rs.user_team(done).roster and drop not in rs.user_team(done).roster


def with_a_player(monkeypatch) -> None:
    """Every return on offer includes one of the buyer's young players."""
    real = rb._returns
    monkeypatch.setattr(rb, "_returns", lambda *args: [found for found in real(*args) if picks.players(found[1])])


def test_a_full_roster_paying_with_a_young_player_gets_the_offer_and_needs_no_drop(looks, monkeypatch):
    looks.update({SELLER: ro.REBUILD})
    with_a_player(monkeypatch)
    state, know = setup(young=USER)
    assert len(rs.user_team(state).roster) == DYNASTY.roster_size

    offered = rb.user_offer(state, DYNASTY, know, seed=3)

    offer = offered.offers[-1]
    assert (offer.from_team, offer.kind) == (SELLER, "rebuild") and len(picks.players(offer.get)) == 1
    done = rt.respond(offered, DYNASTY, know, offer.id, accept=True)
    assert offer.give[0] in rs.user_team(done).roster and len(rs.user_team(done).roster) == DYNASTY.roster_size


# ---------------- chat ----------------

def test_a_contender_adding_a_young_player_to_his_picks_is_not_a_rebuilder_selling(looks, monkeypatch):
    looks.update({USER: ro.REBUILD, BUYER: ro.CONTEND})
    with_a_player(monkeypatch)
    state, know = setup(old=USER)
    offered = rb.user_offer(state, DYNASTY, know, seed=3)
    assert offered.offers[-1].kind == "rebuild" and picks.players(offered.offers[-1].give)

    labelled = replay_chat.label_offers(offered, know, 3, fakes.fake_season().as_of(1), DYNASTY)

    assert labelled.chat[-1].kind != "offer_rebuild"

def test_a_rebuild_offer_says_so_naming_the_veteran(looks):
    looks.update({SELLER: ro.REBUILD})
    state, know = setup(room=True)
    offered = rb.user_offer(state, DYNASTY, know, seed=3)

    labelled = replay_chat.label_offers(offered, know, 3, fakes.fake_season().as_of(1), DYNASTY)

    vet = know.by_id[offered.offers[-1].give[0]]
    assert labelled.chat[-1].kind == "offer_rebuild" and vet.name in labelled.offers[-1].message


def test_a_cpu_turning_to_rebuild_says_it_is_open_for_business_once(looks, monkeypatch):
    state, know = setup()
    played = replace(state, results=(rs.WeekResult(1, (), {}, {}, {}),))
    monkeypatch.setattr(ro, "turned", lambda state, settings, know=None: {SELLER: ro.REBUILD, BUYER: ro.CONTEND})

    posted = replay_chat.rebuild_lines(played, DYNASTY, know, 3)

    assert [(c.kind, c.team_id) for c in posted.chat] == [("for_sale", SELLER)]
    assert know.by_id[posted.chat[0].player_ids[0]].name in posted.chat[0].text
    assert replay_chat.rebuild_lines(played, DYNASTY, replace(know, age={}), 3) is played     # no veteran to sell
    closed = replace(played, week=DYNASTY.trade_deadline_week + 1)
    assert replay_chat.rebuild_lines(closed, DYNASTY, know, 3) is closed


# ---------------- views ----------------

def test_team_refs_show_a_cpus_outlook_in_dynasty_leagues_and_never_the_users_or_a_hold(looks):
    looks.update({SELLER: ro.REBUILD, BUYER: ro.CONTEND, USER: ro.REBUILD})
    data = fakes.fake_season()

    def refs(settings):
        state = fakes.drafted_state(settings)
        game = views.Game(1, "League", settings, state, data, None, 0)
        return {team.id: views.team_ref(game, team)["outlook"] for team in state.teams}

    shown = refs(fakes.fake_settings(mode="dynasty"))
    assert (shown[SELLER], shown[BUYER], shown[USER], shown[3]) == ("rebuild", "contend", None, None)
    assert set(refs(fakes.fake_settings()).values()) == {None}


def test_a_whole_dynasty_week_with_rebuilders_plays_and_saves(looks):
    looks.update({SELLER: ro.REBUILD, BUYER: ro.CONTEND})
    settings = fakes.fake_settings(mode="dynasty")
    data = fakes.fake_season()
    state = fakes.drafted_state(settings)
    data = replace(data, age={pid: 33 if pid in rs.held(rs.team(state, SELLER)) else 24 for pid in data.players})

    played = rg.advance(rg.advance(state, settings, data, 3, "play"), settings, data, 3, "wednesday")

    assert rs.state_from_json(rs.to_json(played)) == played
