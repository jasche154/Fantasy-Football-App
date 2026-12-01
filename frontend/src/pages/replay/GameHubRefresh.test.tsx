import { screen, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import type { ReplayPrepareStatus, ReplayRefreshResult, ReplaySummary } from '../../api/types';
import { json, mockFetch, type MockReply, type MockRoute } from '../../test/mockFetch';
import { META_ROUTE, renderWithProviders } from '../../test/render';
import { GAME_ID, seasons, summary } from './fixtures';
import { GameHub } from './GameHub';
import type { ReplayViewProps } from './shared';
import { REFRESH_POLL_MS } from './useRefresh';

function Probe({ version, isBusy }: ReplayViewProps) {
  return <p>screen{isBusy ? ' is busy' : `, version ${version}`}</p>;
}
vi.mock('./TeamView', () => ({ TeamView: (props: ReplayViewProps) => <Probe {...props} /> }));

const GAME_PATH = `/api/replay/games/${GAME_ID}`;
const REFRESH_PATH = `${GAME_PATH}/refresh`;
const SEASONS_PATH = '/api/replay/seasons';
const LIVE = summary({ season: 2026, kind: 'live', sim_from: 12, refresh: { allowed: true, reason: null } });
const LOCKED = summary({ season: 2026, kind: 'live', sim_from: 12, settings: { ...LIVE.settings, live_only: true },
  next_action: { step: 'refresh', label: 'Refresh for week 12' }, refresh: { allowed: true, reason: null } });
const AFTER = summary({ season: 2026, kind: 'live', sim_from: 13, week: 12, refresh: { allowed: true, reason: null } });

const running = (step: string | null = null): ReplayPrepareStatus => ({ season: 2026, status: 'running', step, error: null });

function answer(game: ReplaySummary, rest: Partial<ReplayRefreshResult> = {}): MockReply {
  return json({ game, events: [], refreshed: null, download: null, started: false, message: null, ...rest });
}

/** The first POST (download true), then the second (download false). */
function refreshRoute(first: MockReply, second?: MockReply): MockRoute {
  return { method: 'POST', path: REFRESH_PATH, reply: (request) => ((request.body as { download: boolean }).download ? first : second ?? first) };
}

function renderHub(game: ReplaySummary, routes: MockRoute[] = []) {
  const api = mockFetch([META_ROUTE, ...routes, { path: GAME_PATH, reply: json(game) }]);
  const view = renderWithProviders(<GameHub gameId={GAME_ID} view="team" />, { hash: `#/play?game=${GAME_ID}` });
  return { api, view, user: userEvent.setup() };
}

const scorebug = () => within(screen.getByRole('heading', { level: 1 }).closest('.scorebug') as HTMLElement);

beforeEach(() => {
  // Polls land at once instead of every two seconds.
  const realSetTimeout = window.setTimeout.bind(window);
  vi.spyOn(window, 'setTimeout').mockImplementation(((handler: TimerHandler, delay?: number, ...rest: unknown[]) =>
    realSetTimeout(handler, delay === REFRESH_POLL_MS ? 5 : delay, ...rest)) as typeof window.setTimeout);
});

describe('GameHub live refresh', () => {
  it('shows Refresh beside Play only when the league can refresh', async () => {
    renderHub(summary());
    await screen.findByRole('button', { name: 'Play week 5' });
    expect(scorebug().queryByRole('button', { name: 'Refresh' })).not.toBeInTheDocument();
  });

  it('pulls in new weeks at once and says which', async () => {
    const { api, user } = renderHub(LIVE, [refreshRoute(answer(AFTER, { refreshed: { from_week: 11, through: 12 } }))]);
    await screen.findByRole('button', { name: 'Play week 5' });
    await user.click(scorebug().getByRole('button', { name: 'Refresh' }));

    expect(await screen.findByText('Weeks 11-12 are in.')).toBeInTheDocument();
    expect(screen.getByText('Weeks 11-12 are in.').closest('[role="status"]')).not.toBeNull();
    expect(api.callsTo(REFRESH_PATH, 'POST').map((call) => call.body)).toEqual([{ download: true }]);
    expect(screen.getByText('screen, version 1')).toBeInTheDocument();
    expect(scorebug().getByText('2026 · simulated from week 13')).toBeInTheDocument();
  });

  it('turns the primary button into Refresh on a locked week, with no second button', async () => {
    const done = summary({ ...LOCKED, next_action: { step: 'play', label: 'Play week 12' } });
    const { api, user } = renderHub(LOCKED, [refreshRoute(answer(done, { refreshed: { from_week: 12, through: 12 } }))]);
    await screen.findByRole('button', { name: 'Refresh for week 12' });
    expect(scorebug().getAllByRole('button', { name: /Refresh/ })).toHaveLength(1);
    await user.click(screen.getByRole('button', { name: 'Refresh for week 12' }));

    expect(await screen.findByText('Week 12 is in.')).toBeInTheDocument();
    await vi.waitFor(() => expect(scorebug().getByRole('button', { name: 'Play week 12' })).toBeEnabled());
    expect(api.callsTo(`${GAME_PATH}/advance`, 'POST')).toHaveLength(0);
  });

  it('waits out a download, showing its progress, then refreshes', async () => {
    // The second progress check waits until the test has looked at the page.
    let finish: () => void = () => undefined;
    const held = new Promise<void>((resolve) => { finish = resolve; });
    let reads = 0;
    const { api, user } = renderHub(LOCKED, [
      refreshRoute(answer(LOCKED, { download: running(), started: true }), answer(AFTER, { refreshed: { from_week: 12, through: 12 } })),
      { path: SEASONS_PATH, reply: async () => {
        reads += 1;
        if (reads === 1) return json(seasons({ prepare: running('game_results') }));
        await held;
        return json(seasons({ prepare: { season: 2026, status: 'done', step: null, error: null } }));
      } },
    ]);
    await user.click(await screen.findByRole('button', { name: 'Refresh for week 12' }));
    expect(await screen.findByText('Checking for new NFL games: game results…')).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Refreshing…' })).toBeDisabled();
    finish();

    expect(await screen.findByText('Week 12 is in.')).toBeInTheDocument();
    expect(api.callsTo(REFRESH_PATH, 'POST').map((call) => call.body)).toEqual([{ download: true }, { download: false }]);
    expect(api.callsTo(SEASONS_PATH).length).toBeGreaterThanOrEqual(2);
  });

  it('says the server\'s reason when the download brought nothing new', async () => {
    const message = "Week 12's NFL games are not final yet.";
    const { user } = renderHub(LOCKED, [
      refreshRoute(answer(LOCKED, { download: running(), started: true }), answer(LOCKED, { message })),
      { path: SEASONS_PATH, reply: json(seasons({ prepare: { season: 2026, status: 'done', step: null, error: null } })) },
    ]);
    await user.click(await screen.findByRole('button', { name: 'Refresh for week 12' }));
    expect(await screen.findByText(message)).toBeInTheDocument();
    await vi.waitFor(() => expect(screen.getByRole('button', { name: 'Refresh for week 12' })).toBeEnabled());
  });

  it('adds what the download reported when it brought nothing new', async () => {
    const message = "Week 12's games are final, but its projections or injury reports are not loaded yet. Try again.";
    const { user } = renderHub(LOCKED, [
      refreshRoute(answer(LOCKED, { download: running(), started: true }), answer(LOCKED, { message })),
      { path: SEASONS_PATH, reply: json(seasons({ prepare: { season: 2026, status: 'done', step: null, error: 'downloads failed: player_stats 2026' } })) },
    ]);
    await user.click(await screen.findByRole('button', { name: 'Refresh for week 12' }));
    expect(await screen.findByText(`${message} The download reported: downloads failed: player_stats 2026.`)).toBeInTheDocument();
  });

  it('says when the download failed, with its error, and does not refresh', async () => {
    const { api, user } = renderHub(LOCKED, [
      refreshRoute(answer(LOCKED, { download: running(), started: true })),
      { path: SEASONS_PATH, reply: json(seasons({ prepare: { season: 2026, status: 'failed', step: 'game_results', error: 'HTTPError' } })) },
    ]);
    await user.click(await screen.findByRole('button', { name: 'Refresh for week 12' }));
    expect(await screen.findByText('Checking for new NFL games failed (game results: HTTPError). Try again.')).toBeInTheDocument();
    expect(api.callsTo(REFRESH_PATH, 'POST')).toHaveLength(1);
  });

  it('shows a refused refresh through the action error', async () => {
    const { user } = renderHub(LIVE, [refreshRoute(json({ detail: 'This league has played a simulated week.' }, 422))]);
    await screen.findByRole('button', { name: 'Play week 5' });
    await user.click(scorebug().getByRole('button', { name: 'Refresh' }));
    expect(await screen.findByRole('alert')).toHaveTextContent('This league has played a simulated week.');
  });

  it('locks Play and the screens while a download runs in a league that may still play', async () => {
    const { user } = renderHub(LIVE, [
      refreshRoute(answer(LIVE, { download: running(), started: true })),
      { path: SEASONS_PATH, reply: json(seasons({ prepare: running('results') })) },
    ]);
    await screen.findByRole('button', { name: 'Play week 5' });
    await user.click(scorebug().getByRole('button', { name: 'Refresh' }));

    expect(await screen.findByText('Checking for new NFL games: new results…')).toBeInTheDocument();
    expect(scorebug().getByRole('button', { name: 'Play week 5' })).toBeDisabled();
    expect(scorebug().getByRole('button', { name: 'Refreshing…' })).toBeDisabled();
    expect(screen.getByText('screen is busy')).toBeInTheDocument();
  });

  it("waits out another season's download, then asks for this league's own", async () => {
    const other: ReplayPrepareStatus = { season: 2019, status: 'running', step: 'adp', error: null };
    const replies = [answer(LOCKED, { download: other }), answer(LOCKED, { download: running(), started: true }),
      answer(AFTER, { refreshed: { from_week: 12, through: 12 } })];
    const { api, user } = renderHub(LOCKED, [
      { method: 'POST', path: REFRESH_PATH, reply: () => replies.shift() as MockReply },
      // The other season's import fails (not this league's news), then this league's own finishes.
      { path: SEASONS_PATH, reply: () => json(seasons({ prepare: replies.length === 2
        ? { season: 2019, status: 'failed', step: null, error: 'HTTPError' }
        : { season: 2026, status: 'done', step: null, error: null } })) },
    ]);
    await user.click(await screen.findByRole('button', { name: 'Refresh for week 12' }));

    expect(await screen.findByText('Week 12 is in.')).toBeInTheDocument();
    expect(api.callsTo(REFRESH_PATH, 'POST').map((call) => call.body)).toEqual([{ download: true }, { download: true }, { download: false }]);
  });

  it("asks for its own download after one it did not start, even for the same season", async () => {
    const replies = [answer(LOCKED, { download: running('adp') }), answer(LOCKED, { download: running(), started: true }),
      answer(AFTER, { refreshed: { from_week: 12, through: 12 } })];
    const { api, user } = renderHub(LOCKED, [
      { method: 'POST', path: REFRESH_PATH, reply: () => replies.shift() as MockReply },
      { path: SEASONS_PATH, reply: json(seasons({ prepare: { season: 2026, status: 'done', step: null, error: null } })) },
    ]);
    await user.click(await screen.findByRole('button', { name: 'Refresh for week 12' }));

    expect(await screen.findByText('Week 12 is in.')).toBeInTheDocument();
    expect(api.callsTo(REFRESH_PATH, 'POST').map((call) => call.body)).toEqual([{ download: true }, { download: true }, { download: false }]);
  });

  it('says so when its own download was overwritten by another season\u2019s before it was seen', async () => {
    const message = "Week 12's NFL games are not final yet.";
    const { user } = renderHub(LOCKED, [
      refreshRoute(answer(LOCKED, { download: running(), started: true }), answer(LOCKED, { message })),
      { path: SEASONS_PATH, reply: json(seasons({ prepare: { season: 2019, status: 'running', step: 'adp', error: null } })) },
    ]);
    await user.click(await screen.findByRole('button', { name: 'Refresh for week 12' }));
    expect(await screen.findByText(`${message} The download reported: its result was not seen.`)).toBeInTheDocument();
  });

  it('gives up when the progress checks keep failing', async () => {
    const { api, user } = renderHub(LOCKED, [
      refreshRoute(answer(LOCKED, { download: running(), started: true })),
      { path: SEASONS_PATH, reply: json({ detail: 'down' }, 500) },
    ]);
    await user.click(await screen.findByRole('button', { name: 'Refresh for week 12' }));

    expect(await screen.findByText("Couldn't check on the download. Try again.")).toBeInTheDocument();
    expect(api.callsTo(SEASONS_PATH)).toHaveLength(5);
    await vi.waitFor(() => expect(screen.getByRole('button', { name: 'Refresh for week 12' })).toBeEnabled());
  });

  it('stops polling when the game closes', async () => {
    const { api, view, user } = renderHub(LOCKED, [
      refreshRoute(answer(LOCKED, { download: running(), started: true })),
      { path: SEASONS_PATH, reply: json(seasons({ prepare: running('adp') })) },
    ]);
    await user.click(await screen.findByRole('button', { name: 'Refresh for week 12' }));
    await vi.waitFor(() => expect(api.callsTo(SEASONS_PATH).length).toBeGreaterThan(0));
    view.unmount();
    const reads = api.callsTo(SEASONS_PATH).length;
    await new Promise((resolve) => setTimeout(resolve, 60));
    expect(api.callsTo(SEASONS_PATH).length).toBeLessThanOrEqual(reads + 1);       // at most the one already in flight
    expect(api.callsTo(REFRESH_PATH, 'POST')).toHaveLength(1);
  });
});
