// The numbers behind the split window: cuts are shares of the model, 0..1.

/** One cut moved; it stays between its neighbours. */
export function moved(cuts: number[], n: number, to: number): number[] {
  const low = n > 0 ? cuts[n - 1] + 0.012 : -Infinity, high = n < cuts.length - 1 ? cuts[n + 1] - 0.012 : Infinity;
  return cuts.map((c, i) => (i === n ? Math.min(high, Math.max(low, to)) : c));
}

/** In order, and none twice in one place. */
export function tidy(cuts: number[]): number[] {
  return [...cuts].sort((a, b) => a - b).filter((c, i, all) => i === 0 || c - all[i - 1] > 0.0119);
}

/** The table of names for another number of cuts: what is there stays, a new part is called like its neighbour. */
export function gridNames(names: (string | null)[][], xCuts: number, zCuts: number): (string | null)[][] {
  const rows = names.length ? names : [[null]];
  return Array.from({ length: zCuts + 1 }, (_, r) => {
    const row = rows[Math.min(r, rows.length - 1)];
    return Array.from({ length: xCuts + 1 }, (_, c) => row[Math.min(c, row.length - 1)] ?? null);
  });
}
