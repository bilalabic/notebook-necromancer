import type {
  ChannelType,
  DetectedFormat,
  DetectedKind,
  Frequency,
  TargetType,
} from "@/lib/types";

/**
 * Client-side format detection for the add-target form. It looks at the shape of what was typed
 * and nothing else: the panel never calls the resolver, and no title or name is looked up here.
 * The stub Server Action runs the same functions again, because input is only trusted after the
 * server has checked it.
 */

export const TARGET_TYPES: TargetType[] = ["paper", "person", "institution", "sub_unit"];

export const TYPE_LABEL: Record<TargetType, string> = {
  paper: "Paper",
  person: "Person",
  institution: "Institution",
  sub_unit: "Sub-unit",
};

/** What each tab accepts, in the order the hint names them. */
export const ACCEPTED: Record<TargetType, DetectedKind[]> = {
  paper: ["doi", "arxiv", "notebook_url"],
  person: ["orcid", "github_profile", "name"],
  institution: ["ror", "name"],
  sub_unit: ["ror", "name"],
};

export const FREQUENCIES: { value: Frequency; label: string }[] = [
  { value: "daily", label: "Daily" },
  { value: "weekly", label: "Weekly" },
  { value: "monthly", label: "Monthly" },
  { value: "quarterly", label: "Quarterly" },
];

export const CHANNELS: { value: ChannelType; label: string }[] = [
  { value: "slack", label: "Slack" },
  { value: "telegram", label: "Telegram" },
  { value: "discord", label: "Discord" },
  { value: "none", label: "None" },
];

export function isTargetType(value: string): value is TargetType {
  return (TARGET_TYPES as string[]).includes(value);
}

export function isFrequency(value: string): value is Frequency {
  return FREQUENCIES.some((f) => f.value === value);
}

export function isChannel(value: string): value is ChannelType {
  return CHANNELS.some((c) => c.value === value);
}

/* ------------------------------------------------------------------ identifiers */

const DOI = /^(?:https?:\/\/(?:dx\.)?doi\.org\/|doi:\s*)?(10\.\d{4,9}\/\S+)$/i;
const ARXIV =
  /^(?:arxiv:\s*|https?:\/\/(?:www\.)?arxiv\.org\/(?:abs|pdf)\/)?(\d{4}\.\d{4,5}(?:v\d+)?|[a-z-]+(?:\.[a-z]{2})?\/\d{7}(?:v\d+)?)(?:\.pdf)?$/i;
const ORCID = /^(?:https?:\/\/orcid\.org\/)?(\d{4}-\d{4}-\d{4}-\d{3}[\dX])$/i;
const ROR = /^(?:https?:\/\/ror\.org\/)?(0[0-9a-hjkmnp-tv-z]{6}\d{2})$/i;
const GITHUB_PROFILE = /^(?:https?:\/\/)?(?:www\.)?github\.com\/([A-Za-z0-9][A-Za-z0-9-]{0,38})\/?$/;

/** ISO 7064 mod 11-2, the check ORCID applies to the last character of an iD. */
export function orcidChecksumOk(id: string): boolean {
  const digits = id.replace(/-/g, "").toUpperCase();
  if (digits.length !== 16) return false;
  let total = 0;
  for (let i = 0; i < 15; i += 1) {
    const d = Number(digits[i]);
    if (Number.isNaN(d)) return false;
    total = (total + d) * 2;
  }
  const result = (12 - (total % 11)) % 11;
  const expected = result === 10 ? "X" : String(result);
  return digits[15] === expected;
}

const NOTEBOOK_HOSTS = ["kaggle.com", "www.kaggle.com", "colab.research.google.com"];

function notebookUrl(input: string): string | null {
  if (!/^https?:\/\//i.test(input)) return null;
  let url: URL;
  try {
    url = new URL(input);
  } catch {
    return null;
  }
  if (url.protocol !== "https:" && url.protocol !== "http:") return null;
  const host = url.hostname.toLowerCase();
  const isNotebookFile = url.pathname.toLowerCase().endsWith(".ipynb");
  if (isNotebookFile || NOTEBOOK_HOSTS.includes(host)) {
    return `${url.protocol}//${host}${url.pathname}`;
  }
  return null;
}

function looksLikeName(input: string): boolean {
  if (input.length < 2 || input.length > 120) return false;
  if (/[/\\:@<>]/.test(input)) return false;
  // A letter in any script: upper and lower case differ.
  return input.toLowerCase() !== input.toUpperCase();
}

export function detectFormat(raw: string): DetectedFormat {
  const input = raw.trim();
  if (input === "") return { kind: "unknown", normalized: "" };

  const doi = DOI.exec(input);
  if (doi) return { kind: "doi", normalized: doi[1] };

  const arxiv = ARXIV.exec(input);
  if (arxiv) return { kind: "arxiv", normalized: arxiv[1] };

  const orcid = ORCID.exec(input);
  if (orcid) {
    const id = orcid[1].toUpperCase();
    return orcidChecksumOk(id)
      ? { kind: "orcid", normalized: id }
      : { kind: "unknown", normalized: input };
  }

  const ror = ROR.exec(input);
  if (ror) return { kind: "ror", normalized: ror[1].toLowerCase() };

  const github = GITHUB_PROFILE.exec(input);
  if (github) return { kind: "github_profile", normalized: github[1] };

  const notebook = notebookUrl(input);
  if (notebook) return { kind: "notebook_url", normalized: notebook };

  if (looksLikeName(input)) return { kind: "name", normalized: input.replace(/\s+/g, " ") };
  return { kind: "unknown", normalized: input };
}

/** True when the text has the shape of an ORCID iD but its last character does not match. */
export function orcidTypo(raw: string): boolean {
  const match = ORCID.exec(raw.trim());
  return match !== null && !orcidChecksumOk(match[1]);
}

const KIND_TEXT: Record<DetectedKind, string> = {
  doi: "a DOI",
  arxiv: "an arXiv ID",
  notebook_url: "a notebook link",
  orcid: "an ORCID iD",
  github_profile: "a GitHub profile",
  ror: "a ROR ID",
  name: "a name",
  unknown: "not recognised",
};

export function kindText(kind: DetectedKind): string {
  return KIND_TEXT[kind];
}

/** The tab where a recognised identifier belongs, or null for a name or an unknown input. */
export function tabFor(kind: DetectedKind): TargetType | null {
  switch (kind) {
    case "doi":
    case "arxiv":
    case "notebook_url":
      return "paper";
    case "orcid":
    case "github_profile":
      return "person";
    case "ror":
      return "institution";
    default:
      return null;
  }
}

export const QUERY_LABEL: Record<TargetType, string> = {
  paper: "DOI, arXiv ID or notebook link",
  person: "ORCID iD, GitHub profile or name",
  institution: "ROR ID or institution name",
  sub_unit: "ROR ID or unit name",
};

export const QUERY_HINT: Record<TargetType, string> = {
  paper: "Paste it as it appears on the paper. A doi.org link works.",
  person: "An ORCID iD looks like 0000-0002-1825-0097. A name is searched for after you add it.",
  institution: "A ror.org link or the ID alone. A name is searched for after you add it.",
  sub_unit: "Name the unit as it appears under its institution, or give its ROR ID.",
};

export const QUERY_REJECT: Record<TargetType, string> = {
  paper: "Enter a DOI, an arXiv ID or a link to a notebook on GitHub, Kaggle or Colab.",
  person: "Enter an ORCID iD, a GitHub profile address or a name.",
  institution: "Enter a ROR ID or the institution's name.",
  sub_unit: "Enter a ROR ID or the unit's name.",
};

export type QueryCheck =
  | { ok: true; detected: DetectedFormat }
  | { ok: false; message: string };

export function checkQuery(type: TargetType, raw: string): QueryCheck {
  if (orcidTypo(raw) && type === "person") {
    return {
      ok: false,
      message: "That has the shape of an ORCID iD, but its last character does not match. Check it for a typo.",
    };
  }
  const detected = detectFormat(raw);
  if (ACCEPTED[type].includes(detected.kind)) return { ok: true, detected };
  const elsewhere = tabFor(detected.kind);
  if (elsewhere !== null) {
    return {
      ok: false,
      message: `That is ${kindText(detected.kind)}. Use the ${TYPE_LABEL[elsewhere]} tab for it.`,
    };
  }
  return { ok: false, message: QUERY_REJECT[type] };
}

/* ------------------------------------------------------------------ notification destination */

export const CHANNEL_FIELD: Record<
  Exclude<ChannelType, "none">,
  { label: string; hint: string; placeholder: string; reject: string }
> = {
  slack: {
    label: "Slack webhook address",
    hint: "An incoming-webhook address from your Slack workspace.",
    placeholder: "https://hooks.slack.com/services/...",
    reject: "That is not a Slack webhook address. It starts with https://hooks.slack.com/services/.",
  },
  telegram: {
    label: "Telegram chat ID",
    hint: "A numeric chat ID, or the @name of a public channel.",
    placeholder: "-1001234567890",
    reject: "That is not a Telegram chat ID. Use a number such as -1001234567890, or @name.",
  },
  discord: {
    label: "Discord webhook address",
    hint: "A webhook address from the settings of a Discord channel.",
    placeholder: "https://discord.com/api/webhooks/...",
    reject:
      "That is not a Discord webhook address. It starts with https://discord.com/api/webhooks/.",
  },
};

const DESTINATION: Record<Exclude<ChannelType, "none">, RegExp> = {
  slack: /^https:\/\/hooks\.slack\.com\/services\/[A-Za-z0-9/_-]+$/,
  telegram: /^(?:-?\d{5,20}|@[A-Za-z][A-Za-z0-9_]{4,31})$/,
  discord: /^https:\/\/(?:discord|discordapp)\.com\/api\/webhooks\/\d+\/[\w-]+$/,
};

/** Returns a message when the destination does not fit the channel, otherwise null. */
export function checkDestination(channel: ChannelType, raw: string): string | null {
  if (channel === "none") return null;
  const value = raw.trim();
  const field = CHANNEL_FIELD[channel];
  if (value === "") return `Enter the ${field.label}.`;
  return DESTINATION[channel].test(value) ? null : field.reject;
}
