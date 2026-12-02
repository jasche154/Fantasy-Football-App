import { screen, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { describe, expect, it, vi } from 'vitest';
import { json, mockFetch } from '../../test/mockFetch';
import { META_ROUTE, renderWithProviders } from '../../test/render';
import { actionResult, draftSummary, seasons } from './fixtures';
import { SetupForm } from './SetupForm';

const GAMES_PATH = '/api/replay/games';
const MODE_FIELDS = ['mode', 'rookie_rounds', 'rookie_order', 'ir_slots', 'keepers', 'keeper_cost'];

function renderForm() {
  const api = mockFetch([META_ROUTE, { path: '/api/replay/seasons', reply: json(seasons()) },
    { method: 'POST', path: GAMES_PATH, reply: json(actionResult(draftSummary({ id: 12 }))) }]);
  const onCreated = vi.fn();
  renderWithProviders(<SetupForm onCreated={onCreated} />);
  const user = userEvent.setup();
  const submit = async () => {
    await user.click(screen.getByRole('button', { name: 'Create league and draft' }));
    await vi.waitFor(() => expect(onCreated).toHaveBeenCalled());
    return api.callsTo(GAMES_PATH, 'POST')[0].body as Record<string, unknown>;
  };
  return { user, submit };
}

const leagueType = (name: string) => screen.getByRole('radio', { name: new RegExp(`^${name}`) });
const benchCount = () => within(screen.getByRole('group', { name: 'bench spots' })).getByText(/^\d+$/).textContent;

describe('SetupForm league type', () => {
  it('starts on Redraft, shows no multi-season fields and sends none of them', async () => {
    const { submit } = renderForm();
    await screen.findByLabelText('Season');
    expect(leagueType('Redraft')).toBeChecked();
    expect(screen.getByText('One season: draft, play it out, crown a champion.')).toBeInTheDocument();
    expect(screen.queryByLabelText('Rookie draft rounds')).not.toBeInTheDocument();
    expect(screen.queryByLabelText('Keepers per team')).not.toBeInTheDocument();
    const body = await submit();
    MODE_FIELDS.forEach((field) => expect(body).not.toHaveProperty(field));
  });

  it('Dynasty shows its own fields only and sends them', async () => {
    const { user, submit } = renderForm();
    await screen.findByLabelText('Season');
    await user.click(leagueType('Dynasty'));
    expect(screen.getByLabelText('Rookie draft rounds')).toHaveValue('4');
    expect(screen.getByLabelText('IR spots')).toHaveValue('1');
    expect(screen.getByRole('radio', { name: /^Reverse standings/ })).toBeChecked();
    expect(screen.queryByLabelText('Keepers per team')).not.toBeInTheDocument();
    expect(screen.queryByRole('group', { name: 'Keeper cost' })).not.toBeInTheDocument();
    expect(Array.from((screen.getByLabelText('Rookie draft rounds') as HTMLSelectElement).options, (o) => o.value)).toEqual(['3', '4', '5']);
    expect(Array.from((screen.getByLabelText('IR spots') as HTMLSelectElement).options, (o) => o.value)).toEqual(['1', '2', '3']);

    await user.selectOptions(screen.getByLabelText('Rookie draft rounds'), '5');
    await user.selectOptions(screen.getByLabelText('IR spots'), '3');
    await user.click(screen.getByRole('radio', { name: /^Lottery/ }));
    const body = await submit();
    expect(body).toMatchObject({ mode: 'dynasty', rookie_rounds: 5, rookie_order: 'lottery', ir_slots: 3 });
    expect(body).not.toHaveProperty('keepers');
    expect(body).not.toHaveProperty('keeper_cost');
  });

  it('Keeper shows keepers per team (1-6) and the cost, and sends only those', async () => {
    const { user, submit } = renderForm();
    await screen.findByLabelText('Season');
    await user.click(leagueType('Keeper'));
    expect(screen.queryByLabelText('Rookie draft rounds')).not.toBeInTheDocument();
    expect(screen.queryByLabelText('IR spots')).not.toBeInTheDocument();
    const keepers = screen.getByLabelText('Keepers per team') as HTMLSelectElement;
    expect(Array.from(keepers.options, (o) => o.value)).toEqual(['1', '2', '3', '4', '5', '6']);
    expect(keepers).toHaveValue('3');
    const cost = within(screen.getByRole('group', { name: 'Keeper cost' }));
    expect(cost.getByRole('radio', { name: /^Free/ })).toBeChecked();
    await user.selectOptions(keepers, '6');
    await user.click(cost.getByRole('radio', { name: /^Round cost/ }));
    const body = await submit();
    expect(body).toMatchObject({ mode: 'keeper', keepers: 6, keeper_cost: 'round' });
    ['rookie_rounds', 'rookie_order', 'ir_slots'].forEach((field) => expect(body).not.toHaveProperty(field));
  });

  it('starts a dynasty league on 15 bench spots without a change, and goes back to 6 for another type', async () => {
    const { user, submit } = renderForm();
    await screen.findByLabelText('Season');
    expect(screen.getByText(/9 starters \+ 6 bench = 15 roster spots/)).toBeInTheDocument();
    await user.click(leagueType('Dynasty'));
    expect(screen.getByText(/9 starters \+ 15 bench = 24 roster spots/)).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Dynasty lineup' })).toHaveAttribute('aria-pressed', 'true');   // not Custom
    await user.click(leagueType('Keeper'));
    expect(screen.getByText(/9 starters \+ 6 bench/)).toBeInTheDocument();
    await user.click(leagueType('Dynasty'));
    expect(await submit()).toMatchObject({ mode: 'dynasty', bench: 15 });
  });

  it('keeps a bench the user set through a change of league type, and a preset puts the dynasty default back', async () => {
    const { user, submit } = renderForm();
    await screen.findByLabelText('Season');
    await user.click(leagueType('Dynasty'));
    await user.click(screen.getByRole('button', { name: 'Custom' }));
    await user.click(screen.getByRole('button', { name: 'Fewer bench spots' }));
    expect(benchCount()).toBe('14');
    await user.click(leagueType('Redraft'));
    expect(benchCount()).toBe('10');
    await user.click(leagueType('Dynasty'));
    expect(benchCount()).toBe('14');
    await user.click(screen.getByRole('radio', { name: /^Superflex(?! \+ TE)/ }));
    await user.click(screen.getByRole('button', { name: 'Dynasty lineup' }));
    expect(screen.getByText(/10 starters \+ 15 bench = 25 roster spots/)).toBeInTheDocument();
    expect(await submit()).toMatchObject({ bench: 15 });
  });

  it('sends no bench for a dynasty league set to 6: the server default', async () => {
    const { user, submit } = renderForm();
    await screen.findByLabelText('Season');
    await user.click(leagueType('Dynasty'));
    await user.click(screen.getByRole('button', { name: 'Custom' }));
    const fewer = screen.getByRole('button', { name: 'Fewer bench spots' });
    for (let step = 0; step < 9; step += 1) await user.click(fewer);
    expect(benchCount()).toBe('6');
    expect(await submit()).not.toHaveProperty('bench');
  });

  it('lets a dynasty bench go to 18, and a bench past 10 falls back to 10 outside dynasty', async () => {
    const { user, submit } = renderForm();
    await screen.findByLabelText('Season');
    await user.click(leagueType('Dynasty'));
    await user.click(screen.getByRole('button', { name: 'Custom' }));
    const more = screen.getByRole('button', { name: 'More bench spots' });
    for (let step = 0; step < 3; step += 1) await user.click(more);
    expect(benchCount()).toBe('18');
    expect(more).toHaveAttribute('aria-disabled', 'true');

    await user.click(leagueType('Redraft'));
    expect(benchCount()).toBe('10');
    expect(screen.getByRole('button', { name: 'More bench spots' })).toHaveAttribute('aria-disabled', 'true');
    expect(await submit()).toMatchObject({ bench: 10 });
  });

  it('offers dynasty lineup presets that set the lineup and the TE premium', async () => {
    const { user, submit } = renderForm();
    await screen.findByLabelText('Season');
    await user.click(leagueType('Dynasty'));
    expect(screen.getByRole('radio', { name: /^1-QB/ })).toBeChecked();
    await user.click(screen.getByRole('radio', { name: /^Superflex \+ TE premium/ }));
    expect(screen.getByRole('radio', { name: /^Superflex \+ TE premium/ })).toBeChecked();
    expect(screen.getByRole('button', { name: 'Dynasty lineup' })).toHaveAttribute('aria-pressed', 'true');
    expect(screen.getByText(/chosen above \(Superflex \+ TE premium\)/)).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: 'Superflex' })).not.toBeInTheDocument();     // one superflex control
    expect(screen.getByLabelText('TE premium')).toHaveValue('0.5');
    const body = await submit();
    expect(body.starters).toEqual({ QB: 1, RB: 2, WR: 2, TE: 1, FLEX: 1, SUPERFLEX: 1, K: 1, DST: 1 });
    expect(body.scoring_rules).toEqual({ reception: 0.5, te_premium: 0.5, pass_td: 4, turnover: -2 });
  });

  it('starts a dynasty league with 4 taxi spots, sent without a change, and keeps None when the user picks it', async () => {
    const { user, submit } = renderForm();
    await screen.findByLabelText('Season');
    await user.click(leagueType('Dynasty'));
    expect(screen.getByLabelText('Taxi squad')).toHaveValue('4');
    await user.selectOptions(screen.getByLabelText('Taxi squad'), '0');
    await user.click(leagueType('Redraft'));
    await user.click(leagueType('Dynasty'));
    expect(screen.getByLabelText('Taxi squad')).toHaveValue('0');
    expect(await submit()).not.toHaveProperty('taxi');
  });

  it('sends the dynasty taxi default', async () => {
    const { user, submit } = renderForm();
    await screen.findByLabelText('Season');
    await user.click(leagueType('Dynasty'));
    expect(await submit()).toMatchObject({ mode: 'dynasty', taxi: 4 });
  });

  it('says which order Wednesday waivers settle in', async () => {
    renderForm();
    await screen.findByLabelText('Season');
    expect(screen.getByText(/the reverse of the draft order at first, and a team that wins a claim moves to the back/)).toBeInTheDocument();
  });
});
