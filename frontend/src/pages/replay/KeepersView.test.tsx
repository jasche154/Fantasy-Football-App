import { screen, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { describe, expect, it } from 'vitest';
import type { ReplayKeepers } from '../../api/types';
import { json, mockFetch } from '../../test/mockFetch';
import { META_ROUTE, renderWithProviders } from '../../test/render';
import { actionResult, draftSummary, GAME_ID, HILL, KELCE, MAHOMES, MCCAFFREY, playerRow, summary, viewProps } from './fixtures';
import { KeepersView } from './KeepersView';

const PATH = `/api/replay/games/${GAME_ID}/keepers`;

/** Four players, McCaffrey suggested; keep up to 2. */
function keepers(overrides: Partial<ReplayKeepers> = {}): ReplayKeepers {
  return {
    limit: 2, cost: 'round',
    results: [
      { ...playerRow(MCCAFFREY, { value: 912 }), cost_round: 1, kept: true },
      { ...playerRow(HILL, { value: 640 }), cost_round: 3, kept: false },
      { ...playerRow(MAHOMES), cost_round: 2, kept: false },
      { ...playerRow(KELCE), cost_round: 16, kept: false },
    ],
    ...overrides,
  };
}

function renderKeepers(data: ReplayKeepers = keepers()) {
  const api = mockFetch([META_ROUTE, { path: PATH, reply: json(data) },
    { method: 'POST', path: PATH, reply: json(actionResult(draftSummary({ draft: { kind: 'keeper', rounds: 15, linear: false } }))) }]);
  renderWithProviders(<KeepersView {...viewProps({ game: summary({ phase: 'keepers', season: 2024 }) })} />);
  return { api, user: userEvent.setup() };
}

const box = (name: string) => screen.getByRole('checkbox', { name: `Keep ${name}` });
const submitButton = () => screen.getByRole('button', { name: /start the draft$/ });

describe('KeepersView', () => {
  it('lists the roster with values and cost rounds, the suggested keepers ticked', async () => {
    renderKeepers();
    const table = await screen.findByRole('table', { name: 'Your roster: choose up to 2 keepers' });
    const rows = within(table).getAllByRole('row');
    expect(within(rows[0]).getByRole('columnheader', { name: 'Cost' })).toBeInTheDocument();
    expect(rows[1]).toHaveTextContent('Christian McCaffrey');
    expect(rows[1]).toHaveTextContent('912');
    expect(rows[1]).toHaveTextContent('Round 1');
    expect(rows[4]).toHaveTextContent('Round 16');
    expect(box('Christian McCaffrey')).toBeChecked();
    expect(box('Tyreek Hill')).not.toBeChecked();
    expect(screen.getByRole('status')).toHaveTextContent('1 of 2 kept');
    expect(screen.getByText(/costs the round he was drafted in/)).toBeInTheDocument();
  });

  it('has no cost column when keepers are free', async () => {
    renderKeepers(keepers({ cost: 'free', results: keepers().results.map((row) => ({ ...row, cost_round: null })) }));
    const table = await screen.findByRole('table');
    expect(within(table).queryByRole('columnheader', { name: 'Cost' })).not.toBeInTheDocument();
    expect(screen.getByText(/use up your first rounds/)).toBeInTheDocument();
  });

  it('turns submit off above the limit and sends the chosen ids in roster order', async () => {
    const { api, user } = renderKeepers();
    await screen.findByRole('table');
    await user.click(box('Travis Kelce'));
    await user.click(box('Tyreek Hill'));
    expect(screen.getByRole('status')).toHaveTextContent('3 of 2 kept: untick 1 player');
    expect(submitButton()).toBeDisabled();
    await user.click(box('Christian McCaffrey'));
    expect(screen.getByRole('status')).toHaveTextContent('2 of 2 kept');
    await user.click(screen.getByRole('button', { name: 'Keep 2 players and start the draft' }));
    expect(api.callsTo(PATH, 'POST')[0].body).toEqual({ player_ids: [HILL.id, KELCE.id] });
  });

  it('allows keeping no one', async () => {
    const { api, user } = renderKeepers();
    await screen.findByRole('table');
    await user.click(box('Christian McCaffrey'));
    expect(screen.getByRole('status')).toHaveTextContent('0 of 2 kept');
    await user.click(screen.getByRole('button', { name: 'Keep no one and start the draft' }));
    expect(api.callsTo(PATH, 'POST')[0].body).toEqual({ player_ids: [] });
  });
});
