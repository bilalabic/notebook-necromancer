import type { CheckOutcome, PulsePoint } from "@/lib/types";

const DAY_MS = 86_400_000;

/** Milliseconds at 00:00 UTC of an ISO date or instant. */
export function dayStart(iso: string): number {
  return Date.parse(`${iso.slice(0, 10)}T00:00:00Z`);
}

export function daysBetween(fromIso: string, toIso: string): number {
  return Math.round((dayStart(toIso) - dayStart(fromIso)) / DAY_MS);
}

/** First day of the month of `ms`, plus `offset` months, at 00:00 UTC. */
export function monthStart(ms: number, offset = 0): number {
  const d = new Date(ms);
  return Date.UTC(d.getUTCFullYear(), d.getUTCMonth() + offset, 1);
}

const monthShort = new Intl.DateTimeFormat("en-GB", { month: "short", timeZone: "UTC" });
const monthYear = new Intl.DateTimeFormat("en-GB", {
  month: "short",
  year: "numeric",
  timeZone: "UTC",
});

export function monthLabel(ms: number, withYear: boolean): string {
  return (withYear ? monthYear : monthShort).format(new Date(ms));
}

/** "Dec 1, 2026", the date form used in badge text. */
export function badgeDate(iso: string): string {
  return new Intl.DateTimeFormat("en-US", {
    month: "short",
    day: "numeric",
    year: "numeric",
    timeZone: "UTC",
  }).format(new Date(dayStart(iso)));
}

/**
 * Accession number from real identifiers: the publication date and the DOI suffix.
 * 2021-04-12 and 10.1038/s42256-021-00325-y give 2021.0412-s42256-021-00325-y.
 */
export function accessionNumber(publishedOn: string, doi: string): string {
  const [year = "", month = "", day = ""] = publishedOn.slice(0, 10).split("-");
  const suffix = doi.slice(doi.indexOf("/") + 1);
  return `${year}.${month}${day}-${suffix}`;
}

export function plural(count: number, one: string, many: string = `${one}s`): string {
  return `${count} ${count === 1 ? one : many}`;
}

const outcomeWord: Record<CheckOutcome, string> = {
  beat: "the notebook ran",
  flat: "the notebook did not run",
  lift: "the check did not finish",
};

export function outcomeText(outcome: CheckOutcome): string {
  return outcomeWord[outcome];
}

/** Text alternative for a pulse line: counts and the newest check. */
export function describePulse(points: PulsePoint[]): string {
  if (points.length === 0) return "No checks yet.";
  const counts = { beat: 0, flat: 0, lift: 0 };
  for (const p of points) counts[p.outcome] += 1;
  const newest = points[points.length - 1];
  const parts: string[] = [];
  if (counts.beat > 0) parts.push(`${plural(counts.beat, "check")} where the notebook ran`);
  if (counts.flat > 0) parts.push(`${plural(counts.flat, "check")} where it did not run`);
  if (counts.lift > 0) parts.push(`${plural(counts.lift, "check")} that did not finish`);
  return `Last ${plural(points.length, "check")}: ${parts.join(", ")}. Newest: ${outcomeWord[newest.outcome]}.`;
}
