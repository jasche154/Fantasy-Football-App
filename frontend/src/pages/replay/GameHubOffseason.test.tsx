import { screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { describe, expect, it, vi } from 'vitest';
import type { ReplaySummary } from '../../api/types';
import { json, mockFetch, type MockRoute } from '../../test/mockFetch';
import { META_ROUTE, renderWithProviders } from '../../test/render';
import { actionResult, GAME_ID, nextAction, record, summary, teamRef } from './fixtures';
import { GameHub } from './GameHub';
import type { ReplayView, ReplayViewProps } from './shared';

// The screens are other files' business: each is a probe naming itself.
const { probe } = vi.hoisted(() => ({ probe: (name: string) => () => `${name} screen` }));
vi.mock('./DraftView', () => ({ DraftView: probe('draft') }));
vi.mock('./KeepersView', () => ({ KeepersView: probe('keepers') }));
vi.mock('./TeamView', () => ({ TeamView: (props: ReplayViewProps) => <p>team screen, {props.game.phase}</p> }));
vi.mock('./MatchupView', () => ({ MatchupView: probe('matchup') }));
vi.mock('./PlayersView', () => ({ PlayersView: probe('players') }));
vi.mock('./TradesView', () => ({ TradesView: probe('trades') }));
vi.mock('./LeagueView', () => ({ LeagueView: probe('league') }));

const GAME_PATH = `/api/replay/games/${GAME_ID}`;
const NEXT_PATH = `${GAME_PATH}/next-season`;
const DYNASTY = { ...summary().settings, mode: 'dynasty' as const };

/** A finished 2023 dynasty season, the user third, 2024 ready to start. */
function finished(overrides: Partial<ReplaySummary> = {}): ReplaySummary {
  return summary({ phase: 'complete', week: 17, settings: DYNASTY, champion: teamRef(1), record: record({ place: 3 }), matchup: null,
    seasons_played: 1, next_action: { step: 'next_season', label: 'Start the 2024 offseason' },
    next_season: { season: 2024, available: true, reason: null }, ...overrides });
}

function renderHub(game: ReplaySummary, routes: MockRoute[] = [], view: ReplayView = 'team') {
  const api = mockFetch([META_ROUTE, ...routes, { path: GAME_PATH, reply: json(game) }]);
  renderWithProviders(<GameHub gameId={GAME_ID} view={view} />, { hash: `#/play?game=${GAME_ID}&view=${view}` });
  return { api, user: userEvent.setup() };
}

const primary = (name: string | RegExp) => screen.findByRole('button', { name });

describe('GameHub between seasons', () => {
  it('keeps the champion banner and starts the next season through the primary button', async () => {
    const rookieDraft = summary({ season: 2024, phase: 'draft', week: 0, settings: DYNASTY, matchup: null, seasons_played: 1,
      next_action: nextAction('pick'), draft: { kind: 'rookie', rounds: 4, linear: true } });
    let release = () => undefined as void;
    const { api, user } = renderHub(finished(), [{ method: 'POST', path: NEXT_PATH,
      reply: () => new Promise((resolve) => { release = () => resolve(json(actionResult(rookieDraft))); }) }]);
    expect(await screen.findByText(/won the 2023 championship/)).toBeInTheDocument();
    await user.click(await primary('Start the 2024 offseason'));
    expect(await primary('Starting the offseason…')).toBeDisabled();
    release();
    expect(await screen.findByText('draft screen')).toBeInTheDocument();
    expect(api.callsTo(NEXT_PATH, 'POST')).toHaveLength(1);
    expect(screen.getByRole('region', { name: 'Draft' })).toHaveFocus();
    expect(screen.queryByRole('navigation', { name: 'League sections' })).not.toBeInTheDocument();
  });

  const rookieDraft = (overrides: Partial<ReplaySummary> = {}) => summary({ season: 2024, phase: 'draft', week: 0,
    settings: DYNASTY, matchup: null, seasons_played: 1, next_action: nextAction('pick'), trades_open: true,
    draft: { kind: 'rookie', rounds: 4, linear: true }, ...overrides });

  it('reaches the Trades screen from the rookie draft room and comes back', async () => {
    renderHub(rookieDraft({ pending: { claims: 0, offers: 1 } }));
    expect(await screen.findByText('draft screen')).toBeInTheDocument();
    const nav = screen.getByRole('navigation', { name: 'Rookie draft' });
    expect(within(nav).getByRole('link', { name: 'Draft room' })).toHaveAttribute('aria-current', 'page');
    expect(within(nav).getByRole('link', { name: /^Trades1 ?offers to answer$/ })).toHaveAttribute('href', `#/play?game=${GAME_ID}&view=trades`);
    expect(screen.queryByRole('navigation', { name: 'League sections' })).not.toBeInTheDocument();
  });

  it('shows the Trades screen during a rookie draft when the URL asks for it', async () => {
    renderHub(rookieDraft(), [], 'trades');
    expect(await screen.findByText('trades screen')).toBeInTheDocument();
    expect(screen.getByRole('region', { name: 'Trades' })).toBeInTheDocument();
    const back = within(screen.getByRole('navigation', { name: 'Rookie draft' })).getByRole('link', { name: 'Draft room' });
    expect(back).toHaveAttribute('href', `#/play?game=${GAME_ID}&view=team`);
    expect(back).not.toHaveAttribute('aria-current');
  });

  it('takes "Make your pick" on the Trades screen of a rookie draft back to the draft room', async () => {
    const { user } = renderHub(rookieDraft({ next_action: nextAction('pick') }), [], 'trades');
    await screen.findByText('trades screen');
    window.location.hash = `#/play?game=${GAME_ID}&view=trades`;
    await user.click(screen.getByRole('button', { name: nextAction('pick').label }));
    expect(window.location.hash).toBe(`#/play?game=${GAME_ID}&view=team`);
  });

  it('keeps a startup or keeper draft as it was: the draft room alone, whatever the URL', async () => {
    renderHub(rookieDraft({ trades_open: false, draft: { kind: 'keeper', rounds: 15, linear: false } }), [], 'trades');
    expect(await screen.findByText('draft screen')).toBeInTheDocument();
    expect(screen.queryByRole('navigation')).not.toBeInTheDocument();
  });

  it('turns the button off and says why when the next season cannot be played yet', async () => {
    renderHub(finished({ next_season: { season: 2028, available: false, reason: 'The 2028 season has not been played or simulated yet.' } }));
    expect(await primary('Start the 2024 offseason')).toBeDisabled();
    expect(screen.getByText('The 2028 season has not been played or simulated yet.')).toBeInTheDocument();
    expect(screen.getByText(/won the 2023 championship/)).toBeInTheDocument();
  });

  it('shows a 503 from next-season as the action error', async () => {
    const { user } = renderHub(finished(), [{ method: 'POST', path: NEXT_PATH, reply: json({ detail: 'The 2024 season is not prepared.' }, 503) }]);
    await user.click(await primary('Start the 2024 offseason'));
    expect(await screen.findByRole('alert')).toHaveTextContent('The 2024 season is not prepared.');
    expect(screen.getByRole('button', { name: 'Start the 2024 offseason' })).toBeEnabled();
  });

  it('opens the keepers screen with no tabs, and the button takes focus there', async () => {
    const { user } = renderHub(summary({ season: 2024, phase: 'keepers', week: 0, matchup: null, seasons_played: 1,
      settings: { ...DYNASTY, mode: 'keeper' }, next_action: nextAction('keepers') }));
    expect(await screen.findByText('keepers screen')).toBeInTheDocument();
    expect(screen.queryByRole('navigation')).not.toBeInTheDocument();
    await user.click(screen.getByRole('button', { name: 'Choose your keepers' }));
    expect(screen.getByRole('region', { name: 'Keepers' })).toHaveFocus();
    expect(screen.getByText('Offseason', { selector: '.scorebug__week' })).toBeInTheDocument();
    expect(screen.getByText('Keeper · Season 2 · 2024 season · 12 teams · Half PPR')).toBeInTheDocument();
  });

  it('shows the cut-down notice above the roster and keeps the primary button off', async () => {
    renderHub(summary({ season: 2024, phase: 'cutdown', week: 0, matchup: null, settings: DYNASTY, seasons_played: 2,
      next_action: nextAction('cut') }));
    expect(await screen.findByText('team screen, cutdown')).toBeInTheDocument();
    const notice = screen.getByText('Cut 2 players.').closest('p');
    expect(notice).toHaveAttribute('role', 'status');
    expect(notice).toHaveTextContent(/over its 15 spots\. Drop players below: the 2024 season starts as soon as it fits\./);
    expect(screen.getByRole('button', { name: 'Cut 2 players' })).toBeDisabled();
    expect(screen.getByText('Dynasty · Season 3 · 2024 season · 12 teams · Half PPR')).toBeInTheDocument();
  });

  it('leaves a redraft league as it was: no next season, no type in the meta line', async () => {
    renderHub(summary({ phase: 'complete', champion: teamRef(1), matchup: null, next_action: nextAction('done') }));
    expect(await primary('Season complete')).toBeDisabled();
    expect(screen.getByText('2023 season · 12 teams · Half PPR')).toBeInTheDocument();
    await waitFor(() => expect(within(screen.getByRole('main')).queryByText(/can't be played yet/)).not.toBeInTheDocument());
  });
});
