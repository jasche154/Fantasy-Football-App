import { screen, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { describe, expect, it, vi } from 'vitest';
import type { BriefingResponse } from '../../api/types';
import { json, mockFetch } from '../../test/mockFetch';
import { renderWithProviders } from '../../test/render';
import { BriefingCard } from './BriefingCard';

const BRIEFING: BriefingResponse = {
  league_id: 1, league: 'Family League', team: 'My Squad', season: 2026, week: 13, built_at: '2026-12-10T12:00:00Z',
  headline: 'Start Bijan Robinson: +13.5 projected points.',
  items: [
    { kind: 'matchup', text: 'Against Rival: 62% to win (112.6 projected to 101.2).', players: [], numbers: { win_chance: 62 } },
    { kind: 'lineup', text: "Start Bijan Robinson (19.9) over Ja'Marr Chase (6.4) at FLEX: +13.5 projected points.",
      players: [{ id: 2, name: 'Bijan Robinson' }], numbers: { gain: 13.5 } },
    { kind: 'waiver', text: 'Add Free Agent (WR): +2.0 lineup points over the rest of the season. Add him now.',
      players: [{ id: 9, name: 'Free Agent' }], numbers: { gain: 2 } },
  ],
};

describe('BriefingCard', () => {
  it('lists each item with its kind in words and opens the view that acts on it', async () => {
    mockFetch([{ path: '/api/my-team/1/briefing', reply: json(BRIEFING) }]);
    const onOpen = vi.fn();
    renderWithProviders(<BriefingCard leagueId={1} onOpen={onOpen} />);
    const card = await screen.findByRole('region', { name: 'This week' });
    expect(await within(card).findByText(BRIEFING.headline as string)).toBeInTheDocument();
    const items = within(within(card).getByRole('list')).getAllByRole('listitem');
    expect(items).toHaveLength(3);
    expect(items[0]).toHaveTextContent('Matchup');
    expect(within(items[0]).getByRole('link', { name: 'Open matchup' })).toHaveAttribute('href', '#/matchup');
    await userEvent.click(within(items[2]).getByRole('button', { name: 'Open waivers' }));
    expect(onOpen).toHaveBeenCalledWith('waivers');
    expect(within(card).getByText('Week 13 briefing')).toBeInTheDocument();
  });

  it('says so when there is nothing to do, and stays quiet when the briefing fails', async () => {
    mockFetch([{ path: '/api/my-team/1/briefing', reply: json({ ...BRIEFING, headline: null, items: [] }) }]);
    const { unmount } = renderWithProviders(<BriefingCard leagueId={1} onOpen={vi.fn()} />);
    expect(await screen.findByText(/Nothing to do this week/)).toBeInTheDocument();
    expect(screen.queryByRole('list')).not.toBeInTheDocument();
    unmount();
    mockFetch([{ path: '/api/my-team/1/briefing', reply: json({ detail: 'boom' }, 500) }]);
    renderWithProviders(<BriefingCard leagueId={1} onOpen={vi.fn()} />);
    expect(await screen.findByText("This week's briefing is unavailable right now.")).toBeInTheDocument();
  });
});
