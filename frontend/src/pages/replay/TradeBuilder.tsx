import { useState } from 'react';
import { counterReplayOffer, evaluateReplayTrade, getReplayTeam, proposeReplayTrade } from '../../api/replay';
import type { ReplayIrRow, ReplayOffer, ReplayPendingOffer, ReplayPickRef, ReplayRosterRow, ReplaySummary, ReplayTaxiRow, ReplayTradeBody, ReplayVerdict } from '../../api/types';
import { AsyncView } from '../../components/AsyncView';
import { Skeleton, TableSkeleton } from '../../components/StatusViews';
import { useAsync } from '../../hooks/useAsync';
import { useDebouncedValue } from '../../hooks/useDebouncedValue';
import { formatInteger } from '../../lib/format';
import { DealNames, DropPicker, ManagerQuote, overLimit, pickIds, playerIds, TeamNeeds, toggleId, TradeVerdictView, type TradeActions } from './TradeParts';
import { ReplayOutlookChip, ReplayPlayerCell, TeamSelect } from './shared';

const EVALUATE_DELAY_MS = 300;
const PROPOSE_KEY = 'propose';

/** Both teams' IR players are listed and tradable. */
type PickerRow = ReplayRosterRow | ReplayIrRow | ReplayTaxiRow;

/** Why he can't be in a deal with the user (the rules in backend/services/replay_trades.py), or null. */
function blockedReason(row: PickerRow): string | null {
  return row.trade_locked ? 'traded in the last two weeks' : null;
}

function tradableIds(rows: readonly PickerRow[], ids: readonly number[]): number[] {
  return ids.filter((id) => rows.some((row) => row.player.id === id && blockedReason(row) === null));
}

interface RosterPickerProps {
  title: string;
  caption: string;
  /** "Give" or "Get": the start of each checkbox's name. */
  verb: string;
  rows: readonly PickerRow[];
  selected: readonly number[];
  max: number;
  /** Picks already ticked on this side: they count toward `max` too. */
  taken?: number;
  onToggle: (playerId: number) => void;
  openPlayer: (playerId: number) => void;
}

/** One roster with a checkbox per player; trade-locked players and a full side can't be ticked. */
function RosterPicker({ title, caption, verb, rows, selected, max, taken = 0, onToggle, openPlayer }: RosterPickerProps) {
  const count = selected.length + taken;
  return (
    <div>
      <h3 className="replay-trade__title">{title} <span className="replay-trade__count">{count} of {max}</span></h3>
      <div className="table-wrap">
        <table className="data-table data-table--compact">
          <caption className="sr-only">{caption}</caption>
          <thead>
            <tr>
              <th scope="col"><span className="sr-only">{verb}</span></th>
              <th scope="col">Player</th>
              <th scope="col" className="num">Value</th>
            </tr>
          </thead>
          <tbody>
            {rows.map((row) => {
              const { player } = row;
              const reason = blockedReason(row);
              const isChecked = selected.includes(player.id);
              return (
                <tr key={player.id}>
                  <td>
                    <input type="checkbox" checked={isChecked} disabled={reason !== null || (!isChecked && count >= max)}
                      aria-label={`${verb} ${player.name}${reason ? ` (can't be traded: ${reason})` : ''}`} onChange={() => onToggle(player.id)} />
                  </td>
                  <td className="td--player">
                    <ReplayPlayerCell player={player} info={{ out: row.out, trade_locked: row.trade_locked, buzz: row.buzz }} onOpen={openPlayer} />
                    {row.slot === 'IR' && <span className="status-badge status-badge--missing">On IR</span>}
                    {row.news && <p className="hint">{row.news.text}</p>}
                  </td>
                  <td className="num">{formatInteger(row.value)}</td>
                </tr>
              );
            })}
          </tbody>
        </table>
      </div>
    </div>
  );
}

interface PickPickerProps {
  caption: string;
  verb: string;
  picks: readonly ReplayPickRef[];
  selected: readonly number[];
  /** Nothing more can be ticked: the side is full. */
  isFull: boolean;
  onToggle: (pickId: number) => void;
}

/** One team's tradeable rookie draft picks (dynasty leagues), ticked like players; nothing when it has none. */
function PickPicker({ caption, verb, picks, selected, isFull, onToggle }: PickPickerProps) {
  if (picks.length === 0) return null;
  return (
    <div className="table-wrap">
      <table className="data-table data-table--compact">
        <caption className="sr-only">{caption}</caption>
        <thead>
          <tr>
            <th scope="col"><span className="sr-only">{verb}</span></th>
            <th scope="col">Pick</th>
            <th scope="col" className="num">Value</th>
          </tr>
        </thead>
        <tbody>
          {picks.map((pick) => {
            const isChecked = selected.includes(pick.id);
            return (
              <tr key={pick.id}>
                <td>
                  <input type="checkbox" checked={isChecked} disabled={!isChecked && isFull}
                    aria-label={`${verb} ${pick.label}`} onChange={() => onToggle(pick.id)} />
                </td>
                <td>{pick.label}</td>
                <td className="num">{formatInteger(pick.value)}</td>
              </tr>
            );
          })}
        </tbody>
      </table>
    </div>
  );
}

/** The ids still in `picks` (a pick traded away since it was ticked drops out). */
function heldPicks(picks: readonly ReplayPickRef[], ids: readonly number[]): number[] {
  return ids.filter((id) => picks.some((pick) => pick.id === id));
}

interface TradeBuilderProps {
  game: ReplaySummary;
  version: number;
  /** The user's roster now. */
  roster: readonly ReplayRosterRow[];
  /** The user's IR players now. */
  ir: readonly ReplayIrRow[];
  /** The user's taxi squad now (dynasty leagues): tradeable like anyone he holds. */
  taxi?: readonly ReplayTaxiRow[];
  maxPlayers: number;
  /** Every team's tradeable rookie draft picks (dynasty leagues; empty elsewhere). */
  picks: readonly ReplayPickRef[];
  /** A CPU offer being countered: the builder starts from its deal and sends the user's version back. */
  counterTo: ReplayPendingOffer | null;
  onCounterDone: () => void;
  /** From the URL (with=TEAM, want=PLAYER) when another screen links here. */
  initialPartner: number | null;
  initialWant: number | null;
  actions: TradeActions;
  openPlayer: (playerId: number) => void;
}

/** Pick a partner and players from both rosters; the verdict follows the selection, then propose it. */
export function TradeBuilder({ game, version, roster, ir, taxi = [], maxPlayers, picks, counterTo, onCounterDone, initialPartner, initialWant, actions, openPlayer }: TradeBuilderProps) {
  const partners = game.teams.filter((team) => !team.is_user);
  const linked = partners.find((team) => team.team_id === (counterTo?.from_team.team_id ?? initialPartner));
  const [partnerId, setPartnerId] = useState(linked?.team_id ?? partners[0]?.team_id ?? 0);
  // A counter starts from the CPU's offer, written from its side: the user gives its "get" for its "give".
  const [give, setGive] = useState<number[]>(counterTo ? playerIds(counterTo.get) : []);
  const [get, setGet] = useState<number[]>(counterTo ? playerIds(counterTo.give) : linked && initialWant !== null ? [initialWant] : []);
  const [givePicks, setGivePicks] = useState<number[]>(counterTo ? pickIds(counterTo.get_picks) : []);
  const [getPicks, setGetPicks] = useState<number[]>(counterTo ? pickIds(counterTo.give_picks) : []);
  const [picked, setPicked] = useState<number[]>([]);
  // The linked player, until a trade with his manager goes through: then his roster reloads without him, and
  // that is no news.
  const [linkedWant, setLinkedWant] = useState(initialWant);
  const [declined, setDeclined] = useState<ReplayVerdict | null>(null);
  const [counter, setCounter] = useState<ReplayOffer | null>(null);
  const [reply, setReply] = useState<string | null>(null);
  const theirs = useAsync((signal) => getReplayTeam(game.id, { team_id: partnerId }, signal), [game.id, partnerId, version]);
  const partner = partners.find((team) => team.team_id === partnerId)?.name ?? 'That team';
  // While another partner's roster loads, the previous one must not be offered.
  const theirRows: PickerRow[] = theirs.data?.team.team_id === partnerId
    ? [...theirs.data.results, ...theirs.data.ir, ...(theirs.data.taxi ?? [])] : [];

  const myRows: PickerRow[] = [...roster, ...ir, ...taxi];
  const giveIds = tradableIds(myRows, give);
  const getIds = tradableIds(theirRows, get);
  const myPicks = picks.filter((pick) => pick.owner.team_id === game.user_team_id);
  const theirPicks = picks.filter((pick) => pick.owner.team_id === partnerId);
  const givePickIds = heldPicks(myPicks, givePicks);
  const getPickIds = heldPicks(theirPicks, getPicks);
  const hasPicks = picks.length > 0;
  const isIn = (rows: readonly PickerRow[]) => (id: number) => rows.some((row) => row.player.id === id);
  const freeIr = game.settings.ir_slots - ir.filter((row) => !giveIds.includes(row.player.id)).length;
  const toIr = Math.min(Math.max(freeIr, 0), getIds.filter(isIn(theirRows.filter((row) => row.slot === 'IR'))).length);
  // the same for a taxi player received: he takes an open taxi spot (the server's taxi_landing), not a roster spot
  const freeTaxi = (game.settings.taxi ?? 0) - taxi.filter((row) => !giveIds.includes(row.player.id)).length;
  const toTaxi = Math.min(Math.max(freeTaxi, 0), getIds.filter(isIn(theirRows.filter((row) => row.slot === 'TAXI'))).length);
  // A rookie draft's trades cut nobody: the cut-down after the draft brings the roster to the limit.
  const over = game.phase === 'draft' ? 0
    : overLimit(roster, giveIds.filter(isIn(roster)).length, getIds.length - toIr - toTaxi, game.settings.roster_size);
  const spare = roster.filter((row) => !giveIds.includes(row.player.id));
  const drops = over > 0 ? picked.filter((id) => spare.some((row) => row.player.id === id)) : [];
  const giving = giveIds.length + givePickIds.length;
  const getting = getIds.length + getPickIds.length;
  const isReady = giving > 0 && getting > 0 && drops.length === Math.max(over, 0);
  const body: ReplayTradeBody | null = isReady
    ? { to_team: partnerId, give: [...giveIds, ...givePickIds], get: [...getIds, ...getPickIds], drops } : null;

  // Debounced, and useAsync aborts the request before: the latest selection wins. Only a settled key that is still
  // the selection is sent: after a reload drops a player from it, the lagging key would ask about him.
  const bodyKey = body ? JSON.stringify(body) : '';
  const settledKey = useDebouncedValue(bodyKey, EVALUATE_DELAY_MS);
  const evaluation = useAsync(
    settledKey && settledKey === bodyKey
      ? (signal) => evaluateReplayTrade(game.id, JSON.parse(settledKey) as ReplayTradeBody, signal) : null,
    [game.id, settledKey, version],
  );
  const isEvaluated = settledKey === bodyKey && evaluation.status === 'success';

  const change = (update: () => void) => {
    setDeclined(null);
    setCounter(null);
    setReply(null);
    update();
  };
  const propose = async () => {
    if (!body) return;
    const { to_team: _partner, ...deal } = body;
    const result = await actions.send(PROPOSE_KEY, () => (counterTo
      ? counterReplayOffer(game.id, counterTo.id, { ...deal, week: game.week })
      : proposeReplayTrade(game.id, { ...body, week: game.week })));
    if (!result) return;
    if (!result.executed) {
      setDeclined(result.verdict);
      setCounter(result.counter);
      setReply(result.reply);
      if (counterTo) actions.announce({ text: `${partner} turned down your counter.${result.counter ? ' It countered back: see Offers for you.' : ''}`, isGood: false });
      return;
    }
    setGive([]);
    setGet([]);
    setGivePicks([]);
    setGetPicks([]);
    setPicked([]);
    if (partnerId === linked?.team_id) setLinkedWant(null);
    actions.announce({ text: `Trade executed with ${partner}.`, isGood: true });
    if (counterTo) onCounterDone();         // the counter went through: back to a fresh builder
  };
  const chosen = partners.find((team) => team.team_id === partnerId);
  const tendency = chosen?.tendency;
  // A link asked for a player who has left that roster since (traded or dropped): say so instead of a silent blank.
  const wanted = counterTo === null && linked?.team_id === partnerId ? linkedWant : null;
  // Not news either when he is now the user's (bought here, or by accepting that manager's offer).
  const isWantGone = wanted !== null && theirRows.length > 0 && !theirRows.some((row) => row.player.id === wanted)
    && !myRows.some((row) => row.player.id === wanted);
  const error = actions.errorFor(PROPOSE_KEY);

  return (
    <div className="replay-builder">
      <div className="weekly-controls">
        {/* A counter always goes back to the team that made the offer. */}
        <TeamSelect game={game} value={partnerId} label="Trade with" excludeUser disabled={counterTo !== null || actions.isBusy}
          onChange={(id) => change(() => { setPartnerId(id); setGet([]); setGetPicks([]); })} />
        <ReplayOutlookChip outlook={chosen?.outlook} />
      </div>
      {tendency && <p className="hint">{tendency}</p>}
      {chosen?.mood && <p className="game-mood"><span className="game-mood__label">Mood</span> {chosen.mood}</p>}
      <TeamNeeds team={chosen} />
      <div role="status">
        {isWantGone && <p className="notice">That player is no longer on {partner}'s roster: pick from who they have now.</p>}
      </div>
      <div className="replay-trade__sides">
        <div>
          <RosterPicker title="You give" caption="Your roster" verb="Give" rows={myRows} selected={giveIds} max={maxPlayers}
            taken={givePickIds.length} onToggle={(id) => change(() => setGive(toggleId(giveIds, id)))} openPlayer={openPlayer} />
          <PickPicker caption="Your draft picks" verb="Give" picks={myPicks} selected={givePickIds} isFull={giving >= maxPlayers}
            onToggle={(id) => change(() => setGivePicks(toggleId(givePickIds, id)))} />
        </div>
        <AsyncView state={theirs} loading={<TableSkeleton rows={8} columns={3} label={`Loading ${partner}'s roster…`} />} errorTitle={`Couldn't load ${partner}'s roster`}>
          {() => (theirRows.length === 0 ? <TableSkeleton rows={8} columns={3} label={`Loading ${partner}'s roster…`} /> : (
            <div>
              <RosterPicker title="You get" caption={`${partner}'s roster`} verb="Get" rows={theirRows} selected={getIds} max={maxPlayers}
                taken={getPickIds.length} onToggle={(id) => change(() => setGet(toggleId(getIds, id)))} openPlayer={openPlayer} />
              <PickPicker caption={`${partner}'s draft picks`} verb="Get" picks={theirPicks} selected={getPickIds} isFull={getting >= maxPlayers}
                onToggle={(id) => change(() => setGetPicks(toggleId(getPickIds, id)))} />
            </div>
          ))}
        </AsyncView>
      </div>
      <p className="hint">
        {`Up to ${maxPlayers} ${hasPicks ? 'players and draft picks' : 'players'} a side. A player traded in the last two weeks can't be dealt; one on IR goes to your free IR slot, else your roster. `
          + 'Values are on a 0-1000 trade chart; an injured player counts for the games he is expected to play.'}
      </p>
      {counterTo && (
        <p className="hint">
          Change the deal and send it back to {counterTo.from_team.name}.{' '}
          <button type="button" className="btn btn--ghost btn--sm" onClick={onCounterDone}>Cancel counter</button>
        </p>
      )}
      {over > 0 && <DropPicker rows={spare} count={over} value={drops} onChange={(ids) => change(() => setPicked(ids))} />}
      {body ? (
        settledKey !== bodyKey ? <Skeleton lines={3} label="Checking the trade…" /> : (
          <AsyncView state={evaluation} loading={<Skeleton lines={3} label="Checking the trade…" />} errorTitle="This trade can't be made">
            {(data) => <TradeVerdictView verdict={data.verdict} partner={partner} />}
          </AsyncView>
        )
      ) : (
        <p className="hint">{giving > 0 && getting > 0 ? 'Choose who to drop to see the verdict.'
          : `Tick at least one ${hasPicks ? 'player or pick' : 'player'} on each side to see the verdict.`}</p>
      )}
      <div className="replay-trade__actions">
        <button type="button" className="btn btn--primary" disabled={!isEvaluated || actions.isBusy} onClick={() => void propose()}>
          {actions.pendingKey === PROPOSE_KEY ? 'Proposing…' : counterTo ? 'Send counter' : 'Propose trade'}
        </button>
      </div>
      {error && <p className="error-text">{error}</p>}
      <div role="status">
        {declined && (
          <div className="replay-verdict">
            <p className="error-text"><strong>{partner} turned it down.</strong></p>
            <ManagerQuote teamId={partnerId} text={reply} />
            <ul>{declined.reasons.map((reason) => <li key={reason}>{reason}</li>)}</ul>
            {declined.suggestion && <p className="hint">{declined.suggestion}</p>}
            {counter && (
              <p className="notice">
                <strong>{partner} countered:</strong> you give <DealNames players={counter.get} picks={counter.get_picks} onOpen={openPlayer} /> for{' '}
                <DealNames players={counter.give} picks={counter.give_picks} onOpen={openPlayer} />. Answer it under Offers for you.
              </p>
            )}
          </div>
        )}
      </div>
    </div>
  );
}
