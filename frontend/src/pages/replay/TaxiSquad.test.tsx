import { render, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { describe, expect, it, vi } from 'vitest';
import type { ReplayTaxiRow, ReplayTeam } from '../../api/types';
import { json, mockFetch, type MockRoute } from '../../test/mockFetch';
import { META_ROUTE, renderWithProviders } from '../../test/render';
import { actionResult, COOK, GAME_ID, MOSTERT, OPPONENT_TEAM_ID, playerRow, summary, team, teamRef, viewProps } from './fixtures';
import { TaxiField, taxiBody } from './TaxiField';
import { taxiBlockedText } from './TaxiSquad';
import type { ReplayViewProps } from './shared';
import { TeamView } from './TeamView';

const TEAM_PATH = `/api/replay/games/${GAME_ID}/team`;
const PLACE_PATH = `/api/replay/games/${GAME_ID}/taxi/place`;
const ACTIVATE_PATH = `/api/replay/games/${GAME_ID}/taxi/activate`;
const DROP_PATH = `/api/replay/games/${GAME_ID}/drop`;
const DYNASTY = summary({ settings: { ...summary().settings, taxi: 2 } });
const taxiRow = (player = MOSTERT): ReplayTaxiRow => ({ ...playerRow(player), slot: 'TAXI', starting: false });

function renderTeam(roster: ReplayTeam, props: Partial<ReplayViewProps> = {}, routes: MockRoute[] = []) {
  const api = mockFetch([META_ROUTE, ...routes, { path: TEAM_PATH, reply: json(roster) }]);
  renderWithProviders(<TeamView {...viewProps({ game: DYNASTY, ...props })} />);
  return { api, user: userEvent.setup() };
}

const table = () => screen.findByRole('table', { name: /roster, week 5/ });
const taxiRows = async () => within(within(await table()).getByRole('rowgroup', { name: 'Taxi squad' })).getAllByRole('row');
async function expectStatus(text: string) {
  await expect.poll(() => screen.getByRole('status')).toHaveFocus();
  expect(screen.getByRole('status')).toHaveTextContent(text);
}

describe('TeamView taxi squad', () => {
  it('lists the taxi squad under the IR slot, one row per spot', async () => {
    renderTeam(team({ taxi: [taxiRow()] }));
    const rows = await taxiRows();
    expect(rows.map((row) => row.textContent?.slice(0, 4))).toEqual(['TAXI', 'TAXI']);
    expect(rows[0]).toHaveTextContent('Raheem Mostert');
    expect(rows[1]).toHaveTextContent(/^TAXIEmpty$/);
    expect(screen.getByText(/A rookie or second-year player can go on the taxi squad/)).toBeInTheDocument();
  });

  it('shows no taxi squad in a league without one', async () => {
    renderTeam(team(), { game: summary() });
    expect(within(await table()).queryByRole('rowgroup', { name: 'Taxi squad' })).not.toBeInTheDocument();
    expect(screen.queryByRole('button', { name: /to taxi/ })).not.toBeInTheDocument();
  });

  it('says so when nobody on the roster can go on the taxi squad', async () => {
    renderTeam(team({ taxi: [], taxi_eligible: [] }));
    await table();
    expect(screen.getByText('No one on your active roster can go on the taxi squad: only rookies and second-year players can.')).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: /to taxi/ })).not.toBeInTheDocument();
  });

  it('moves an eligible player to the taxi squad', async () => {
    const { api, user } = renderTeam(team({ taxi: [], taxi_eligible: [COOK.id] }), {},
      [{ method: 'POST', path: PLACE_PATH, reply: json(actionResult()) }]);
    await table();
    expect(screen.getAllByRole('button', { name: /to taxi/ })).toHaveLength(1);        // the eligible player only
    await user.click(screen.getByRole('button', { name: 'Move to taxi James Cook' }));
    expect(api.callsTo(PLACE_PATH, 'POST')[0].body).toEqual({ player_id: COOK.id, week: 5 });
    await expectStatus('Moved James Cook to the taxi squad.');
  });

  it('swaps with the one taxi player of a full squad without asking', async () => {
    const one = summary({ settings: { ...DYNASTY.settings, taxi: 1 } });
    const { api, user } = renderTeam(team({ taxi: [taxiRow()], taxi_eligible: [COOK.id] }), { game: one },
      [{ method: 'POST', path: PLACE_PATH, reply: json(actionResult()) }]);
    await table();
    expect(screen.queryByRole('button', { name: /^Move to taxi/ })).not.toBeInTheDocument();
    await user.click(screen.getByRole('button', { name: 'Swap to taxi James Cook, activating Raheem Mostert' }));
    expect(screen.queryByRole('dialog')).not.toBeInTheDocument();
    expect(api.callsTo(PLACE_PATH, 'POST')[0].body).toEqual({ player_id: COOK.id, swap: MOSTERT.id, week: 5 });
    await expectStatus('Moved James Cook to the taxi squad and activated Raheem Mostert.');
  });

  it('asks which taxi player comes up when the full squad has several', async () => {
    const irving = { ...MOSTERT, id: 301, name: 'Bucky Irving' };
    const { api, user } = renderTeam(team({ taxi: [taxiRow(), taxiRow(irving)], taxi_eligible: [COOK.id] }), {},
      [{ method: 'POST', path: PLACE_PATH, reply: json(actionResult()) }]);
    await table();
    await user.click(screen.getByRole('button', { name: 'Swap to taxi James Cook' }));
    const dialog = screen.getByRole('dialog', { name: 'Swap James Cook to the taxi squad' });
    expect(within(dialog).getByRole('button', { name: 'Swap' })).toBeDisabled();
    await user.click(within(dialog).getByRole('radio', { name: /Bucky Irving/ }));
    await user.click(within(dialog).getByRole('button', { name: 'Swap' }));
    await waitFor(() => expect(screen.queryByRole('dialog')).not.toBeInTheDocument());
    expect(api.callsTo(PLACE_PATH, 'POST')[0].body).toEqual({ player_id: COOK.id, swap: 301, week: 5 });
    await expectStatus('Moved James Cook to the taxi squad and activated Bucky Irving.');
  });

  it('activates at once when the roster has room', async () => {
    const { api, user } = renderTeam(team({ taxi: [taxiRow()] }), {}, [{ method: 'POST', path: ACTIVATE_PATH, reply: json(actionResult()) }]);
    await table();
    await user.click(screen.getByRole('button', { name: 'Activate Raheem Mostert' }));
    expect(api.callsTo(ACTIVATE_PATH, 'POST')[0].body).toEqual({ player_id: MOSTERT.id, week: 5 });
    await expectStatus('Activated Raheem Mostert.');
  });

  it('asks who to drop when the roster is full', async () => {
    const full = summary({ settings: { ...DYNASTY.settings, roster_size: 11 } });
    const { api, user } = renderTeam(team({ taxi: [taxiRow()] }), { game: full },
      [{ method: 'POST', path: ACTIVATE_PATH, reply: json(actionResult()) }]);
    await table();
    await user.click(screen.getByRole('button', { name: 'Activate Raheem Mostert' }));
    const dialog = screen.getByRole('dialog', { name: 'Activate Raheem Mostert' });
    expect(within(dialog).getByText('Taxi squad')).toBeInTheDocument();
    await user.click(within(dialog).getByRole('radio', { name: /James Cook/ }));
    await user.click(within(dialog).getByRole('button', { name: 'Activate and drop' }));
    await waitFor(() => expect(screen.queryByRole('dialog')).not.toBeInTheDocument());
    expect(api.callsTo(ACTIVATE_PATH, 'POST')[0].body).toEqual({ player_id: MOSTERT.id, drop: COOK.id, week: 5 });
    await expectStatus('Activated Raheem Mostert, dropping James Cook.');
  });

  it('drops a taxi player and says so', async () => {
    const { api, user } = renderTeam(team({ taxi: [taxiRow()] }), {}, [{ method: 'POST', path: DROP_PATH, reply: json(actionResult()) }]);
    await table();
    await user.click(screen.getByRole('button', { name: 'Drop Raheem Mostert' }));
    await user.click(screen.getByRole('button', { name: 'Yes, drop Raheem Mostert' }));
    expect(api.callsTo(DROP_PATH, 'POST')[0].body).toEqual({ player_id: MOSTERT.id, week: 5 });
    expect(await screen.findByText(/Dropped Raheem Mostert\./)).toBeInTheDocument();
  });

  it('shows a CPU team\'s taxi squad without actions', async () => {
    renderTeam(team({ team: teamRef(OPPONENT_TEAM_ID), taxi: [taxiRow()] }));
    expect((await taxiRows())[0]).toHaveTextContent('Raheem Mostert');
    expect(screen.queryByRole('button', { name: /Activate|Drop|to taxi/ })).not.toBeInTheDocument();
  });

  it('hides the taxi buttons while a lineup move is in progress', async () => {
    const { user } = renderTeam(team({ taxi: [taxiRow()], taxi_eligible: [COOK.id] }));
    await table();
    await user.click(screen.getByRole('button', { name: 'Move James Cook' }));
    expect(screen.queryByRole('button', { name: /^Activate|to taxi/ })).not.toBeInTheDocument();
  });

  describe('in the cut-down after a rookie draft', () => {
    // over the limit: 11 spots for a longer roster (the server counts the active roster only)
    const cutdown = summary({ ...DYNASTY, phase: 'cutdown', settings: { ...DYNASTY.settings, roster_size: 11 } });

    it('moves a rookie to the taxi squad as a cut', async () => {
      const { api, user } = renderTeam(team({ taxi: [], taxi_eligible: [COOK.id] }), { game: cutdown },
        [{ method: 'POST', path: PLACE_PATH, reply: json(actionResult()) }]);
      await table();
      await user.click(screen.getByRole('button', { name: 'Move to taxi James Cook' }));
      expect(api.callsTo(PLACE_PATH, 'POST')[0].body).toEqual({ player_id: COOK.id, week: 5 });
      await expectStatus('Moved James Cook to the taxi squad.');
    });

    it('swaps onto a full taxi squad as well', async () => {
      const full = summary({ ...cutdown, settings: { ...cutdown.settings, taxi: 1 } });
      const { api, user } = renderTeam(team({ taxi: [taxiRow()], taxi_eligible: [COOK.id] }), { game: full },
        [{ method: 'POST', path: PLACE_PATH, reply: json(actionResult()) }]);
      await table();
      await user.click(screen.getByRole('button', { name: 'Swap to taxi James Cook, activating Raheem Mostert' }));
      expect(api.callsTo(PLACE_PATH, 'POST')[0].body).toEqual({ player_id: COOK.id, swap: MOSTERT.id, week: 5 });
      await expectStatus('Moved James Cook to the taxi squad and activated Raheem Mostert.');
    });

    it('activates without asking for a drop: the roster is over the limit until the cut-down ends', async () => {
      const { api, user } = renderTeam(team({ taxi: [taxiRow()] }), { game: cutdown },
        [{ method: 'POST', path: ACTIVATE_PATH, reply: json(actionResult()) }]);
      await table();
      await user.click(screen.getByRole('button', { name: 'Activate Raheem Mostert' }));
      expect(screen.queryByRole('dialog')).not.toBeInTheDocument();
      expect(api.callsTo(ACTIVATE_PATH, 'POST')[0].body).toEqual({ player_id: MOSTERT.id, week: 5 });
      await expectStatus('Activated Raheem Mostert.');
    });

    it('says a stale taxi player blocks trades in the cut-down too', () => {
      expect(taxiBlockedText(summary({ ...cutdown, taxi_blocked: [MOSTERT] }))).toMatch(/^Activate Raheem Mostert from the taxi squad/);
    });
  });

  it('warns while a taxi player is past his second season', async () => {
    renderTeam(team({ taxi: [taxiRow()] }), { game: summary({ ...DYNASTY, taxi_blocked: [MOSTERT] }) });
    await table();
    expect(screen.getByText('Activate Raheem Mostert from the taxi squad to add, claim or trade: he is no longer a rookie or '
      + 'second-year player (or drop him).')).toHaveAttribute('role', 'status');
  });
});

describe('taxiBlockedText', () => {
  it('names every blocked player, and nothing outside the season', () => {
    const two = summary({ taxi_blocked: [MOSTERT, COOK] });
    expect(taxiBlockedText(two)).toBe('Activate Raheem Mostert and James Cook from the taxi squad to add, claim or trade: '
      + 'they are no longer rookies or second-year players (or drop them).');
    expect(taxiBlockedText(summary({ ...two, phase: 'complete' }))).toBeNull();
    expect(taxiBlockedText(summary())).toBeNull();                           // an answer without the field
  });
});

describe('TaxiField', () => {
  it('shows for a dynasty league only and reports the spots', async () => {
    const onChange = vi.fn();
    const { rerender } = render(<TaxiField mode="redraft" value={0} onChange={onChange} />);
    expect(screen.queryByLabelText('Taxi squad')).not.toBeInTheDocument();
    rerender(<TaxiField mode="dynasty" value={0} onChange={onChange} />);
    expect(within(screen.getByLabelText('Taxi squad')).getAllByRole('option').map((option) => option.textContent))
      .toEqual(['None', '1 spot', '2 spots', '3 spots', '4 spots', '5 spots']);
    await userEvent.setup().selectOptions(screen.getByLabelText('Taxi squad'), '3');
    expect(onChange).toHaveBeenCalledWith(3);
  });

  it('sends the spots for a dynasty league only', () => {
    expect([taxiBody('dynasty', 3), taxiBody('dynasty', 0), taxiBody('keeper', 3)]).toEqual([3, undefined, undefined]);
  });
});
