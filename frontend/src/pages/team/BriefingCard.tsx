import { getBriefing } from '../../api/data';
import type { BriefingItem } from '../../api/types';
import { AsyncView } from '../../components/AsyncView';
import { Card } from '../../components/Card';
import { Skeleton } from '../../components/StatusViews';
import { useAsync } from '../../hooks/useAsync';
import { buildHash, paths } from '../../router/routes';

/** The My Team views an item can open; matchup items link to the Matchup page instead. */
export type BriefingView = 'lineup' | 'waivers' | 'trades';

const KIND: Record<BriefingItem['kind'], { label: string; view?: BriefingView; action?: string }> = {
  matchup: { label: 'Matchup' },
  lineup: { label: 'Lineup', view: 'lineup', action: 'Open lineup' },
  alert: { label: 'Alert', view: 'lineup', action: 'Open lineup' },
  waiver: { label: 'Waiver', view: 'waivers', action: 'Open waivers' },
  trade: { label: 'Trade', view: 'trades', action: 'Open trades' },
};

function ItemAction({ item, onOpen }: { item: BriefingItem; onOpen: (view: BriefingView) => void }) {
  const kind = KIND[item.kind];
  if (item.kind === 'matchup') return <a className="briefing__action" href={buildHash(paths.matchup)}>Open matchup</a>;
  if (!kind.view) return null;
  const view = kind.view;
  return <button type="button" className="linklike briefing__action" onClick={() => onOpen(view)}>{kind.action}</button>;
}

/** "This week": the stored weekly briefing for one league (built in the background, so it opens instantly). */
export function BriefingCard({ leagueId, onOpen }: { leagueId: number; onOpen: (view: BriefingView) => void }) {
  const briefing = useAsync((signal) => getBriefing(leagueId, signal), [leagueId]);
  return (
    <Card title="This week" className="briefing"
      eyebrow={briefing.data ? `Week ${briefing.data.week} briefing` : 'Weekly briefing'}>
      <AsyncView state={briefing} loading={<Skeleton lines={3} label="Loading this week's briefing…" />}
        renderError={() => <p className="hint">This week's briefing is unavailable right now.</p>}>
        {(data) => (
          <>
            {data.headline && <p className="briefing__headline">{data.headline}</p>}
            {data.items.length === 0 ? (
              <p className="hint">Nothing to do this week: your lineup is set and no move clears the bar.</p>
            ) : (
              <ul className="briefing__list">
                {data.items.map((item, index) => (
                  <li key={`${item.kind}-${index}`} className={`briefing__item briefing__item--${item.kind}`}>
                    <span className="status-badge">{KIND[item.kind].label}</span>
                    <span className="briefing__text">{item.text}</span>
                    <ItemAction item={item} onOpen={onOpen} />
                  </li>
                ))}
              </ul>
            )}
          </>
        )}
      </AsyncView>
    </Card>
  );
}
