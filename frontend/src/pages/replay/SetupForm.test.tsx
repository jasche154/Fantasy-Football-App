import { screen, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { describe, expect, it, vi } from 'vitest';
import type { ReplaySeasons } from '../../api/types';
import { json, mockFetch, type MockRoute } from '../../test/mockFetch';
import { META_ROUTE, renderWithProviders } from '../../test/render';
import { actionResult, draftSummary, readiness, seasons } from './fixtures';
import { SetupForm } from './SetupForm';

const SEASONS_PATH = '/api/replay/seasons';
const GAMES_PATH = '/api/replay/games';
const CREATED = draftSummary({ id: 12 });

function renderForm(routes: MockRoute[]) {
  const api = mockFetch([META_ROUTE, ...routes]);
  const onCreated = vi.fn();
  renderWithProviders(<SetupForm onCreated={onCreated} />);
  return { api, onCreated, user: userEvent.setup() };
}

describe('SetupForm', () => {
  it('creates a league with everything the user chose', async () => {
    const { api, onCreated, user } = renderForm([
      { path: SEASONS_PATH, reply: json(seasons()) },
      { method: 'POST', path: GAMES_PATH, reply: json(actionResult(CREATED)) },
    ]);
    await user.selectOptions(await screen.findByLabelText('Season'), '2022');
    await user.type(screen.getByLabelText('League name'), '  Throwback  ');
    await user.selectOptions(screen.getByLabelText('Teams'), '10');
    await user.selectOptions(screen.getByLabelText('Scoring'), 'ppr');
    await user.selectOptions(screen.getByLabelText('Draft slot'), '3');
    await user.click(screen.getByRole('radio', { name: /Free agency only/ }));
    await user.click(screen.getByRole('radio', { name: /Hard/ }));
    await user.click(screen.getByRole('button', { name: 'Create league and draft' }));

    await vi.waitFor(() => expect(onCreated).toHaveBeenCalledWith(CREATED));
    expect(api.callsTo(GAMES_PATH, 'POST')[0].body).toEqual({
      season: 2022, name: 'Throwback', teams: 10, scoring: 'ppr', draft_slot: 3, waiver_mode: 'none', difficulty: 'hard',
      playoff_end_week: 17,
    });
    // Playoff teams left at the size's default: the server applies its own default.
    expect(api.callsTo(GAMES_PATH, 'POST')[0].body).not.toHaveProperty('playoff_teams');
  });

  it('defaults to the newest ready season and a random slot, and can send a random season', async () => {
    const { api, onCreated, user } = renderForm([
      { path: SEASONS_PATH, reply: json(seasons()) },
      { method: 'POST', path: GAMES_PATH, reply: json(actionResult(CREATED)) },
    ]);
    const season = await screen.findByLabelText('Season');
    expect(season).toHaveValue('2023');
    expect(within(season).getAllByRole('option').map((option) => option.textContent)).toEqual(['2022', '2023', 'Random season']);
    expect(screen.getByLabelText('Draft slot')).toHaveValue('random');

    await user.selectOptions(season, 'random');
    // Every season has a week 17, so a random season is offered windows ending in weeks 16 and 17.
    const playoffs = screen.getByLabelText('Playoffs');
    expect(within(playoffs).getAllByRole('option').map((option) => (option as HTMLOptionElement).value)).toEqual(['16', '17']);
    await user.selectOptions(playoffs, '16');
    await user.click(screen.getByRole('button', { name: 'Create league and draft' }));
    await vi.waitFor(() => expect(onCreated).toHaveBeenCalled());
    // No name, draft_slot or playoff teams: the server names the league, draws the slot and applies the size's default.
    expect(api.callsTo(GAMES_PATH, 'POST')[0].body).toEqual({
      season: 'random', teams: 12, scoring: 'half', waiver_mode: 'wednesday', difficulty: 'normal', playoff_end_week: 16,
    });
  });

  it('drops a draft slot the smaller league no longer has', async () => {
    const { user } = renderForm([{ path: SEASONS_PATH, reply: json(seasons()) }]);
    await user.selectOptions(await screen.findByLabelText('Draft slot'), '12');
    await user.selectOptions(screen.getByLabelText('Teams'), '8');
    expect(screen.getByLabelText('Draft slot')).toHaveValue('random');
    expect(within(screen.getByLabelText('Draft slot')).getAllByRole('option')).toHaveLength(9);
  });

  it('offers every league size, and playoff teams that default by size and reset when the size changes', async () => {
    const { api, onCreated, user } = renderForm([
      { path: SEASONS_PATH, reply: json(seasons()) },
      { method: 'POST', path: GAMES_PATH, reply: json(actionResult(CREATED)) },
    ]);
    const teams = await screen.findByLabelText('Teams');
    const playoffTeams = screen.getByLabelText('Playoff teams');
    const values = (select: HTMLElement) => within(select).getAllByRole('option').map((option) => (option as HTMLOptionElement).value);
    expect(values(teams)).toEqual(['4', '6', '8', '10', '12', '14', '16']);
    expect(playoffTeams).toHaveValue('6');
    expect(within(playoffTeams).getByRole('option', { name: '6 teams (top 2 get a bye)' })).toBeInTheDocument();
    expect(within(playoffTeams).getByRole('option', { name: '7 teams (top 1 gets a bye)' })).toBeInTheDocument();
    expect(values(playoffTeams)).toEqual(['4', '5', '6', '7', '8']);

    await user.selectOptions(playoffTeams, '5');
    await user.selectOptions(teams, '16');
    expect(screen.getByLabelText('Playoff teams')).toHaveValue('8');
    await user.selectOptions(teams, '8');
    expect(screen.getByLabelText('Playoff teams')).toHaveValue('4');
    await user.selectOptions(teams, '4');
    expect(values(screen.getByLabelText('Playoff teams'))).toEqual(['4']);
    await user.selectOptions(teams, '6');
    expect(values(screen.getByLabelText('Playoff teams'))).toEqual(['4', '5', '6']);
    await user.selectOptions(screen.getByLabelText('Playoff teams'), '5');

    await user.click(screen.getByRole('button', { name: 'Create league and draft' }));
    await vi.waitFor(() => expect(onCreated).toHaveBeenCalled());
    expect(api.callsTo(GAMES_PATH, 'POST')[0].body).toMatchObject({ teams: 6, playoff_teams: 5 });
  });

  it('offers a week-18 championship only for a season that has a week 18', async () => {
    const short = { ...readiness(2020), last_week: 17 };
    const { api, onCreated, user } = renderForm([
      { path: SEASONS_PATH, reply: json(seasons({ results: [short, readiness(2023)] })) },
      { method: 'POST', path: GAMES_PATH, reply: json(actionResult(CREATED)) },
    ]);
    const playoffs = await screen.findByLabelText('Playoffs');
    expect(playoffs).toHaveValue('17');
    expect(within(playoffs).getAllByRole('option').map((option) => option.textContent))
      .toEqual(['Weeks 14-16 (final week 16)', 'Weeks 15-17 (final week 17)', 'Weeks 16-18 (final week 18)']);
    await user.selectOptions(playoffs, '18');

    await user.selectOptions(screen.getByLabelText('Season'), '2020');
    expect(within(screen.getByLabelText('Playoffs')).getAllByRole('option').map((option) => option.textContent))
      .toEqual(['Weeks 14-16 (final week 16)', 'Weeks 15-17 (final week 17)']);
    expect(screen.getByLabelText('Playoffs')).toHaveValue('17');
    await user.selectOptions(screen.getByLabelText('Playoffs'), '16');

    await user.click(screen.getByRole('button', { name: 'Create league and draft' }));
    await vi.waitFor(() => expect(onCreated).toHaveBeenCalled());
    expect(api.callsTo(GAMES_PATH, 'POST')[0].body).toMatchObject({ season: 2020, playoff_end_week: 16 });
  });

  it('labels the playoff windows with the weeks a 4-team bracket really plays', async () => {
    const { user } = renderForm([{ path: SEASONS_PATH, reply: json(seasons()) }]);
    await user.selectOptions(await screen.findByLabelText('Playoff teams'), '4');
    const playoffs = screen.getByLabelText('Playoffs');
    expect(playoffs).toHaveValue('17');
    expect(within(playoffs).getByRole('option', { selected: true })).toHaveTextContent('Weeks 16-17 (final week 17)');
    expect(within(playoffs).getAllByRole('option').map((option) => option.textContent))
      .toEqual(['Weeks 15-16 (final week 16)', 'Weeks 16-17 (final week 17)', 'Weeks 17-18 (final week 18)']);
  });

  it('shows why a league could not be created', async () => {
    const { onCreated, user } = renderForm([
      { path: SEASONS_PATH, reply: json(seasons()) },
      { method: 'POST', path: GAMES_PATH, reply: json({ detail: 'The 2023 season is not prepared yet.' }, 503) },
    ]);
    await user.click(await screen.findByRole('button', { name: 'Create league and draft' }));
    expect(await screen.findByRole('alert')).toHaveTextContent('The 2023 season is not prepared yet.');
    expect(onCreated).not.toHaveBeenCalled();
  });

  it('points at Prepare when no season is ready, and credits the ADP source', async () => {
    renderForm([{ path: SEASONS_PATH, reply: json(seasons({ results: [readiness(2023, false), readiness(2024, false)] })) }]);
    expect(await screen.findByText(/No season is ready to play yet\. Prepare one with a button below/)).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Create league and draft' })).toBeDisabled();
    expect(screen.getByRole('button', { name: 'Prepare 2023 data' })).toBeEnabled();
    expect(screen.getByText(/downloads its results, ADP and projections, which takes about a minute/)).toBeInTheDocument();
    expect(screen.getByText('ADP: Fantasy Football Calculator')).toBeInTheDocument();
    expect(screen.getByRole('radio', { name: /Normal/ })).toBeChecked();
  });

  it('asks again when the server was briefly busy, and never reports another season as prepared', async () => {
    const realSetTimeout = window.setTimeout.bind(window);
    vi.spyOn(window, 'setTimeout').mockImplementation(((handler: TimerHandler, delay?: number, ...rest: unknown[]) =>
      realSetTimeout(handler, delay === 3000 ? 5 : delay, ...rest)) as typeof window.setTimeout);
    const old = { season: 2019, status: 'done' as const, step: null, error: null };       // the last import on record
    const posts = [json({ season: 2024, status: 'running', step: null, error: null, busy: true }),
      json({ season: 2024, status: 'running', step: 'starting', error: null })];
    let started = false;
    const { api, user } = renderForm([
      { path: SEASONS_PATH, reply: () => json(started
        ? seasons({ results: [readiness(2022), readiness(2023), readiness(2024)], prepare: { season: 2024, status: 'done', step: null, error: null } })
        : seasons({ prepare: old })) },
      { method: 'POST', path: `${SEASONS_PATH}/2024/prepare`, reply: () => { const reply = posts.shift()!; started = posts.length === 0; return reply; } },
    ]);
    await user.click(await screen.findByRole('button', { name: 'Prepare 2024 data' }));

    expect(await screen.findByText('2024 is prepared.')).toBeInTheDocument();
    expect(api.callsTo(`${SEASONS_PATH}/2024/prepare`, 'POST')).toHaveLength(2);
    expect(screen.queryByText('2019 is prepared.')).not.toBeInTheDocument();
  });

  it('says the server is busy between tries and gives up with an error, never the last import as done', async () => {
    const realSetTimeout = window.setTimeout.bind(window);
    vi.spyOn(window, 'setTimeout').mockImplementation(((handler: TimerHandler, delay?: number, ...rest: unknown[]) =>
      realSetTimeout(handler, delay === 3000 ? 5 : delay, ...rest)) as typeof window.setTimeout);
    let release: () => void = () => undefined;
    const held = new Promise<void>((resolve) => { release = resolve; });
    let posts = 0;
    const { api, user } = renderForm([
      { path: SEASONS_PATH, reply: json(seasons({ prepare: { season: 2019, status: 'done', step: null, error: null } })) },
      { method: 'POST', path: `${SEASONS_PATH}/2024/prepare`, reply: async () => {
        posts += 1;
        if (posts === 2) await held;                         // hold the second try: the page is between tries
        return json({ season: 2024, status: 'running', step: null, error: null, busy: true });
      } },
    ]);
    await user.click(await screen.findByRole('button', { name: 'Prepare 2024 data' }));

    expect(await screen.findByText('The server is busy for a moment. Trying again…')).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Prepare 2024 data' })).toBeDisabled();       // no second loop
    expect(screen.queryByText('2019 is prepared.')).not.toBeInTheDocument();
    release();

    expect(await screen.findByText('The server is still busy. Try again in a minute.')).toBeInTheDocument();
    expect(api.callsTo(`${SEASONS_PATH}/2024/prepare`, 'POST')).toHaveLength(10);
    expect(screen.queryByText('2019 is prepared.')).not.toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Prepare 2024 data' })).toBeEnabled();
  });

  it('prepares a season, polls its progress and then offers it', async () => {
    // Polls land at once instead of every few seconds.
    const realSetTimeout = window.setTimeout.bind(window);
    vi.spyOn(window, 'setTimeout').mockImplementation(((handler: TimerHandler, delay?: number, ...rest: unknown[]) =>
      realSetTimeout(handler, delay === 3000 ? 5 : delay, ...rest)) as typeof window.setTimeout);
    const running = (step: string): ReplaySeasons => seasons({ prepare: { season: 2024, status: 'running', step, error: null } });
    const replies: ReplaySeasons[] = [
      seasons(),
      running('adp'),
      running('projections'),
      seasons({ results: [readiness(2022), readiness(2023), readiness(2024)], prepare: { season: 2024, status: 'done', step: null, error: null } }),
    ];
    let reads = 0;
    const { api, user } = renderForm([
      { path: SEASONS_PATH, reply: () => json(replies[Math.min(reads++, replies.length - 1)]) },
      { method: 'POST', path: `${SEASONS_PATH}/2024/prepare`, reply: json({ season: 2024, status: 'running', step: 'starting', error: null }) },
    ]);
    await user.click(await screen.findByRole('button', { name: 'Prepare 2024 data' }));

    expect(await screen.findByText('Preparing 2024: ADP…')).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Prepare 2024 data' })).toBeDisabled();
    expect(await screen.findByText('Preparing 2024: projections…')).toBeInTheDocument();
    expect(await screen.findByText('2024 is prepared.')).toBeInTheDocument();
    expect(screen.getByRole('option', { name: '2024' })).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: 'Prepare 2024 data' })).not.toBeInTheDocument();
    expect(api.callsTo(`${SEASONS_PATH}/2024/prepare`, 'POST')).toHaveLength(1);
    expect(api.callsTo(SEASONS_PATH)).toHaveLength(4);
  });

  it('keeps the form and keeps polling when one progress check fails', async () => {
    let reads = 0;
    // Polls land at once, except the one after the failure, which waits long enough to look at the page.
    const realSetTimeout = window.setTimeout.bind(window);
    vi.spyOn(window, 'setTimeout').mockImplementation(((handler: TimerHandler, delay?: number, ...rest: unknown[]) =>
      realSetTimeout(handler, delay === 3000 ? (reads === 3 ? 300 : 5) : delay, ...rest)) as typeof window.setTimeout);
    const running = (step: string): ReplaySeasons => seasons({ prepare: { season: 2024, status: 'running', step, error: null } });
    const done = seasons({ results: [readiness(2022), readiness(2023), readiness(2024)], prepare: { season: 2024, status: 'done', step: null, error: null } });
    const replies = [json(seasons()), json(running('adp')), json({ detail: 'busy' }, 500), json(running('projections')), json(done)];
    const { user } = renderForm([
      { path: SEASONS_PATH, reply: () => replies[Math.min(reads++, replies.length - 1)] },
      { method: 'POST', path: `${SEASONS_PATH}/2024/prepare`, reply: json({ season: 2024, status: 'running', step: 'starting', error: null }) },
    ]);
    await user.click(await screen.findByRole('button', { name: 'Prepare 2024 data' }));
    expect(await screen.findByText("Couldn't check the progress just now. Trying again…")).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Create league and draft' })).toBeInTheDocument();
    expect(screen.queryByRole('alert')).not.toBeInTheDocument();

    expect(await screen.findByText('2024 is prepared.')).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Create league and draft' })).toBeInTheDocument();
  });

  it('offers FAAB bidding between the other waiver modes and sends it', async () => {
    const { api, onCreated, user } = renderForm([
      { path: SEASONS_PATH, reply: json(seasons()) },
      { method: 'POST', path: GAMES_PATH, reply: json(actionResult(CREATED)) },
    ]);
    const waivers = within(await screen.findByRole('group', { name: 'Waivers' }));
    expect(waivers.getAllByRole('radio').map((radio) => (radio as HTMLInputElement).value)).toEqual(['wednesday', 'faab', 'none']);
    await user.click(waivers.getByRole('radio', { name: /FAAB bidding.*\$100/ }));
    await user.click(screen.getByRole('button', { name: 'Create league and draft' }));
    await vi.waitFor(() => expect(onCreated).toHaveBeenCalled());
    expect(api.callsTo(GAMES_PATH, 'POST')[0].body).toMatchObject({ waiver_mode: 'faab' });
  });

  it('names the snap counts step while it runs', async () => {
    renderForm([{ path: SEASONS_PATH, reply: json(seasons({ prepare: { season: 2022, status: 'running', step: 'snaps', error: null } })) }]);
    expect(await screen.findByText('Preparing 2022: snap counts…')).toBeInTheDocument();
  });

  it('reports a failed import and lets the user try again', async () => {
    renderForm([{ path: SEASONS_PATH, reply: json(seasons({ prepare: { season: 2024, status: 'failed', step: null, error: 'HistoryError' } })) }]);
    expect(await screen.findByText('Preparing 2024 failed (HistoryError). Try again.')).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Prepare 2024 data' })).toBeEnabled();
  });
});

describe('SetupForm injury reports', () => {
  it('offers injury reports for a ready season without them, and names the step while it runs', async () => {
    const untagged = { ...readiness(2022), injury_weeks: 0 };
    const replies = [
      seasons({ results: [untagged, readiness(2023), readiness(2024, false)] }),
      seasons({ results: [untagged, readiness(2023), readiness(2024, false)], prepare: { season: 2022, status: 'running', step: 'injuries', error: null } }),
    ];
    let reads = 0;
    const { api, user } = renderForm([
      { path: SEASONS_PATH, reply: () => json(replies[Math.min(reads++, replies.length - 1)]) },
      { method: 'POST', path: `${SEASONS_PATH}/2022/prepare`, reply: json({ season: 2022, status: 'running', step: 'starting', error: null }) },
    ]);
    expect(await screen.findByText('Ready to play, but without injury reports. Adding them takes a few seconds.')).toBeInTheDocument();
    expect(screen.getByRole('option', { name: '2022' })).toBeInTheDocument();          // still playable
    expect(screen.queryByRole('button', { name: 'Add 2023 injury reports' })).not.toBeInTheDocument();
    await user.click(screen.getByRole('button', { name: 'Add 2022 injury reports' }));
    expect(api.callsTo(`${SEASONS_PATH}/2022/prepare`, 'POST')).toHaveLength(1);
    expect(await screen.findByText('Preparing 2022: injury reports…')).toBeInTheDocument();
  });
});
