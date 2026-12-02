import { screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { describe, expect, it, vi } from 'vitest';
import type { ReplayPendingOffer, ReplaySummary, ReplayTrades, ReplayVerdict } from '../../api/types';
import { json, mockFetch, type MockReply, type MockRequest, type MockRoute } from '../../test/mockFetch';
import { AppProviders } from '../../App';
import { META_ROUTE, renderWithProviders } from '../../test/render';
import {
  actionResult, COLLINS, COOK, ETIENNE, GAME_ID, MCCAFFREY, MOSTERT, OLAVE, playerRef, rosterRow, summary, tagged, team, teamRef, USER_TEAM_ID,
  useTestHub, viewProps,
} from './fixtures';
import type { ReplayViewProps } from './shared';
import { TradesView } from './TradesView';

const PATH = `/api/replay/games/${GAME_ID}`;
const TRADES_PATH = `${PATH}/trades`;
const EVALUATE_PATH = `${TRADES_PATH}/evaluate`;
const PROPOSE_PATH = `${TRADES_PATH}/propose`;
const RESPOND_PATH = `${TRADES_PATH}/offers/61/respond`;
/** The partner the builder starts on (the first CPU team) and the one that made the offer. */
const GHOSTS = teamRef(1);
const BRIGADE = teamRef(2);
/** A player on neither the user's roster nor a CPU roster here (traded or dropped elsewhere since). */
const WADDLE = playerRef(190, 'Jaylen Waddle', 'WR', 'MIA');

function verdict(overrides: Partial<ReplayVerdict> = {}): ReplayVerdict {
  return {
    accepted: true, reasons: [], fair_label: 'slight_win', value_give: 31.5, value_get: 35, percent: 0.1, your_gain: 3.2, their_gain: 1.1,
    give: [{ player: ETIENNE, value: 31.5 }], get: [{ player: MOSTERT, value: 35 }], your_drops: [], their_drops: [], suggestion: null,
    ...overrides,
  };
}

/** Blitz Brigade offers Mostert for Etienne. */
function offer(overrides: Partial<ReplayPendingOffer> = {}): ReplayPendingOffer {
  return { id: 61, week: 5, status: 'pending', from_team: BRIGADE, to_team: teamRef(USER_TEAM_ID), give: [MOSTERT], get: [ETIENNE],
    verdict: verdict(), note: null, counter_to: null, message: null, reply: null, ...overrides };
}

function trades(overrides: Partial<ReplayTrades> = {}): ReplayTrades {
  return { open: true, deadline_week: 11, max_players: 3, offers: [], results: [], shops: [], ...overrides };
}

/** GET team: the user's roster, or a CPU roster of Mostert and Collins (locked). */
function teamReply({ url }: MockRequest): MockReply {
  const teamId = Number(url.searchParams.get('team_id'));
  return json(teamId === USER_TEAM_ID ? team() : team({
    team: teamRef(teamId), results: [rosterRow(MOSTERT, 'RB', { value: 35 }), rosterRow(COLLINS, 'WR', { trade_locked: true })],
  }));
}

function renderTrades(data: ReplayTrades, routes: MockRoute[] = [], options: { props?: Partial<ReplayViewProps>; hash?: string } = {}) {
  const api = mockFetch([META_ROUTE, ...routes, { path: TRADES_PATH, reply: json(data) }, { path: `${PATH}/team`, reply: teamReply }]);
  renderWithProviders(<TradesView {...viewProps(options.props)} />, { hash: options.hash });
  return { api, user: userEvent.setup() };
}

async function tickBothSides(user: ReturnType<typeof userEvent.setup>) {
  await user.click(await screen.findByRole('checkbox', { name: 'Give Travis Etienne' }));
  await user.click(await screen.findByRole('checkbox', { name: 'Get Raheem Mostert' }));
}

describe('TradesView offers', () => {
  it('shows an offer with its values, fairness and lineup gain, and the history with a status', async () => {
    const openPlayer = vi.fn();
    const past = { id: 50, week: 3, status: 'declined' as const, from_team: teamRef(USER_TEAM_ID), to_team: GHOSTS, give: [MCCAFFREY], get: [COLLINS], counter_to: null, message: null, reply: null };
    const { user } = renderTrades(trades({ offers: [offer()], results: [past] }), [], { props: { openPlayer } });

    const card = await screen.findByRole('listitem', { name: 'Offer from Blitz Brigade' });
    expect(screen.getByText(/CPU managers accept a trade that is worth it to them on the 0-1000 trade chart/)).toBeInTheDocument();
    expect(screen.queryByText(/model ranks/)).not.toBeInTheDocument();
    expect(within(card).getByText('You give').parentElement).toHaveTextContent('Travis Etienne');
    expect(within(card).getByText('You give').parentElement).toHaveTextContent('32 value');
    expect(within(card).getByText('You get').parentElement).toHaveTextContent('35 value');
    expect(within(card).getByText(/Slight win for you/)).toBeInTheDocument();
    expect(within(card).getByRole('meter', { name: 'Trade balance' })).toHaveAttribute('aria-valuenow', '10');
    expect(within(card).getByText(/you \+3\.2, Blitz Brigade \+1\.1/)).toBeInTheDocument();

    const history = screen.getByRole('table', { name: 'Trades and offers so far' });
    expect(within(history).getByRole('row', { name: /3 Your Team Christian McCaffrey Gridiron Ghosts Nico Collins Declined/ })).toBeInTheDocument();
    await user.click(within(history).getByRole('button', { name: 'Nico Collins' }));
    expect(openPlayer).toHaveBeenCalledWith(COLLINS.id);
  });

  it('accepts an offer and says the trade was executed', async () => {
    const reply = { ...actionResult(), accepted: true, expired: false, message: null, verdict: null, counter: null };
    const { api, user } = renderTrades(trades({ offers: [offer()] }), [{ method: 'POST', path: RESPOND_PATH, reply: json(reply) }]);
    await user.click(await screen.findByRole('button', { name: 'Accept offer from Blitz Brigade' }));

    expect(await screen.findByText('Trade executed with Blitz Brigade.')).toHaveAttribute('role', 'status');
    expect(api.callsTo(RESPOND_PATH, 'POST').map((call) => call.body)).toEqual([{ accept: true, drops: [] }]);
  });

  it('declines an offer', async () => {
    const reply = { ...actionResult(), accepted: false, expired: false, message: null, verdict: null, counter: null };
    const { api, user } = renderTrades(trades({ offers: [offer()] }), [{ method: 'POST', path: RESPOND_PATH, reply: json(reply) }]);
    await user.click(await screen.findByRole('button', { name: 'Decline offer from Blitz Brigade' }));

    expect(await screen.findByText("You declined Blitz Brigade's offer.")).toHaveAttribute('role', 'status');
    expect(api.callsTo(RESPOND_PATH, 'POST')[0].body).toEqual({ accept: false, drops: [] });
  });

  it('shows why an offer expired', async () => {
    const message = 'That offer no longer stands. Blitz Brigade has already made a trade this week.';
    const reply = { ...actionResult(), accepted: false, expired: true, message, verdict: null };
    const { user } = renderTrades(trades({ offers: [offer()] }), [{ method: 'POST', path: RESPOND_PATH, reply: json(reply) }]);
    await user.click(await screen.findByRole('button', { name: 'Accept offer from Blitz Brigade' }));
    expect(await screen.findByText(message)).toHaveAttribute('role', 'status');
  });

  it('shows the server message next to the offer when the answer is refused', async () => {
    const detail = 'You can only drop players who are on your roster and not part of the trade.';
    const { user } = renderTrades(trades({ offers: [offer()] }), [{ method: 'POST', path: RESPOND_PATH, reply: json({ detail }, 422) }]);
    await user.click(await screen.findByRole('button', { name: 'Accept offer from Blitz Brigade' }));
    expect(await within(screen.getByRole('listitem', { name: 'Offer from Blitz Brigade' })).findByText(detail)).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Accept offer from Blitz Brigade' })).toBeEnabled();
  });

  it('makes the user choose a drop when the offer overfills the roster, and sends it', async () => {
    const full: ReplaySummary = summary({ settings: { ...summary().settings, roster_size: 11 } });
    const note = 'This trade leaves you 1 over the roster limit of 11: choose exactly 1 to drop.';
    const twoForOne = offer({ give: [MOSTERT, COLLINS], verdict: null, note });
    const withDrop = verdict({ your_drops: [MCCAFFREY], get: [{ player: MOSTERT, value: 35 }, { player: COLLINS, value: 18 }] });
    const { api, user } = renderTrades(trades({ offers: [twoForOne] }), [
      { method: 'POST', path: EVALUATE_PATH, reply: json({ verdict: withDrop }) },
      { method: 'POST', path: RESPOND_PATH, reply: json({ ...actionResult(full), accepted: true, expired: false, message: null, verdict: null, counter: null }) },
    ], { props: { game: full } });

    const card = await screen.findByRole('listitem', { name: 'Offer from Blitz Brigade' });
    const accept = within(card).getByRole('button', { name: 'Accept offer from Blitz Brigade' });
    expect(within(card).getByText(note)).toBeInTheDocument();
    expect(accept).toBeDisabled();
    expect(within(card).queryByRole('checkbox', { name: /Drop Travis Etienne/ })).not.toBeInTheDocument();      // he is in the deal

    await user.click(within(card).getByRole('checkbox', { name: /Drop Christian McCaffrey/ }));
    expect(within(card).getByRole('checkbox', { name: /Drop Patrick Mahomes/ })).toBeDisabled();                  // exactly one
    expect(await within(card).findByText('You would drop Christian McCaffrey.')).toBeInTheDocument();
    expect(api.callsTo(EVALUATE_PATH, 'POST')[0].body).toEqual({ to_team: 2, give: [ETIENNE.id], get: [MOSTERT.id, COLLINS.id], drops: [MCCAFFREY.id] });

    await user.click(accept);
    await waitFor(() => expect(api.callsTo(RESPOND_PATH, 'POST')[0]?.body).toEqual({ accept: true, drops: [MCCAFFREY.id] }));
  });
});

describe('TradesView builder', () => {
  it('never re-checks a deal with a player who left the roster while the screen reloads after a trade', async () => {
    let isEtienneGone = false;          // accepted elsewhere (an offer card): the next load no longer has him
    const userTeam = () => (isEtienneGone ? team({ results: team().results.filter((row) => row.player.id !== ETIENNE.id) }) : team());
    const api = mockFetch([META_ROUTE, { method: 'POST', path: EVALUATE_PATH, reply: json({ verdict: verdict() }) },
      { path: `${PATH}/team`, reply: (request) => (Number(request.url.searchParams.get('team_id')) === USER_TEAM_ID ? json(userTeam()) : teamReply(request)) },
      { path: TRADES_PATH, reply: json(trades()) }]);
    const { rerender } = renderWithProviders(<TradesView {...viewProps()} />);
    await tickBothSides(userEvent.setup());
    expect(await screen.findByText(/You give 32 value, get 35\./)).toBeInTheDocument();

    isEtienneGone = true;
    rerender(<AppProviders><TradesView {...viewProps({ version: 1 })} /></AppProviders>);
    await waitFor(() => expect(screen.queryByRole('checkbox', { name: 'Give Travis Etienne' })).not.toBeInTheDocument());
    await new Promise((resolve) => { setTimeout(resolve, 500); });       // past the evaluation's debounce

    expect(api.callsTo(EVALUATE_PATH, 'POST')).toHaveLength(1);         // the server would refuse him: a 422
  });

  it('evaluates as soon as both sides have a player and shows the verdict', async () => {
    const declined = verdict({
      accepted: false, fair_label: 'big_win', percent: 0.4, their_drops: [COLLINS],
      reasons: ['Value is too far apart: Gridiron Ghosts would give 35.0 points of value and get 31.5 back.'],
      suggestion: 'Add Isiah Pacheco to make this fair.',
    });
    const { api, user } = renderTrades(trades(), [{ method: 'POST', path: EVALUATE_PATH, reply: json({ verdict: declined }) }]);

    expect(await screen.findByText('Tick at least one player on each side to see the verdict.')).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Propose trade' })).toBeDisabled();
    await tickBothSides(user);

    expect(await screen.findByText(/You give 32 value, get 35\./)).toBeInTheDocument();
    expect(api.callsTo(EVALUATE_PATH, 'POST').map((call) => call.body)).toEqual([{ to_team: 1, give: [ETIENNE.id], get: [MOSTERT.id], drops: [] }]);
    expect(screen.getByRole('meter', { name: 'Trade balance' })).toHaveAttribute('aria-valuenow', '40');
    expect(screen.getByText(/Big win for you/)).toBeInTheDocument();
    expect(screen.getByText('Gridiron Ghosts would turn this down:')).toBeInTheDocument();
    expect(screen.getByText(/Value is too far apart/)).toBeInTheDocument();
    expect(screen.getByText('Add Isiah Pacheco to make this fair.')).toBeInTheDocument();
    expect(screen.getByText('Gridiron Ghosts would drop Nico Collins.')).toBeInTheDocument();
    expect(screen.getByText(/you \+3\.2, Gridiron Ghosts \+1\.1/)).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Propose trade' })).toBeEnabled();
  });

  it('proposes the trade, says it was executed and clears the builder', async () => {
    let finish: (() => void) | undefined;
    const executed = { ...actionResult(), verdict: verdict(), executed: true };
    const propose = () => new Promise<MockReply>((resolve) => { finish = () => resolve(json(executed)); });
    const { api, user } = renderTrades(trades(), [
      { method: 'POST', path: EVALUATE_PATH, reply: json({ verdict: verdict() }) },
      { method: 'POST', path: PROPOSE_PATH, reply: propose },
    ]);
    await tickBothSides(user);
    expect(await screen.findByText('Gridiron Ghosts would accept this trade.')).toBeInTheDocument();
    await user.click(screen.getByRole('button', { name: 'Propose trade' }));

    const pending = await screen.findByRole('button', { name: 'Proposing…' });
    expect(pending).toBeDisabled();
    await user.click(pending);
    finish?.();

    expect(await screen.findByText('Trade executed with Gridiron Ghosts.')).toHaveAttribute('role', 'status');
    expect(api.callsTo(PROPOSE_PATH, 'POST').map((call) => call.body)).toEqual([{ to_team: 1, give: [ETIENNE.id], get: [MOSTERT.id], drops: [], week: 5 }]);
    expect(screen.getByRole('checkbox', { name: 'Give Travis Etienne' })).not.toBeChecked();
    expect(screen.getByRole('checkbox', { name: 'Get Raheem Mostert' })).not.toBeChecked();
  });

  it('lists the reasons when the CPU turns the proposal down', async () => {
    const no = verdict({ accepted: false, reasons: ["It doesn't improve Gridiron Ghosts's lineup: they are already deep at RB."] });
    const { user } = renderTrades(trades(), [
      { method: 'POST', path: EVALUATE_PATH, reply: json({ verdict: no }) },
      { method: 'POST', path: PROPOSE_PATH, reply: json({ ...actionResult(), verdict: no, executed: false }) },
    ]);
    await tickBothSides(user);
    await waitFor(() => expect(screen.getByRole('button', { name: 'Propose trade' })).toBeEnabled());
    await user.click(screen.getByRole('button', { name: 'Propose trade' }));

    const result = (await screen.findByText('Gridiron Ghosts turned it down.')).closest('[role="status"]');
    expect(result).toHaveTextContent('they are already deep at RB');
    expect(screen.getByRole('checkbox', { name: 'Give Travis Etienne' })).toBeChecked();
  });

  it('shows the server message inline when the proposal is refused', async () => {
    const detail = 'Gridiron Ghosts has already made a trade this week.';
    const { user } = renderTrades(trades(), [
      { method: 'POST', path: EVALUATE_PATH, reply: json({ verdict: verdict() }) },
      { method: 'POST', path: PROPOSE_PATH, reply: json({ detail }, 422) },
    ]);
    await tickBothSides(user);
    await waitFor(() => expect(screen.getByRole('button', { name: 'Propose trade' })).toBeEnabled());
    await user.click(screen.getByRole('button', { name: 'Propose trade' }));
    expect(await screen.findByText(detail)).toBeInTheDocument();
  });

  it('shows why a trade cannot be evaluated', async () => {
    const detail = 'Not on Gridiron Ghosts\'s roster: Raheem Mostert.';
    const { user } = renderTrades(trades(), [{ method: 'POST', path: EVALUATE_PATH, reply: json({ detail }, 422) }]);
    await tickBothSides(user);
    expect(await screen.findByRole('alert')).toHaveTextContent(detail);
    expect(screen.getByRole('button', { name: 'Propose trade' })).toBeDisabled();
  });

  it('disables locked players with the reason, lets an out player be ticked, and caps each side at max_players', async () => {
    const { user } = renderTrades(trades({ max_players: 2 }));
    expect(await screen.findByRole('checkbox', { name: "Give Puka Nacua (can't be traded: traded in the last two weeks)" })).toBeDisabled();
    await user.click(screen.getByRole('checkbox', { name: 'Give Chris Olave' }));     // out this week, on the active roster
    expect(screen.getByRole('checkbox', { name: 'Give Chris Olave' })).toBeChecked();
    await user.click(screen.getByRole('checkbox', { name: 'Give Chris Olave' }));
    expect(await screen.findByRole('checkbox', { name: "Get Nico Collins (can't be traded: traded in the last two weeks)" })).toBeDisabled();

    await user.click(screen.getByRole('checkbox', { name: 'Give Travis Etienne' }));
    await user.click(screen.getByRole('checkbox', { name: 'Give Patrick Mahomes' }));
    expect(screen.getByRole('checkbox', { name: 'Give Travis Kelce' })).toBeDisabled();
    expect(screen.getByRole('checkbox', { name: 'Give Travis Etienne' })).toBeEnabled();
  });

  it('starts from the partner and player in the link', async () => {
    const { api } = renderTrades(trades(), [], { hash: `#/replay?game=${GAME_ID}&view=trades&with=2&want=${MOSTERT.id}` });
    expect(await screen.findByRole('checkbox', { name: 'Get Raheem Mostert' })).toBeChecked();
    expect(screen.getByRole('combobox', { name: 'Trade with' })).toHaveValue('2');
    expect(screen.queryByRole('option', { name: /Your Team/ })).not.toBeInTheDocument();
    expect(api.callsTo(`${PATH}/team`).map((call) => call.url.searchParams.get('team_id'))).toEqual(['4', '2']);
  });

  it('says beside the partner picker when that manager is rebuilding, and nothing for one who holds', async () => {
    const teams = summary().teams.map((ref) => ({ ...ref, outlook: ref.team_id === 2 ? 'rebuild' as const : null }));
    const { user } = renderTrades(trades(), [], { props: { game: summary({ teams }) }, hash: `#/replay?game=${GAME_ID}&view=trades&with=2` });
    const picker = await screen.findByRole('combobox', { name: 'Trade with' });
    expect(picker.closest('.weekly-controls')).toHaveTextContent('Rebuilding: selling veterans for draft picks');
    await user.selectOptions(picker, 'Hail Marys');
    expect(screen.queryByText('Rebuilding')).not.toBeInTheDocument();
  });

  it('loads the other roster when the partner changes', async () => {
    const { api, user } = renderTrades(trades());
    await user.selectOptions(await screen.findByRole('combobox', { name: 'Trade with' }), 'Hail Marys');
    expect(await screen.findByRole('table', { name: "Hail Marys's roster" })).toBeInTheDocument();
    expect(api.callsTo(`${PATH}/team`).at(-1)?.url.searchParams.get('team_id')).toBe('5');
  });
});

describe('TradesView rules and errors', () => {
  it('closes the builder after the deadline and only lets an offer be declined', async () => {
    renderTrades(trades({ open: false, offers: [offer()] }), [], { props: { game: summary({ week: 12 }) } });
    expect(await screen.findByText("The trade deadline has passed: trades closed at week 11's waivers.")).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: 'Propose trade' })).not.toBeInTheDocument();
    expect(screen.queryByRole('checkbox')).not.toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Accept offer from Blitz Brigade' })).toBeDisabled();
    expect(screen.getByRole('button', { name: 'Counter offer from Blitz Brigade' })).toBeDisabled();
    expect(screen.getByRole('button', { name: 'Decline offer from Blitz Brigade' })).toBeEnabled();
  });

  it('says the values come from model ranks when no expert ranks are loaded', async () => {
    renderTrades(trades(), [], { props: { game: summary({ rank_source: 'model' }) } });
    expect(await screen.findByText(/values come from the app's model ranks/)).toBeInTheDocument();
  });

  it('mentions the extra value CPUs want on Hard, and the empty lists', async () => {
    renderTrades(trades(), [], { props: { game: summary({ settings: { ...summary().settings, difficulty: 'hard' } }) } });
    expect(await screen.findByText('No offers are waiting for your answer.')).toBeInTheDocument();
    expect(screen.getByText('No trades or offers yet.')).toBeInTheDocument();
    expect(screen.getByText(/on Hard they want about 8% more than they give/)).toBeInTheDocument();
  });

  it('says so when the trades cannot be loaded', async () => {
    mockFetch([META_ROUTE, { path: TRADES_PATH, reply: json({ detail: 'Season data is not prepared.' }, 503) }, { path: `${PATH}/team`, reply: teamReply }]);
    renderWithProviders(<TradesView {...viewProps()} />);
    expect(await screen.findByRole('alert')).toHaveTextContent('Season data is not prepared.');
  });
});

describe('TradesView injuries and IR', () => {
  it('states the dealing rules, including IR and the CPUs\' out discount', async () => {
    renderTrades(trades({ max_players: 2 }));
    expect(await screen.findByText("Up to 2 players a side. A player traded in the last two weeks can't be dealt; one on IR goes to your free IR slot, else your roster. "
      + 'Values are on a 0-1000 trade chart; an injured player counts for the games he is expected to play.')).toBeInTheDocument();
  });

  it('shows the injury news under a player in the builder, tagged or not', async () => {
    const news = { back: 8, text: 'Expected back in week 8.' };
    const roster = team({ results: [rosterRow(tagged(ETIENNE, 'O', 'DNP', 'Ankle'), 'RB', { out: true, news }),
      rosterRow(MOSTERT, 'RB', { news: { back: 6, text: 'Expected back in week 6.' } })] });
    mockFetch([META_ROUTE, { path: TRADES_PATH, reply: json(trades()) }, { path: `${PATH}/team`, reply: json(roster) }]);
    renderWithProviders(<TradesView {...viewProps()} />);
    expect(await screen.findAllByText('Expected back in week 8.')).not.toHaveLength(0);
    expect(screen.getAllByText('Expected back in week 6.')).not.toHaveLength(0);
  });

  it('shows the IR banner while blocked, and leaves the offer answerable', async () => {
    renderTrades(trades({ offers: [offer()] }), [], { props: { game: summary({ ir_blocked: [COLLINS] }) } });
    const card = await screen.findByRole('listitem', { name: 'Offer from Blitz Brigade' });
    expect(screen.getByText('Activate Nico Collins from IR to add, claim or trade: he no longer has an O, IR or PUP tag (or drop him).'))
      .toHaveAttribute('role', 'status');
    await waitFor(() => expect(within(card).getByRole('button', { name: /Accept/ })).toBeEnabled());
  });

  it("lets the user trade for a partner's IR player, who takes the free IR slot instead of a roster spot", async () => {
    const hurt = tagged(ETIENNE, 'IR', null, 'Knee');
    const irRow = { ...rosterRow(hurt, 'BN', { out: true, projection: 0 }), slot: 'IR' as const, starting: false as const };
    const reply = (request: MockRequest) => (Number(request.url.searchParams.get('team_id')) === 2
      ? json(team({ team: teamRef(2), results: [rosterRow(MOSTERT, 'RB', { value: 35 })], ir: [irRow] })) : teamReply(request));
    const full = summary({ settings: { ...summary().settings, roster_size: 11 } });
    const { api, user } = renderTrades(trades(), [{ path: `${PATH}/team`, reply }, { method: 'POST', path: EVALUATE_PATH, reply: json({ verdict: verdict() }) }],
      { props: { game: full }, hash: `#/replay?game=${GAME_ID}&view=trades&with=2&want=${hurt.id}` });

    const box = await screen.findByRole('checkbox', { name: 'Get Travis Etienne' });
    expect(box).toBeEnabled();
    expect(box).toBeChecked();
    expect(within(box.closest('tr')!).getByText('On IR')).toBeInTheDocument();
    await user.click(screen.getByRole('checkbox', { name: 'Give James Cook' }));
    await user.click(screen.getByRole('checkbox', { name: 'Get Raheem Mostert' }));

    await waitFor(() => expect(api.callsTo(EVALUATE_PATH, 'POST').at(-1)?.body)
      .toEqual({ to_team: 2, give: [COOK.id], get: [hurt.id, MOSTERT.id], drops: [] }));
  });

  describe('IR spots in the drop count', () => {
    const hurt = tagged(ETIENNE, 'IR', null, 'Knee');
    const mine = tagged(playerRef(112, 'Tank Dell', 'WR', 'HOU'), 'IR', null, 'Leg');
    const irRow = (player: typeof hurt) => ({ ...rosterRow(player, 'BN', { out: true, projection: 0 }), slot: 'IR' as const, starting: false as const });

    /** The user (11 players, a full roster) with Tank Dell on IR; Blitz Brigade with Mostert and Etienne on IR. */
    function renderIrTrade() {
      const reply = (request: MockRequest) => (Number(request.url.searchParams.get('team_id')) === 2
        ? json(team({ team: teamRef(2), results: [rosterRow(MOSTERT, 'RB', { value: 35 })], ir: [irRow(hurt)] }))
        : json(team({ ir: [irRow(mine)] })));
      const full = summary({ settings: { ...summary().settings, roster_size: 11 } });
      return renderTrades(trades(), [{ path: `${PATH}/team`, reply }, { method: 'POST', path: EVALUATE_PATH, reply: json({ verdict: verdict() }) }],
        { props: { game: full }, hash: `#/replay?game=${GAME_ID}&view=trades&with=2&want=${hurt.id}` });
    }

    it("takes a roster spot, so a drop, when the user's IR slot is full", async () => {
      const { api, user } = renderIrTrade();
      await screen.findByRole('checkbox', { name: 'Get Travis Etienne' });
      await user.click(screen.getByRole('checkbox', { name: 'Give James Cook' }));
      await user.click(screen.getByRole('checkbox', { name: 'Get Raheem Mostert' }));

      expect(await screen.findByRole('group', { name: 'Choose 1 player to drop (0 of 1 chosen)' })).toBeInTheDocument();
      expect(api.callsTo(EVALUATE_PATH, 'POST')).toHaveLength(0);
      await user.click(screen.getByRole('checkbox', { name: /Drop Chris Olave/ }));
      await waitFor(() => expect(api.callsTo(EVALUATE_PATH, 'POST').at(-1)?.body)
        .toEqual({ to_team: 2, give: [COOK.id], get: [hurt.id, MOSTERT.id], drops: [OLAVE.id] }));
    });

    it('frees the slot when the user trades away its own IR player, so no drop', async () => {
      const { api, user } = renderIrTrade();
      await screen.findByRole('checkbox', { name: 'Get Travis Etienne' });
      await user.click(screen.getByRole('checkbox', { name: 'Give Tank Dell' }));

      await waitFor(() => expect(api.callsTo(EVALUATE_PATH, 'POST').at(-1)?.body)
        .toEqual({ to_team: 2, give: [mine.id], get: [hurt.id], drops: [] }));
      expect(screen.queryByRole('group', { name: /to drop/ })).not.toBeInTheDocument();
    });
  });

  it('shows the tag on an offer\'s player', async () => {
    const hurt = tagged(MOSTERT, 'Q', 'LP', 'Hamstring');
    renderTrades(trades({ offers: [offer({ give: [hurt], verdict: verdict({ get: [{ player: hurt, value: 35 }] }) })] }));
    const card = await screen.findByRole('listitem', { name: 'Offer from Blitz Brigade' });
    expect(within(card).getByTitle('Questionable: Hamstring (limited practice)')).toHaveTextContent('Q');
  });
});

describe('TradesView counters', () => {
  it('counters an offer from the builder, prefilled with its deal', async () => {
    const COUNTER_PATH = `${TRADES_PATH}/offers/61/counter`;
    const { api, user } = renderTrades(trades({ offers: [offer()] }), [
      { method: 'POST', path: EVALUATE_PATH, reply: json({ verdict: verdict() }) },
      { method: 'POST', path: COUNTER_PATH, reply: json({ ...actionResult(), verdict: verdict(), executed: true, counter: null }) },
    ]);
    await user.click(await screen.findByRole('button', { name: 'Counter offer from Blitz Brigade' }));

    expect(await screen.findByText("Counter Blitz Brigade's offer")).toBeInTheDocument();
    expect(await screen.findByRole('checkbox', { name: 'Give Travis Etienne' })).toBeChecked();
    expect(await screen.findByRole('checkbox', { name: 'Get Raheem Mostert' })).toBeChecked();
    await waitFor(() => expect(screen.getByRole('button', { name: 'Send counter' })).toBeEnabled());
    await user.click(screen.getByRole('button', { name: 'Send counter' }));

    await waitFor(() => expect(api.callsTo(COUNTER_PATH, 'POST').map((call) => call.body))
      .toEqual([{ give: [ETIENNE.id], get: [MOSTERT.id], drops: [], week: 5 }]));
    expect(await screen.findByText('Trade executed with Blitz Brigade.')).toBeInTheDocument();
  });

  it('locks the partner and other offers while countering, and keeps a declined counter on screen', async () => {
    const COUNTER_PATH = `${TRADES_PATH}/offers/61/counter`;
    const no = verdict({ accepted: false, reasons: ['Value is too far apart.'], suggestion: 'Add Nico Collins to make this fair.' });
    const back = { id: 71, week: 5, status: 'pending' as const, from_team: BRIGADE, to_team: teamRef(USER_TEAM_ID),
      give: [MOSTERT], get: [MCCAFFREY], counter_to: 70, message: null, reply: null };
    const other = offer({ id: 62, from_team: GHOSTS });
    const { user } = renderTrades(trades({ offers: [offer(), other] }), [
      { method: 'POST', path: EVALUATE_PATH, reply: json({ verdict: no }) },
      { method: 'POST', path: COUNTER_PATH, reply: json({ ...actionResult(), verdict: no, executed: false, counter: back }) },
    ]);
    await user.click(await screen.findByRole('button', { name: 'Counter offer from Blitz Brigade' }));

    expect(await screen.findByText("Counter Blitz Brigade's offer")).toHaveFocus();
    expect(screen.getByRole('combobox', { name: 'Trade with' })).toBeDisabled();
    expect(screen.getByRole('button', { name: 'Counter offer from Gridiron Ghosts' })).toBeDisabled();
    await waitFor(() => expect(screen.getByRole('button', { name: 'Send counter' })).toBeEnabled());
    await user.click(screen.getByRole('button', { name: 'Send counter' }));

    const outcome = (await screen.findByText('Blitz Brigade turned it down.')).closest('.replay-verdict') as HTMLElement;
    expect(within(outcome).getByText('Value is too far apart.')).toBeInTheDocument();
    expect(within(outcome).getByText('Add Nico Collins to make this fair.')).toBeInTheDocument();
    expect(within(outcome).getByText('Blitz Brigade countered:').closest('p')).toHaveTextContent('you give Christian McCaffrey for Raheem Mostert.');
  });

  it("shows the CPU's counter after it turns a proposal down", async () => {
    const no = verdict({ accepted: false, reasons: ['Value is too far apart.'] });
    const counter = { id: 70, week: 5, status: 'pending' as const, from_team: GHOSTS, to_team: teamRef(USER_TEAM_ID),
      give: [COLLINS], get: [ETIENNE], counter_to: 69, message: null, reply: null };
    const { user } = renderTrades(trades(), [
      { method: 'POST', path: EVALUATE_PATH, reply: json({ verdict: no }) },
      { method: 'POST', path: PROPOSE_PATH, reply: json({ ...actionResult(), verdict: no, executed: false, counter }) },
    ]);
    await tickBothSides(user);
    await waitFor(() => expect(screen.getByRole('button', { name: 'Propose trade' })).toBeEnabled());
    await user.click(screen.getByRole('button', { name: 'Propose trade' }));

    const shown = (await screen.findByText('Gridiron Ghosts countered:')).closest('p');
    expect(shown).toHaveTextContent('you give Travis Etienne for Nico Collins. Answer it under Offers for you.');
  });
});

describe('TradesView manager voices', () => {
  it('quotes the manager above his offer', async () => {
    renderTrades(trades({ offers: [offer({ message: 'Man, I am kinda worried about Raheem Mostert. Take him?' })] }));
    const card = await screen.findByRole('listitem', { name: 'Offer from Blitz Brigade' });
    expect(within(card).getByText('Man, I am kinda worried about Raheem Mostert. Take him?').closest('blockquote')).toBeInTheDocument();
  });

  it('lists the players shopped to the user, with a link that opens the builder on that manager and player', async () => {
    const shop = { team: BRIGADE, player: MOSTERT, message: 'Selling Raheem Mostert. Make an offer.' };
    renderTrades(trades({ shops: [shop] }));
    const strip = await screen.findByRole('region', { name: 'Shopping to you' });

    expect(within(strip).getByText('Selling Raheem Mostert. Make an offer.')).toBeInTheDocument();
    expect(within(strip).getByRole('link', { name: /Make an offer to Blitz Brigade for Raheem Mostert/ }))
      .toHaveAttribute('href', `#/play?game=${GAME_ID}&view=trades&with=2&want=${MOSTERT.id}`);
    expect(within(strip).queryByText(/%/)).not.toBeInTheDocument();
  });

  it('opens the builder on the shopped player from the strip, moves focus there, and does it again on a second press', async () => {
    const { user } = renderTrades(trades({ shops: [{ team: BRIGADE, player: MOSTERT, message: null }] }));
    const go = await screen.findByRole('link', { name: /Make an offer to Blitz Brigade for Raheem Mostert/ });

    await user.click(go);
    await waitFor(() => expect(screen.getByText('Propose a trade')).toHaveFocus());
    const wanted = await screen.findByRole('checkbox', { name: 'Get Raheem Mostert' });
    expect(wanted).toBeChecked();
    await user.click(wanted);
    expect(wanted).not.toBeChecked();

    await user.click(go);
    await waitFor(() => expect(screen.getByText('Propose a trade')).toHaveFocus());
    expect(await screen.findByRole('checkbox', { name: 'Get Raheem Mostert' })).toBeChecked();
  });

  it('says nothing about a missing player once the shop trade goes through and his roster reloads without him', async () => {
    let traded = false;
    const roster = ({ url }: MockRequest): MockReply => {
      const teamId = Number(url.searchParams.get('team_id'));
      if (teamId === USER_TEAM_ID) return json(team());
      const rows = [rosterRow(MOSTERT, 'RB', { value: 35 }), rosterRow(COLLINS, 'WR', { trade_locked: true })];
      return json(team({ team: teamRef(teamId), results: traded ? rows.slice(1) : rows }));
    };
    const executed = () => { traded = true; return json({ ...actionResult(), verdict: verdict(), executed: true }); };
    mockFetch([META_ROUTE, { method: 'POST', path: EVALUATE_PATH, reply: json({ verdict: verdict() }) },
      { method: 'POST', path: PROPOSE_PATH, reply: executed },
      { path: TRADES_PATH, reply: json(trades({ shops: [{ team: BRIGADE, player: MOSTERT, message: null }] })) },
      { path: `${PATH}/team`, reply: roster }]);
    function Hub() {
      return <TradesView {...viewProps(useTestHub())} />;
    }
    renderWithProviders(<Hub />);
    const user = userEvent.setup();
    await user.click(await screen.findByRole('link', { name: /Make an offer to Blitz Brigade for Raheem Mostert/ }));
    await user.click(await screen.findByRole('checkbox', { name: 'Give Travis Etienne' }));
    await waitFor(() => expect(screen.getByRole('button', { name: 'Propose trade' })).toBeEnabled());
    await user.click(screen.getByRole('button', { name: 'Propose trade' }));

    expect(await screen.findByText('Trade executed with Blitz Brigade.')).toBeInTheDocument();
    await waitFor(() => expect(screen.queryByRole('checkbox', { name: 'Get Raheem Mostert' })).not.toBeInTheDocument());
    expect(screen.getByRole('checkbox', { name: /Get Nico Collins/ })).toBeInTheDocument();
    expect(screen.queryByText(/no longer on Blitz Brigade's roster/)).not.toBeInTheDocument();
  });

  it("opens a blank counter after a shop was picked: not the shop's manager and player", async () => {
    const { user } = renderTrades(trades({ shops: [{ team: GHOSTS, player: MOSTERT, message: null }], offers: [offer()] }));
    await user.click(await screen.findByRole('link', { name: /Make an offer to Gridiron Ghosts for Raheem Mostert/ }));
    expect(await screen.findByRole('checkbox', { name: 'Get Raheem Mostert' })).toBeChecked();

    await user.click(screen.getByRole('button', { name: 'Counter offer from Blitz Brigade' }));
    expect(await screen.findByText("Counter Blitz Brigade's offer")).toBeInTheDocument();
    await user.click(await screen.findByRole('button', { name: 'Cancel counter' }));

    expect(await screen.findByText('Propose a trade')).toBeInTheDocument();
    expect(screen.getByRole('combobox', { name: 'Trade with' })).toHaveValue(String(GHOSTS.team_id));
    expect(await screen.findByRole('checkbox', { name: 'Get Raheem Mostert' })).not.toBeChecked();
  });

  it("says nothing about the linked player once the user accepts that manager's offer for him", async () => {
    let accepted = false;
    const roster = ({ url }: MockRequest): MockReply => {
      const teamId = Number(url.searchParams.get('team_id'));
      const mine = team();
      if (teamId === USER_TEAM_ID) {
        return json(accepted ? { ...mine, results: [...mine.results.filter((row) => row.player.id !== ETIENNE.id), rosterRow(MOSTERT, 'RB')] } : mine);
      }
      const rows = [rosterRow(MOSTERT, 'RB', { value: 35 }), rosterRow(COLLINS, 'WR', { trade_locked: true })];
      return json(team({ team: teamRef(teamId), results: accepted ? rows.slice(1) : rows }));
    };
    const accept = () => { accepted = true; return json({ ...actionResult(), accepted: true, expired: false, message: null, verdict: null, counter: null }); };
    mockFetch([META_ROUTE, { method: 'POST', path: RESPOND_PATH, reply: accept },
      { path: TRADES_PATH, reply: () => json(trades({ offers: accepted ? [] : [offer()] })) }, { path: `${PATH}/team`, reply: roster }]);
    function Hub() {
      return <TradesView {...viewProps(useTestHub())} />;
    }
    renderWithProviders(<Hub />, { hash: `#/play?game=${GAME_ID}&view=trades&with=2&want=${MOSTERT.id}` });
    const user = userEvent.setup();
    expect(await screen.findByRole('checkbox', { name: 'Get Raheem Mostert' })).toBeChecked();
    await user.click(await screen.findByRole('button', { name: 'Accept offer from Blitz Brigade' }));

    expect(await screen.findByText('Trade executed with Blitz Brigade.')).toBeInTheDocument();
    await waitFor(() => expect(screen.queryByRole('checkbox', { name: 'Get Raheem Mostert' })).not.toBeInTheDocument());
    expect(await screen.findByRole('checkbox', { name: 'Give Raheem Mostert' })).toBeInTheDocument();
    expect(screen.queryByText(/no longer on Blitz Brigade's roster/)).not.toBeInTheDocument();
  });

  it("keeps the linked player's notice after a trade with another manager", async () => {
    const executed = { ...actionResult(), verdict: verdict(), executed: true };
    const { user } = renderTrades(trades(), [
      { method: 'POST', path: EVALUATE_PATH, reply: json({ verdict: verdict() }) },
      { method: 'POST', path: PROPOSE_PATH, reply: json(executed) },
    ], { hash: `#/play?game=${GAME_ID}&view=trades&with=2&want=${WADDLE.id}` });
    expect(await screen.findByText(/no longer on Blitz Brigade's roster/)).toBeInTheDocument();
    const partner = screen.getByRole('combobox', { name: 'Trade with' });

    await user.selectOptions(partner, 'Gridiron Ghosts');
    await tickBothSides(user);
    await waitFor(() => expect(screen.getByRole('button', { name: 'Propose trade' })).toBeEnabled());
    await user.click(screen.getByRole('button', { name: 'Propose trade' }));
    expect(await screen.findByText('Trade executed with Gridiron Ghosts.')).toBeInTheDocument();
    await user.selectOptions(partner, 'Blitz Brigade');

    expect(await screen.findByText(/no longer on Blitz Brigade's roster/)).toBeInTheDocument();
  });

  it('says so when the shopped player is no longer on that roster', async () => {
    const { user } = renderTrades(trades({ shops: [{ team: BRIGADE, player: WADDLE, message: null }] }));
    await user.click(await screen.findByRole('link', { name: /Make an offer to Blitz Brigade for Jaylen Waddle/ }));

    expect(await screen.findByText(/no longer on Blitz Brigade's roster/)).toBeInTheDocument();
  });

  it('shows the strip and an offer quote in a simulated league that started mid-season', async () => {
    const live = summary({ kind: 'live', sim_from: 6, start_week: 6, week: 9 });
    const shop = { team: BRIGADE, player: MOSTERT, message: 'Selling Raheem Mostert. Make an offer.' };
    renderTrades(trades({ shops: [shop], offers: [offer({ week: 9, message: 'Need a back. You in?' })] }), [], { props: { game: live } });

    expect(await screen.findByRole('region', { name: 'Shopping to you' })).toBeInTheDocument();
    const card = await screen.findByRole('listitem', { name: 'Offer from Blitz Brigade' });
    expect(card).toHaveTextContent('week 9');
    expect(within(card).getByText('Need a back. You in?').closest('blockquote')).toBeInTheDocument();
  });

  it('shows the partner\'s mood in the builder', async () => {
    const moody = { ...summary(), teams: summary().teams.map((t) => (t.team_id === 1 ? { ...t, mood: 'Worried about Nico Collins.' } : t)) };
    renderTrades(trades(), [], { props: { game: moody } });
    expect(await screen.findByText('Worried about Nico Collins.')).toBeInTheDocument();
  });

  async function proposeDeclined(reply: string | null) {
    const no = verdict({ accepted: false, reasons: ['Value is too far apart.'] });
    const rendered = renderTrades(trades(), [
      { method: 'POST', path: EVALUATE_PATH, reply: json({ verdict: no }) },
      { method: 'POST', path: PROPOSE_PATH, reply: json({ ...actionResult(), verdict: no, executed: false, counter: null, reply }) },
    ]);
    await tickBothSides(rendered.user);
    await waitFor(() => expect(screen.getByRole('button', { name: 'Propose trade' })).toBeEnabled());
    await rendered.user.click(screen.getByRole('button', { name: 'Propose trade' }));
    await screen.findByText('Gridiron Ghosts turned it down.');
    return rendered;
  }

  it("quotes the manager's reply inside the turned-down result", async () => {
    await proposeDeclined('Not enough for Raheem Mostert.');

    const status = screen.getByText('Gridiron Ghosts turned it down.').closest('[role="status"]') as HTMLElement;
    const quote = within(status).getByText('Not enough for Raheem Mostert.').closest('blockquote') as HTMLElement;
    expect(quote).toBeInTheDocument();
    expect(quote).not.toHaveTextContent('Gridiron Ghosts');            // his name is said once, above it
  });

  it('drops the reply once the deal changes', async () => {
    const { user } = await proposeDeclined('Not enough for Raheem Mostert.');
    await user.click(screen.getByRole('checkbox', { name: 'Give Travis Etienne' }));
    expect(screen.queryByText('Not enough for Raheem Mostert.')).not.toBeInTheDocument();
  });

  it('drops the reply when another manager is picked', async () => {
    const { user } = await proposeDeclined('Not enough for Raheem Mostert.');
    await user.selectOptions(screen.getByRole('combobox', { name: 'Trade with' }), 'Hail Marys');
    expect(screen.queryByText('Not enough for Raheem Mostert.')).not.toBeInTheDocument();
  });

  it('keeps the partner fixed while a proposal is in flight, so its answer lands under that manager', async () => {
    let finish: () => void = () => {};
    const no = verdict({ accepted: false, reasons: ['Value is too far apart.'] });
    const answer = json({ ...actionResult(), verdict: no, executed: false, counter: null, reply: 'Not enough for Raheem Mostert.' });
    const { user } = renderTrades(trades(), [
      { method: 'POST', path: EVALUATE_PATH, reply: json({ verdict: no }) },
      { method: 'POST', path: PROPOSE_PATH, reply: () => new Promise<MockReply>((resolve) => { finish = () => resolve(answer); }) },
    ]);
    await tickBothSides(user);
    await waitFor(() => expect(screen.getByRole('button', { name: 'Propose trade' })).toBeEnabled());
    await user.click(screen.getByRole('button', { name: 'Propose trade' }));

    expect(await screen.findByRole('combobox', { name: 'Trade with' })).toBeDisabled();
    finish();
    expect(await screen.findByText('Gridiron Ghosts turned it down.')).toBeInTheDocument();
    await waitFor(() => expect(screen.getByRole('combobox', { name: 'Trade with' })).toBeEnabled());
  });

  it('shows no quote when the CPU gave no reply', async () => {
    await proposeDeclined(null);
    const status = screen.getByText('Gridiron Ghosts turned it down.').closest('[role="status"]') as HTMLElement;
    expect(within(status).queryByRole('blockquote')).not.toBeInTheDocument();
    expect(status.querySelector('blockquote')).toBeNull();
  });

  it('quotes the reply when a counter is turned down', async () => {
    const COUNTER_PATH = `${TRADES_PATH}/offers/61/counter`;
    const no = verdict({ accepted: false, reasons: ['Value is too far apart.'] });
    const { user } = renderTrades(trades({ offers: [offer()] }), [
      { method: 'POST', path: EVALUATE_PATH, reply: json({ verdict: no }) },
      { method: 'POST', path: COUNTER_PATH, reply: json({ ...actionResult(), verdict: no, executed: false, counter: null,
        reply: 'Opening offers are just the start, but not that start.' }) },
    ]);
    await user.click(await screen.findByRole('button', { name: 'Counter offer from Blitz Brigade' }));
    await waitFor(() => expect(screen.getByRole('button', { name: 'Send counter' })).toBeEnabled());
    await user.click(screen.getByRole('button', { name: 'Send counter' }));

    const status = (await screen.findByText('Blitz Brigade turned it down.')).closest('[role="status"]') as HTMLElement;
    expect(within(status).getByText('Opening offers are just the start, but not that start.')).toBeInTheDocument();
  });

  it('shows a past reply under the manager in the history, read as what he said', async () => {
    const past = { id: 50, week: 3, status: 'declined' as const, from_team: teamRef(USER_TEAM_ID), to_team: GHOSTS, give: [MCCAFFREY],
      get: [COLLINS], counter_to: null, message: null, reply: 'No Packers on my team. Ever.' };
    const quiet = { ...past, id: 49, reply: null };
    renderTrades(trades({ results: [past, quiet] }));
    const history = await screen.findByRole('table', { name: 'Trades and offers so far' });
    const cell = within(history).getByText('No Packers on my team. Ever.').closest('td') as HTMLElement;
    expect(cell).toHaveTextContent('Gridiron Ghostssaid: No Packers on my team. Ever.');
    expect(history.querySelectorAll('blockquote')).toHaveLength(1);       // the row with no reply has no quote
  });

  it.each([
    [['RB'], ['WR', 'TE'], 'Needs RB', 'Deep at WR, TE'],
    [['RB', 'TE'], [], 'Needs RB, TE', null],
    [[], ['QB'], null, 'Deep at QB'],
  ])('shows where the partner is short (%j) and deep (%j) next to his name', async (needs, deep, short, spare) => {
    const needy = { ...summary(), teams: summary().teams.map((t) => (t.team_id === 1 ? { ...t, needs, deep } : t)) };
    renderTrades(trades(), [], { props: { game: needy } });
    const line = (await screen.findByText('Roster')).closest('p') as HTMLElement;

    for (const part of [short, spare]) {
      if (part) expect(line).toHaveTextContent(part);
    }
    expect(line).toHaveTextContent(short && spare ? `${short} · ; ${spare}` : (short ?? spare)!);
    expect(within(line).queryByText('·')?.getAttribute('aria-hidden') ?? 'true').toBe('true');
  });

  it('shows no needs line for a partner with none', async () => {
    renderTrades(trades());
    await screen.findByRole('checkbox', { name: 'Give Travis Etienne' });
    expect(screen.queryByText('Roster')).not.toBeInTheDocument();
  });

  it('says a declined manager came back with a better offer', async () => {
    const counter = { ...offer(), id: 62, counter_to: 61 };
    const answer = { ...actionResult(), accepted: false, expired: false, message: null, verdict: null, counter };
    const { user } = renderTrades(trades({ offers: [offer()] }), [{ method: 'POST', path: RESPOND_PATH, reply: json(answer) }]);
    await user.click(await screen.findByRole('button', { name: 'Decline offer from Blitz Brigade' }));
    expect(await screen.findByText(/Blitz Brigade came back with a better one/)).toHaveAttribute('role', 'status');
  });

  it('hides the strip once trades close', async () => {
    renderTrades(trades({ open: false, shops: [{ team: BRIGADE, player: MOSTERT, message: null }] }));
    expect(await screen.findByText(/trade deadline has passed/)).toBeInTheDocument();
    expect(screen.queryByRole('region', { name: 'Shopping to you' })).not.toBeInTheDocument();
  });
});
