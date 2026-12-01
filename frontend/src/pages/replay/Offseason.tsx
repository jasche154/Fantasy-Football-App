/** Between seasons of a dynasty or keeper league: what the hub says around the screen, and which phases own the screen. */
import type { ReplayPhase, ReplaySummary } from '../../api/types';

/** Phases shown as one screen with no tabs: the draft room, choosing keepers, the cut-down roster. */
export const SCREEN_PHASES = ['draft', 'keepers', 'cutdown'] as const;

export function isScreenPhase(phase: ReplayPhase | undefined): phase is (typeof SCREEN_PHASES)[number] {
  return (SCREEN_PHASES as readonly (ReplayPhase | undefined)[]).includes(phase);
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
      <strong>{game.next_action.label}.</strong> After the rookie draft your roster is over its {game.settings.roster_size} spots.
      Drop players below: the {game.season} season starts as soon as it fits.
    </p>
  );
}
