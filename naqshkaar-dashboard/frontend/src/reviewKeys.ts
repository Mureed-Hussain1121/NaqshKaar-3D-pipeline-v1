// The Review page's keyboard, as one pure function, so it can be tested without a browser.
export type ReviewAction =
  | { do: "approve" | "front" | "confirmStretch" | "rejectMenu" | "turn" | "turnAround" | "regenerate" | "compare" | "box" | "photoAngle" | "photo" | "cutout" | "help" | "close" }
  | { do: "reason"; index: number }
  | { do: "next" | "previous" | "nextCandidate" | "previousCandidate" };

export interface KeyState {
  /** The list of reasons is open. */
  choosingReason: boolean;
  /** Both shapes are shown side by side and the model needs that look. */
  comparing: boolean;
  needsStretchLook: boolean;
  /** Typing in a field, or a dialog that has its own keys. */
  busy: boolean;
}

export const KEYS: [string, string][] = [
  ["F", "Its front faces the “front” label (needed before approving)"],
  ["A", "Approve (a stretched model is compared first, then Enter; notes are shown once)"],
  ["R", "Send back, then 1 to 8 for the reason"],
  ["T / Y", "Turn 90° / turn around"],
  ["G", "Make it again"],
  ["← / →", "Previous / next candidate"],
  ["K / J", "Previous / next product"],
  ["S", "Compare the generated shape with the fitted one"],
  ["B", "Show or hide the size box"],
  ["V", "See the model from the photo's angle"],
  ["E", "Correct the cut-out"],
  ["O", "Photo or cut-out"],
  ["?", "These keys"],
];

const PLAIN: Record<string, ReviewAction> = {
  f: { do: "front" }, r: { do: "rejectMenu" }, t: { do: "turn" }, y: { do: "turnAround" }, g: { do: "regenerate" },
  s: { do: "compare" }, b: { do: "box" }, v: { do: "photoAngle" }, o: { do: "photo" }, e: { do: "cutout" }, "?": { do: "help" },
  j: { do: "next" }, k: { do: "previous" }, arrowright: { do: "nextCandidate" }, arrowleft: { do: "previousCandidate" },
};

export function actionFor(key: string, state: KeyState, modified = false): ReviewAction | null {
  if (state.busy || modified) return null;
  const k = key.toLowerCase();
  if (k === "escape") return { do: "close" };
  if (state.choosingReason) return /^[1-8]$/.test(k) ? { do: "reason", index: Number(k) - 1 } : null;
  if (k === "enter") return state.comparing && state.needsStretchLook ? { do: "confirmStretch" } : null;
  // A stretched model is never approved with one key: the first press shows both shapes.
  if (k === "a") return state.needsStretchLook ? { do: "compare" } : { do: "approve" };
  return PLAIN[k] ?? null;
}
