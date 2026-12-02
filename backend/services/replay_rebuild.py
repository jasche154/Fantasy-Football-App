"""Replay League: a rebuilding dynasty CPU sells its veterans for rookie draft picks (replay_outlook says who).

Beside the trade AI's sweetener (replay_trade_ai: one pick added to a player deal, in PICK_WEEKS), a rebuild deal is
"my veteran for your pick(s)", nothing else, in its own path, run by replay_game.start_week before and after
replay_trade_ai.cpu_trades:
- `cpu_sales` (before): each rebuilding CPU, in seeded order, with chance SALE_CHANCE a week, offers its VETERANS
  most valuable veterans (a skill player on its active roster whose age the dynasty market marks down to
  VETERAN_MULTIPLE or less, `replay_dynasty_age.multiplier`) to every contending CPU below the weekly trade cap for 1
  to MAX_PICKS of its picks, alone or with one of the buyer's YOUNG best young players (a star veteran is worth more
  than two picks), and makes the accepted deal with the best score (both CPUs netting SALE_SEEK).
- `user_offer` (after, only when the week brought the user no offer yet): a rebuilding CPU (with chance OFFER_CHANCE) offers the user a veteran for his picks when the user is not rebuilding himself (a full roster: judged with his
  least valuable skill player cut, and accepting asks him for his own drop); when he is, a contending
  CPU offers its picks for his veteran (its outlook's ask the other way). Kind "rebuild" (Offer.kind), judged as
  its own offer, fair for the user on the verdict's values (replay_trade_ai.fair_for_user).
Bounds: candidates are VETERANS x the buyers x the buyer's returns (its pick singles and pairs, up to TRADEABLE_YEARS
x rookie_rounds picks, x 1 + YOUNG), filtered by the market guard both ways on chart values; only the SALE_SCORED closest to
the veteran's chart get the full `replay_trades.evaluate`. Cool-downs come from the offer log: a veteran named in an
offer from or to his team in the last COOLDOWN_WEEKS weeks is not offered again, so nobody offers the same deal
every week, and a team makes at most one rebuild sale a week. A league with no ages has no veterans and no sales.
Pure; the no-hindsight rule holds as everywhere: only `know` (as of state.week) and the state are read.
"""
from collections.abc import Sequence
from itertools import combinations

from services import (replay_dynasty_age, replay_outlook, replay_picks, replay_state as rs, replay_trade_ai as ai,
                      replay_trade_value as tv, replay_trades as rt)
from services.replay_pool import SKILL
from services.replay_state import Settings, State, Team
from services.replay_values import Knowledge

# Hand-set, deliberate exceptions (no data on how often fantasy managers shop veterans): tuned on the fake 12-team
# dynasty league to a handful of sales per rebuilder per season (README, "Rebuilding and contending").
SALE_CHANCE = 0.5               # share of a rebuilder's weeks in which it shops a veteran to the CPUs
OFFER_CHANCE = 0.15             # and of a CPU's weeks in which it makes the user a rebuild offer
VETERAN_MULTIPLE = 0.9          # the market marks him down 10% or more for age
VETERANS = 2                    # a seller's most valuable veterans a buyer can afford, offered in a week
MAX_PICKS = 2                   # picks in a return...
YOUNG = 4                       # ...with or without one of the buyer's this many most valuable young players
SALE_SEEK = 0.0                 # a rebuilder sells at any net gain (the trade AI's SEEK_SCORE is for idle deals)
SALE_SCORED = 12                # full evaluations per attempt
COOLDOWN_WEEKS = 3

Sale = tuple[int, int, tuple[int, ...], tuple[int, ...]]     # (buyer, seller, what the buyer sends, the veteran)


def is_veteran(know: Knowledge, player_id: int) -> bool:
    age = know.age.get(player_id)
    value = know.by_id.get(player_id)
    return (age is not None and value is not None and value.position in SKILL
            and replay_dynasty_age.multiplier(value.position, age) <= VETERAN_MULTIPLE)


def _cooling(state: State, team_id: int, player_id: int) -> bool:
    """Was he named in an offer from or to his team in the last COOLDOWN_WEEKS weeks?"""
    return any(state.week - offer.week < COOLDOWN_WEEKS and team_id in (offer.from_team, offer.to_team)
               and player_id in (*offer.give, *offer.get) for offer in state.offers)


def veterans(state: State, know: Knowledge, team: Team) -> list[int]:
    """The team's veterans it may sell now (not re-trade locked, not shopped to the user, not cooling down), most
    valuable first."""
    shopped = {shop.player_id for shop in state.shops}
    found = [pid for pid in team.roster if is_veteran(know, pid) and not rs.retrade_locked(state, pid)
             and pid not in shopped and not _cooling(state, team.id, pid)]
    return sorted(found, key=lambda pid: (-know.by_id[pid].chart, pid))


def young(state: State, know: Knowledge, team: Team) -> list[int]:
    """The team's YOUNG most valuable skill players the dynasty market marks up for age (multiplier above 1) that
    may move now: what a contender adds to its picks for a veteran worth more than they are."""
    found = [pid for pid in team.roster if pid in know.age and know.by_id[pid].position in SKILL
             and replay_dynasty_age.multiplier(know.by_id[pid].position, know.age[pid]) > 1.0
             and not rs.retrade_locked(state, pid)]
    return sorted(found, key=lambda pid: (-know.by_id[pid].chart, pid))[:YOUNG]


def _returns(state: State, settings: Settings, know: Knowledge, team: Team,
             just_added: frozenset[int]) -> list[tuple[float, tuple[int, ...]]]:
    """(chart sum, ids) of every return the team may pay: 1 to MAX_PICKS of its tradeable picks, with or without one
    of its `young` players."""
    menu = replay_picks.values(state, settings, replay_picks.owned(state, settings, team.id), know)
    picks = [(sum(menu[pid] for pid in combo), combo) for size in range(1, MAX_PICKS + 1)
             for combo in combinations(sorted(menu), size)]
    extras = [(0.0, ())] + [(tv.chart(know, pid, just_added), (pid,)) for pid in young(state, know, team)]
    return [(total + worth, (*player, *combo)) for worth, player in extras for total, combo in picks]


def _candidates(state: State, settings: Settings, know: Knowledge, sellers: Sequence[Team],
                buyers: Sequence[Team], cache: dict | None = None) -> list[Sale]:
    """Every veteran-for-picks deal that passes the market guard both ways, closest to the veteran's chart first: for
    each buyer, each seller's VETERANS most valuable veterans that buyer's best return can reach."""
    just_added = tv.fresh(know, rs.pickups(state))
    selling = {seller.id: veterans(state, know, seller) for seller in sellers}
    found = []
    for buyer in buyers:
        returns = cache.get(buyer.id) if cache is not None else None        # `cache`: {buyer: returns}, one week's
        if returns is None:
            returns = _returns(state, settings, know, buyer, just_added)
            if cache is not None:
                cache[buyer.id] = returns
        reach = max((total for total, _ in returns), default=0.0)
        for seller in sellers:
            vets = [vet for vet in selling[seller.id] if tv.MARKET_GUARD * tv.chart(know, vet, just_added) <= reach]
            for vet in vets[:VETERANS]:
                worth = tv.chart(know, vet, just_added)
                found.extend((abs(total - worth), buyer.id, seller.id, paid, (vet,)) for total, paid in returns
                             if total >= tv.MARKET_GUARD * worth and worth >= tv.MARKET_GUARD * total)
    return [(buyer, seller, picks, vet) for _, buyer, seller, picks, vet in sorted(found)]


def _open(state: State, settings: Settings) -> bool:
    return (settings.mode == "dynasty" and state.phase in rt.TRADE_PHASES
            and state.week <= settings.trade_deadline_week)


def _shopping(state: State, seed: int, team: Team, stream: str, chance: float) -> bool:
    return float(rs.rng(seed, stream, state.week, team.id).random()) < chance


def cpu_sales(state: State, settings: Settings, know: Knowledge, seed: int) -> State:
    """This week's CPU-CPU rebuild sales (carried out): at most one per rebuilding CPU."""
    if not _open(state, settings):
        return state
    looks = replay_outlook.outlooks(state, settings, know)
    sellers = [team for team in state.teams if not team.is_user and looks[team.id] == replay_outlook.REBUILD]
    returns: dict = {}                                   # a buyer's picks and young players change only when he buys
    for index in rs.rng(seed, "rebuild order", state.week).permutation(len(sellers)):
        seller = rs.team(state, sellers[int(index)].id)
        if not _shopping(state, seed, seller, "rebuild sale", SALE_CHANCE) or not _free(state, seller.id):
            continue
        buyers = [team for team in state.teams if not team.is_user and looks[team.id] == replay_outlook.CONTEND
                  and _free(state, team.id)]
        best: tuple[float, Sale] | None = None
        for sale in _candidates(state, settings, know, [seller], buyers, returns)[:SALE_SCORED]:
            buyer, _, picks, vet = sale
            verdict = rt.evaluate(state, settings, know, buyer, seller.id, picks, vet)
            if (verdict.accepted and verdict.score >= SALE_SEEK and not rt.cuts_an_arrival(verdict, picks, vet)
                    and (best is None or verdict.score > best[0])):
                best = (verdict.score, sale)
        if best is not None:
            buyer, _, picks, vet = best[1]
            state = rt.execute(state, settings, know, buyer, seller.id, picks, vet)
            returns.pop(buyer, None)
    return state


def _free(state: State, team_id: int) -> bool:
    return rs.trades_this_week(state, team_id) < rs.MAX_TRADES_PER_WEEK


def user_offer(state: State, settings: Settings, know: Knowledge, seed: int) -> State:
    """A rebuild offer to the user (module docstring), when the week has brought him none yet."""
    user = next((team for team in state.teams if team.is_user), None)
    if (user is None or not _open(state, settings)
            or any(offer.week == state.week and offer.to_team == user.id for offer in state.offers)):
        return state
    looks = replay_outlook.outlooks(state, settings, know)
    selling = looks[user.id] == replay_outlook.REBUILD          # then a contender asks for his veteran
    wanted = replay_outlook.CONTEND if selling else replay_outlook.REBUILD
    cpus = [team for team in state.teams if not team.is_user and looks[team.id] == wanted and _free(state, team.id)
            and _shopping(state, seed, team, "rebuild offer", OFFER_CHANCE)]
    if not cpus:
        return state
    # A full roster: the deal is judged with his least valuable skill player cut (he picks his own drop on accepting).
    full = not selling and len(user.roster) >= settings.roster_size
    spare = sorted((pid for pid in user.roster if know.by_id[pid].position in SKILL),
                   key=lambda pid: (know.by_id[pid].chart, pid))[:1] if full else []
    sales = _candidates(state, settings, know, [user], cpus) if selling else _candidates(state, settings, know, cpus, [user])
    for buyer, seller, picks, vet in sales[:SALE_SCORED]:
        cpu, sends, gets = (buyer, vet, picks) if selling else (seller, picks, vet)     # what the user sends / gets
        drops = [] if replay_picks.players(sends) else spare         # paying with a player: his roster does not grow
        try:
            verdict = rt.evaluate(state, settings, know, user.id, cpu, sends, gets, drops, offered=True, counter=True)
        except ValueError:
            continue
        if (verdict.accepted and not rt.cuts_an_arrival(verdict, sends, gets)
                and ai.fair_for_user(settings, know, verdict.value_give, verdict.value_get)):
            return rt.record_offer(state, cpu, user.id, gets, sends, "pending", kind="rebuild")
    return state
