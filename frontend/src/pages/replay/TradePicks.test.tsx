import { screen, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { describe, expect, it, vi } from 'vitest';
import type { ReplayPendingOffer, ReplayPickRef, ReplayTrades, ReplayVerdict } from '../../api/types';
import { json, mockFetch, type MockReply, type MockRequest, type MockRoute } from '../../test/mockFetch';
import { META_ROUTE, renderWithProviders } from '../../test/render';
import { ETIENNE, GAME_ID, MOSTERT, playerRef, rosterRow, summary, team, teamRef, USER_TEAM_ID, viewProps } from './fixtures';
import { TradesView } from './TradesView';

const PATH = `/api/replay/games/${GAME_ID}`;
const TRADES_PATH = `${PATH}/trades`;
const EVALUATE_PATH = `${TRADES_PATH}/evaluate`;
const PROPOSE_PATH = `${TRADES_PATH}/propose`;
const GHOSTS = teamRef(1);           // the partner the builder starts on
const BRIGADE = teamRef(2);

function pick(id: number, label: string, owner = teamRef(USER_TEAM_ID), value = 134): ReplayPickRef {
  return { id, season: 2027, round: 1, original_team: owner, owner, label, value };
}

const MY_FIRST = pick(-20270104, '2027 round 1 (Your Team)');
const THEIR_SECOND = pick(-20270201, '2027 round 2 (Gridiron Ghosts)', GHOSTS, 27);
const BRIGADE_FIRST = pick(-20270102, '2027 round 1 (Blitz Brigade)', BRIGADE, 140);

function verdict(overrides: Partial<ReplayVerdict> = {}): ReplayVerdict {
  return {
    accepted: true, reasons: [], fair_label: 'fair', value_give: 165.5, value_get: 62, percent: -0.6, your_gain: 1, their_gain: 0,
    give: [{ player: ETIENNE, value: 31.5 }], get: [{ player: MOSTERT, value: 35 }], your_drops: [], their_drops: [], suggestion: null,
    give_picks: [{ pick: MY_FIRST, value: 134 }], get_picks: [{ pick: THEIR_SECOND, value: 27 }], premium: 0,
    ...overrides,
  };
}

function trades(overrides: Partial<ReplayTrades> = {}): ReplayTrades {
  return { open: true, deadline_week: 11, max_players: 3, offers: [], results: [], shops: [],
    picks: [MY_FIRST, THEIR_SECOND, BRIGADE_FIRST], ...overrides };
}

function teamReply({ url }: MockRequest): MockReply {
  const teamId = Number(url.searchParams.get('team_id'));
  return json(teamId === USER_TEAM_ID ? team() : team({ team: teamRef(teamId), results: [rosterRow(MOSTERT, 'RB', { value: 35 })] }));
}

function renderTrades(data: ReplayTrades, routes: MockRoute[] = []) {
  const api = mockFetch([META_ROUTE, ...routes, { path: TRADES_PATH, reply: json(data) }, { path: `${PATH}/team`, reply: teamReply }]);
  renderWithProviders(<TradesView {...viewProps()} />);
  return { api, user: userEvent.setup() };
}

describe('Trading rookie draft picks', () => {
  it('lists each side\'s own picks under its players and sends ticked picks with the players', async () => {
    const proposed = { game: null, events: [], verdict: verdict(), executed: true, counter: null, reply: null };
    const { api, user } = renderTrades(trades(), [
      { method: 'POST', path: EVALUATE_PATH, reply: json({ verdict: verdict() }) },
      { method: 'POST', path: PROPOSE_PATH, reply: json(proposed) },
    ]);

    const mine = await screen.findByRole('table', { name: 'Your draft picks' });
    const theirs = await screen.findByRole('table', { name: "Gridiron Ghosts's draft picks" });
    expect(within(mine).getAllByRole('checkbox').map((box) => box.getAttribute('aria-label'))).toEqual(['Give 2027 round 1 (Your Team)']);
    expect(within(theirs).getAllByRole('checkbox').map((box) => box.getAttribute('aria-label'))).toEqual(['Get 2027 round 2 (Gridiron Ghosts)']);
    expect(screen.queryByText(/Blitz Brigade\)/)).not.toBeInTheDocument();      // another team's picks are not offered here
    expect(screen.getByText('Tick at least one player or pick on each side to see the verdict.')).toBeInTheDocument();

    await user.click(screen.getByRole('checkbox', { name: 'Give Travis Etienne' }));
    await user.click(screen.getByRole('checkbox', { name: 'Give 2027 round 1 (Your Team)' }));
    await user.click(screen.getByRole('checkbox', { name: 'Get 2027 round 2 (Gridiron Ghosts)' }));
    expect(await screen.findByText(/You give 166 value, get 62/)).toBeInTheDocument();
    expect(api.callsTo(EVALUATE_PATH, 'POST').at(-1)?.body).toEqual({ to_team: GHOSTS.team_id, give: [ETIENNE.id, MY_FIRST.id], get: [THEIR_SECOND.id], drops: [] });

    await user.click(screen.getByRole('button', { name: 'Propose trade' }));
    expect(await screen.findByText('Trade executed with Gridiron Ghosts.')).toBeInTheDocument();
    expect(api.callsTo(PROPOSE_PATH, 'POST')[0].body).toMatchObject({ give: [ETIENNE.id, MY_FIRST.id], get: [THEIR_SECOND.id] });
  });

  it('offers taxi-squad players on both sides, like anyone a team holds', async () => {
    const [MINE, THEIRS] = [playerRef(901, 'Stash Rookie', 'WR', 'NO'), playerRef(902, 'Their Rookie', 'RB', 'BUF')];
    const taxiRow = (player: typeof MINE) => ({ ...rosterRow(player, 'WR', { value: 22 }), slot: 'TAXI' as const, starting: false as const });
    const reply = ({ url }: MockRequest): MockReply => {
      const teamId = Number(url.searchParams.get('team_id'));
      return json(teamId === USER_TEAM_ID ? team({ taxi: [taxiRow(MINE)] })
        : team({ team: teamRef(teamId), results: [rosterRow(MOSTERT, 'RB', { value: 35 })], taxi: [taxiRow(THEIRS)] }));
    };
    mockFetch([META_ROUTE, { method: 'POST', path: EVALUATE_PATH, reply: json({ verdict: verdict() }) },
      { path: TRADES_PATH, reply: json(trades()) }, { path: `${PATH}/team`, reply }]);
    renderWithProviders(<TradesView {...viewProps()} />);

    expect(await screen.findByRole('checkbox', { name: 'Give Stash Rookie' })).toBeInTheDocument();
    expect(await screen.findByRole('checkbox', { name: 'Get Their Rookie' })).toBeInTheDocument();
  });

  it('asks for no drop when a full roster receives a taxi player and a taxi spot is open', async () => {
    const full = summary({ settings: { ...summary().settings, roster_size: team().results.length, taxi: 1 } });
    const rookie = playerRef(903, 'Their Stash', 'RB', 'BUF');
    const reply = ({ url }: MockRequest): MockReply => {
      const teamId = Number(url.searchParams.get('team_id'));
      return json(teamId === USER_TEAM_ID ? team()
        : team({ team: teamRef(teamId), results: [rosterRow(MOSTERT, 'RB', { value: 35 })],
          taxi: [{ ...rosterRow(rookie, 'RB', { value: 22 }), slot: 'TAXI' as const, starting: false as const }] }));
    };
    const api = mockFetch([META_ROUTE, { method: 'POST', path: EVALUATE_PATH, reply: json({ verdict: verdict() }) },
      { path: TRADES_PATH, reply: json(trades()) }, { path: `${PATH}/team`, reply }]);
    renderWithProviders(<TradesView {...viewProps({ game: full })} />);
    const user = userEvent.setup();

    await user.click(await screen.findByRole('checkbox', { name: 'Give 2027 round 1 (Your Team)' }));
    await user.click(await screen.findByRole('checkbox', { name: 'Get Their Stash' }));

    await vi.waitFor(() => expect(api.callsTo(EVALUATE_PATH, 'POST').at(-1)?.body).toEqual(
      { to_team: GHOSTS.team_id, give: [MY_FIRST.id], get: [rookie.id], drops: [] }));
    expect(screen.queryByText(/drop/i, { selector: 'legend, h3, h4' })).not.toBeInTheDocument();
  });

  it('still asks for a drop when a full roster receives a taxi player and the league has no taxi squad', async () => {
    const full = summary({ settings: { ...summary().settings, roster_size: team().results.length, taxi: 0 } });
    const rookie = playerRef(903, 'Their Stash', 'RB', 'BUF');
    const reply = ({ url }: MockRequest): MockReply => {
      const teamId = Number(url.searchParams.get('team_id'));
      return json(teamId === USER_TEAM_ID ? team()
        : team({ team: teamRef(teamId), results: [rosterRow(MOSTERT, 'RB', { value: 35 })],
          taxi: [{ ...rosterRow(rookie, 'RB', { value: 22 }), slot: 'TAXI' as const, starting: false as const }] }));
    };
    mockFetch([META_ROUTE, { method: 'POST', path: EVALUATE_PATH, reply: json({ verdict: verdict() }) },
      { path: TRADES_PATH, reply: json(trades()) }, { path: `${PATH}/team`, reply }]);
    renderWithProviders(<TradesView {...viewProps({ game: full })} />);
    const user = userEvent.setup();

    await user.click(await screen.findByRole('checkbox', { name: 'Give 2027 round 1 (Your Team)' }));
    await user.click(await screen.findByRole('checkbox', { name: 'Get Their Stash' }));

    expect(await screen.findByText('Choose 1 player to drop (0 of 1 chosen)')).toBeInTheDocument();
  });

  it('counts ticked picks toward the most a side may hold', async () => {
    const { user } = renderTrades(trades({ max_players: 1 }));

    await user.click(await screen.findByRole('checkbox', { name: 'Give 2027 round 1 (Your Team)' }));

    expect(screen.getByRole('checkbox', { name: 'Give Travis Etienne' })).toBeDisabled();
  });

  it('shows the picks in an offer on each side and in the history by label', async () => {
    const offer: ReplayPendingOffer = {
      id: 61, week: 5, status: 'pending', from_team: BRIGADE, to_team: teamRef(USER_TEAM_ID), give: [], get: [ETIENNE],
      give_picks: [BRIGADE_FIRST], get_picks: [], verdict: verdict({ give_picks: [], get_picks: [{ pick: BRIGADE_FIRST, value: 140 }], get: [] }),
      note: null, counter_to: null, message: null, reply: null,
    };
    const past = { ...offer, id: 50, week: 3, status: 'accepted' as const, from_team: teamRef(USER_TEAM_ID), to_team: GHOSTS,
      give: [ETIENNE], get: [], give_picks: [], get_picks: [THEIR_SECOND] };
    renderTrades(trades({ offers: [offer], results: [past] }));

    const card = await screen.findByRole('listitem', { name: 'Offer from Blitz Brigade' });
    expect(within(card).getByText('You get').parentElement).toHaveTextContent('2027 round 1 (Blitz Brigade)140 value');
    const history = screen.getByRole('table', { name: 'Trades and offers so far' });
    expect(within(history).getByRole('row', { name: /3 Your Team Travis Etienne Gridiron Ghosts 2027 round 2 \(Gridiron Ghosts\) Accepted/ })).toBeInTheDocument();
  });

  it('shows nothing new in a league without picks', async () => {
    renderTrades(trades({ picks: [] }));

    await screen.findByRole('checkbox', { name: 'Give Travis Etienne' });
    expect(screen.queryByRole('table', { name: 'Your draft picks' })).not.toBeInTheDocument();
    expect(screen.getByText('Tick at least one player on each side to see the verdict.')).toBeInTheDocument();
    expect(screen.getByText(/^Up to 3 players a side\./)).toBeInTheDocument();
  });
});
