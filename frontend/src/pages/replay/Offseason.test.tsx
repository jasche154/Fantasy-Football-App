/** The smaller multi-season pieces: draft titles, the Seasons page and the lobby's league type. */
import { screen, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { describe, expect, it } from 'vitest';
import type { ReplayDraft, ReplayDraftInfo } from '../../api/types';
import { json, mockFetch } from '../../test/mockFetch';
import { META_ROUTE, renderWithProviders } from '../../test/render';
import { DraftView } from './DraftView';
import { draftSummary, GAME_ID, gameListing, nextAction, seasons, summary, team, teamRef, TEAMS, USER_TEAM_ID, viewProps } from './fixtures';
import { LeagueView } from './LeagueView';
import { ReplayHome } from './ReplayHome';
import { TeamView } from './TeamView';

const GAME_PATH = `/api/replay/games/${GAME_ID}`;

/** The board in round 2, nothing left to show. */
const BOARD: ReplayDraft = {
  total: 0, limit: 50, offset: 0, results: [], phase: 'draft', on_the_clock: USER_TEAM_ID, is_user_turn: true, round: 2, overall: 16,
  rounds: 4, total_picks: 48, order: TEAMS, picks: [], roster: { QB: [], RB: [], WR: [], TE: [], K: [], DST: [] },
};

function renderDraft(draft: ReplayDraftInfo) {
  mockFetch([META_ROUTE, { path: `${GAME_PATH}/draft`, reply: json(BOARD) }]);
  renderWithProviders(<DraftView {...viewProps({ game: draftSummary({ draft }) })} />);
}

describe('draft titles', () => {
  it('names a rookie draft, its round of how many, and that the order never changes', async () => {
    renderDraft({ kind: 'rookie', rounds: 4, linear: true });
    expect(await screen.findByRole('heading', { level: 2, name: 'Rookie draft' })).toBeInTheDocument();
    expect(screen.getByText('Round 2 of 4')).toBeInTheDocument();
    expect(screen.getByText('The order is the same every round.')).toBeInTheDocument();
  });

  it('lists the user\'s picks still to make in a rookie draft, a traded one with the team it came from', async () => {
    const slot = (overall: number, owner: number, original: number) => ({
      overall, round: Math.ceil(overall / TEAMS.length), team: teamRef(owner), original_team: teamRef(original) });
    const board = { ...BOARD, slots: [slot(15, 1, 1), slot(16, USER_TEAM_ID, 2), slot(17, 3, USER_TEAM_ID), slot(20, USER_TEAM_ID, USER_TEAM_ID)] };
    mockFetch([META_ROUTE, { path: `${GAME_PATH}/draft`, reply: json(board) }]);
    renderWithProviders(<DraftView {...viewProps({ game: draftSummary({ draft: { kind: 'rookie', rounds: 4, linear: true } }) })} />);
    const n = TEAMS.length;
    const label = (overall: number) => `2.${String(overall - n).padStart(2, '0')}`;
    expect(await screen.findByText(`Your picks: ${label(16)} (via ${teamRef(2).name}), ${label(20)}.`)).toBeInTheDocument();
  });

  it('names a keeper draft', async () => {
    renderDraft({ kind: 'keeper', rounds: 15, linear: false });
    expect(await screen.findByRole('heading', { level: 2, name: 'Keeper draft' })).toBeInTheDocument();
    expect(screen.queryByText('The order is the same every round.')).not.toBeInTheDocument();
  });

  it('gives the startup draft no title, as before', async () => {
    renderDraft({ kind: 'startup', rounds: 15, linear: false });
    expect(await screen.findByText("You're on the clock")).toBeInTheDocument();
    expect(screen.queryByRole('heading', { level: 2, name: /draft$/ })).not.toBeInTheDocument();
  });
});

describe('the Seasons page', () => {
  const HISTORY = { results: [
    { season: 2024, champion: teamRef(USER_TEAM_ID), place: 1, wins: 11, losses: 3, ties: 0, points_for: 1612.4 },
    { season: 2023, champion: teamRef(1), place: 5, wins: 7, losses: 6, ties: 1, points_for: 1450 },
  ] };

  function renderLeague(seasonsPlayed: number) {
    const api = mockFetch([META_ROUTE, { path: `${GAME_PATH}/history`, reply: json(HISTORY) }]);
    renderWithProviders(<LeagueView {...viewProps({ game: summary({ seasons_played: seasonsPlayed }) })} />);
    return { api, user: userEvent.setup() };
  }

  it('lists each finished season, newest first', async () => {
    const { user } = renderLeague(2);
    await user.click(screen.getByRole('button', { name: 'Seasons' }));
    const table = await screen.findByRole('table', { name: 'Past seasons' });
    const [head, latest, older] = within(table).getAllByRole('row');
    expect(head).toHaveTextContent('SeasonChampionYour placeYour recordPoints for');
    expect(latest).toHaveTextContent('2024Your Team (you)1st11-31,612.40');
    expect(older).toHaveTextContent('2023Gridiron Ghosts5th7-6-11,450.00');
  });

  it('is not offered before a season is finished', () => {
    renderLeague(0);
    expect(screen.queryByRole('button', { name: 'Seasons' })).not.toBeInTheDocument();
  });
});

describe('the lobby', () => {
  it('shows a saved league\'s type when the listing has one, and nothing otherwise', async () => {
    mockFetch([META_ROUTE, { path: '/api/replay/seasons', reply: json(seasons()) }, { path: '/api/replay/games', reply: json({ results: [
      gameListing({ id: 1, name: 'Forever League', mode: 'dynasty', phase: 'keepers' }),
      gameListing({ id: 2, name: 'Old Faithful', mode: 'keeper', phase: 'cutdown' }),
      gameListing({ id: 3, name: 'Plain', mode: 'redraft' }),
      gameListing({ id: 4, name: 'Older Server' }),
    ] }) }]);
    renderWithProviders(<ReplayHome />, { hash: '#/replay' });
    const table = await screen.findByRole('table', { name: 'Your saved leagues' });
    const [dynasty, keeper, redraft, unknown] = within(table).getAllByRole('row').slice(1);
    expect(dynasty).toHaveTextContent('Forever League Dynasty');
    expect(dynasty).toHaveTextContent('Offseason · keepers');
    expect(keeper).toHaveTextContent('Old Faithful Keeper');
    expect(keeper).toHaveTextContent('Offseason · cut-down');
    expect(redraft).not.toHaveTextContent(/Dynasty|Keeper/);
    expect(unknown).not.toHaveTextContent(/Dynasty|Keeper/);
  });
});

describe('the cut-down roster', () => {
  it('offers the roster Drop buttons, with no week picker before week 1', async () => {
    mockFetch([META_ROUTE, { path: `${GAME_PATH}/team`, reply: json(team({ week: 0 })) }]);
    const game = summary({ phase: 'cutdown', week: 0, matchup: null, next_action: nextAction('cut') });
    renderWithProviders(<TeamView {...viewProps({ game })} />);
    expect(await screen.findByRole('button', { name: 'Drop Patrick Mahomes' })).toBeEnabled();
    expect(screen.queryByLabelText('Week')).not.toBeInTheDocument();
  });
});
