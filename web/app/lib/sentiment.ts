/**
 * Presentation for conversation sentiment.
 *
 * Single source of truth for how the three labels look and what they mean, so
 * the inbox list and the conversation detail page can't drift apart. The
 * backend definitions live in `api/app/agents/sentiment.py`; the glosses below
 * must stay in step with the prompt there, since that prompt is what actually
 * decides which label a conversation gets.
 *
 * Sentiment answers one question only: how did the customer feel. Whether
 * someone needs to call them back is a separate state on the conversation
 * (`escalation_status`), with its own badge — see the Inbox pages. A fourth
 * label, `frustrated`, used to carry that second meaning and was removed once
 * escalation became explicit.
 */

/** The three labels the scorer can emit. */
export type SentimentLabel = "positive" | "neutral" | "negative";

export interface SentimentPresentation {
  /** Tailwind classes for the badge pill. */
  badgeClass: string;
  /** One-line meaning, shown next to the badge on the detail page. */
  meaning: string;
  /** Terse gloss for the inbox legend, where space is tight. */
  short: string;
}

/** Display order for the legend: best to worst. */
export const SENTIMENT_ORDER: SentimentLabel[] = ["positive", "neutral", "negative"];

const PRESENTATION: Record<SentimentLabel, SentimentPresentation> = {
  positive: {
    badgeClass: "bg-emerald-50 text-emerald-700",
    meaning: "Got what they needed.",
    short: "got what they needed",
  },
  neutral: {
    badgeClass: "bg-slate-100 text-slate-600",
    meaning: "Transactional — no strong signal either way.",
    short: "no strong signal",
  },
  negative: {
    badgeClass: "bg-amber-50 text-amber-700",
    meaning: "Unhappy by the end of the conversation, whatever the cause.",
    short: "unhappy by the end",
  },
};

const UNKNOWN: SentimentPresentation = {
  badgeClass: "bg-slate-100 text-slate-600",
  meaning: "",
  short: "",
};

/**
 * Look up how to render a sentiment label.
 *
 * Accepts the loose `string | null` the API returns, because the value comes
 * out of a schemaless JSONB column — an unrecognized label degrades to neutral
 * styling with no gloss rather than throwing. That is also what keeps a
 * not-yet-rescored legacy `frustrated` row from breaking the page.
 */
export function sentimentPresentation(
  label: string | null | undefined,
): SentimentPresentation {
  if (!label) return UNKNOWN;
  return PRESENTATION[label as SentimentLabel] ?? UNKNOWN;
}
