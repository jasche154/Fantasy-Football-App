/** Between seasons of a dynasty or keeper league: what the hub says around the screen, and which phases own the screen. */
import type { ReplayPhase, ReplaySummary } from '../../api/types';
import { Icon } from '../../components/Icon';
import { viewHash, type ReplayView } from './shared';

/** Phases shown as one screen with no tabs: the draft room, choosing keepers, the cut-down roster. */
export const SCREEN_PHASES = ['draft', 'keepers', 'cutdown'] as const;

export function isScreenPhase(phase: ReplayPhase | undefined): phase is (typeof SCREEN_PHASES)[number] {
  return (SCREEN_PHASES as readonly (ReplayPhase | undefined)[]).includes(phase);
}

/** A dynasty league's rookie draft, while the user may trade with the CPUs (players and picks, the draft's own too). */
export function isDraftTrading(game: ReplaySummary): boolean {
  return game.phase === 'draft' && game.draft?.kind === 'rookie' && game.trades_open;
}

/** During a rookie draft, in place of the tabs: the draft room and the Trades screen (offers to answer as a badge). */
export function DraftNav({ game, view }: { game: ReplaySummary; view: ReplayView }) {
  const isTrades = view === 'trades';
  const offers = game.pending.offers;
  return (
    <nav className="game-nav" aria-label="Rookie draft">
      <ul className="game-nav__list game-nav__list--pair">
        <li>
          <a className="game-nav__tab" href={viewHash(game.id, 'team')} aria-current={isTrades ? undefined : 'page'}>
            <Icon name="team" /><span className="game-nav__label">Draft room</span>
          </a>
        </li>
        <li>
          <a className="game-nav__tab" href={viewHash(game.id, 'trades')} aria-current={isTrades ? 'page' : undefined}>
            <Icon name="trade" /><span className="game-nav__label">Trades</span>
            {offers > 0 && <span className="game-nav__badge">{offers}<span className="sr-only"> {offers === 1 ? 'offer to answer' : 'offers to answer'}</span></span>}
          </a>
        </li>
      </ul>
    </nav>
  );
}

/** Beside the champion banner: why the next season can't start yet (the Start button is off meanwhile). */
export function NextSeasonNote({ game }: { game: ReplaySummary }) {
  const next = game.next_season;
  if (game.phase !== 'complete' || !next || next.available) return null;
  return <p className="hint replay-alert">{next.reason ?? `The ${next.season} season can't be played yet.`}</p>;
}

/** Over the roster limit after the rookie draft: the server's "Cut 2 players", above the roster whose Drop buttons do it. */
export function CutdownNotice({ game }: { game: ReplaySummary }) {
  if (game.phase !== 'cutdown') return null;
  return (
    <p className="notice replay-alert" role="status">
      <strong>{game.next_action.label}.</strong> After the rookie draft your roster is over its {game.settings.roster_size} spots.{' '}
      {(game.settings.taxi ?? 0) > 0 ? 'Drop players or move rookies and second-year players to the taxi squad below' : 'Drop players below'}:
      the {game.season} season starts as soon as it fits.
    </p>
  );
}
