/**
 * Presentation for conversation sentiment.
 *
 * Single source of truth for how the four labels look and what they mean, so
 * the inbox list and the conversation detail page can't drift apart. The
 * backend definitions live in `api/app/agents/sentiment.py`; the glosses below
 * must stay in step with the prompt there, since that prompt is what actually
 * decides which label a conversation gets.
 */

/** The four labels the scorer can emit, plus whatever an older blob may hold. */
export type SentimentLabel = "positive" | "neutral" | "negative" | "frustrated";

export interface SentimentPresentation {
  /** Tailwind classes for the badge pill. */
  badgeClass: string;
  /** One-line meaning, shown next to the badge on the detail page. */
  meaning: string;
  /** Terse gloss for the inbox legend, where space is tight. */
  short: string;
  /** Whether this label means the agent underperformed and a human should look. */
  actionable: boolean;
}

/** Display order for the legend: best to worst. */
export const SENTIMENT_ORDER: SentimentLabel[] = [
  "positive",
  "neutral",
  "negative",
  "frustrated",
];

const PRESENTATION: Record<SentimentLabel, SentimentPresentation> = {
  positive: {
    badgeClass: "bg-emerald-50 text-emerald-700",
    meaning: "Got what they needed.",
    short: "got what they needed",
    actionable: false,
  },
  neutral: {
    badgeClass: "bg-slate-100 text-slate-600",
    meaning: "Transactional — no strong signal either way.",
    short: "no strong signal",
    actionable: false,
  },
  // The negative/frustrated split is the point of the feature: it separates
  // "this person is unhappy" (often nothing we can fix) from "we handled this
  // person badly" (worth a callback and a look at the agent).
  negative: {
    badgeClass: "bg-amber-50 text-amber-700",
    meaning:
      "Unhappy, but the agent didn't cause it — their equipment is broken, we're out of area, or the price or times didn't work.",
    short: "unhappy — but not our doing",
    actionable: false,
  },
  frustrated: {
    badgeClass: "bg-red-50 text-red-700",
    meaning:
      "The agent handled them badly — they repeated themselves, were misunderstood, or asked for a human. Worth a callback.",
    short: "we handled them badly",
    actionable: true,
  },
};

const UNKNOWN: SentimentPresentation = {
  badgeClass: "bg-slate-100 text-slate-600",
  meaning: "",
  short: "",
  actionable: false,
};

/**
 * Look up how to render a sentiment label.
 *
 * Accepts the loose `string | null` the API returns, because the value comes
 * out of a schemaless JSONB column — an unrecognized label degrades to neutral
 * styling with no gloss rather than throwing.
 */
export function sentimentPresentation(
  label: string | null | undefined,
): SentimentPresentation {
  if (!label) return UNKNOWN;
  return PRESENTATION[label as SentimentLabel] ?? UNKNOWN;
}
