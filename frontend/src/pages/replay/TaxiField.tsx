/** Replay League setup: the taxi squad's size, a dynasty league's setting (backend replay_state.TAXI_RANGE, 0-5). */
import { SelectField } from '../../components/SelectField';

export const TAXI_SPOTS: readonly number[] = [0, 1, 2, 3, 4, 5];
/** What a new dynasty league starts with (hand-set): dynasty guides most often recommend 4 taxi spots (3-5 is the usual
 * range). The server's own default stays 0: this is sent unless the user picks None. */
export const DYNASTY_DEFAULT_TAXI = 4;

/** The create body's `taxi`: left out (the server's 0) unless a dynasty league has spots. */
export function taxiBody(mode: string, spots: number): number | undefined {
  return mode === 'dynasty' && spots > 0 ? spots : undefined;
}

interface TaxiFieldProps {
  /** The league mode being set up: the field shows for "dynasty" only. */
  mode: string;
  value: number;
  onChange: (spots: number) => void;
}

/** "Taxi squad": spots for rookies and second-year players that free their roster spot (they can't start). */
export function TaxiField({ mode, value, onChange }: TaxiFieldProps) {
  if (mode !== 'dynasty') return null;
  return (
    <div>
      <SelectField label="Taxi squad" value={value} onChange={(picked) => onChange(Number(picked))}
        options={TAXI_SPOTS.map((spots) => ({ value: spots, label: spots === 0 ? 'None' : `${spots} spot${spots === 1 ? '' : 's'}` }))} />
      <p className="hint">Rookies and second-year players can sit on the taxi squad without using a roster spot. They can&apos;t start from there.</p>
    </div>
  );
}
