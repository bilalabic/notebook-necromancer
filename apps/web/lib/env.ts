// Environment of the panel (web-panel design.md, Environment; R5.1, R5.3, R17.6).
//
// publicEnv holds the only two Supabase values the browser may see. Each NEXT_PUBLIC_ name is
// read with a literal `process.env.NAME` access, because Next.js replaces exactly that form in
// the client bundle. Values are read lazily, so a missing variable fails where it is used and
// not while a module is imported (for example during `next build`).
//
// serverEnv() holds every other setting. It refuses to run in a browser. This module is also
// imported by the browser client (for publicEnv), so it cannot start with `import "server-only"`;
// the server-only secrets are read only inside serverEnv(), which no client code calls, and
// tests/unit/bundle-scan.spec.ts checks that no secret name reaches `.next/static`.

function required(name: string, value: string | undefined): string {
  if (value === undefined || value.trim() === "") {
    throw new Error(`Missing environment variable ${name}`);
  }
  return value;
}

function positiveInt(name: string, fallback: number): number {
  const raw = process.env[name];
  if (raw === undefined || raw.trim() === "") return fallback;
  const value = Number(raw);
  if (!Number.isInteger(value) || value <= 0) {
    throw new Error(`${name} must be a positive integer, got "${raw}"`);
  }
  return value;
}

function list(name: string, fallback: readonly string[]): string[] {
  const raw = process.env[name];
  if (raw === undefined || raw.trim() === "") return [...fallback];
  const items = raw
    .split(",")
    .map((item) => item.trim())
    .filter((item) => item !== "");
  if (items.length === 0) {
    throw new Error(`${name} must list at least one value`);
  }
  return items;
}

/** Settings that are safe in the browser: the Supabase URL, the anon key and the site URL. */
export const publicEnv = {
  get supabaseUrl(): string {
    return required("NEXT_PUBLIC_SUPABASE_URL", process.env.NEXT_PUBLIC_SUPABASE_URL);
  },
  get supabaseAnonKey(): string {
    return required("NEXT_PUBLIC_SUPABASE_ANON_KEY", process.env.NEXT_PUBLIC_SUPABASE_ANON_KEY);
  },
} as const;

/** Absolute links and the badge snippet use this; falls back to the local dev server. */
export function siteUrl(): string {
  const raw = process.env.NEXT_PUBLIC_SITE_URL;
  return (raw && raw.trim() !== "" ? raw : "http://localhost:3000").replace(/\/+$/, "");
}

export type ServerEnv = {
  /** Server only. Throws when read while unset. */
  readonly supabaseServiceRoleKey: string;
  readonly orcidClientId: string;
  readonly orcidClientSecret: string;
  readonly orcidBaseUrl: string;
  readonly removalIpSalt: string;
  readonly landingBoardRows: number;
  readonly landingCounterRefreshS: number;
  readonly boardPulsePoints: number;
  readonly timelineRefreshS: number;
  readonly timelineLogLines: number;
  readonly pdfLinkTtlS: number;
  readonly removalRequestsPerDay: number;
  readonly linkFrequencies: string[];
  readonly codeFrequencies: string[];
};

/**
 * Server-only settings. Secrets are getters: reading one that is unset throws, while the other
 * settings stay usable. Numeric settings fall back to the defaults of design.md.
 */
export function serverEnv(): ServerEnv {
  if (typeof window !== "undefined") {
    throw new Error("serverEnv() must not run in the browser");
  }
  return {
    get supabaseServiceRoleKey() {
      return required("SUPABASE_SERVICE_ROLE_KEY", process.env.SUPABASE_SERVICE_ROLE_KEY);
    },
    get orcidClientId() {
      return required("ORCID_CLIENT_ID", process.env.ORCID_CLIENT_ID);
    },
    get orcidClientSecret() {
      return required("ORCID_CLIENT_SECRET", process.env.ORCID_CLIENT_SECRET);
    },
    get orcidBaseUrl() {
      const raw = process.env.ORCID_BASE_URL;
      return (raw && raw.trim() !== "" ? raw : "https://orcid.org").replace(/\/+$/, "");
    },
    get removalIpSalt() {
      return required("REMOVAL_IP_SALT", process.env.REMOVAL_IP_SALT);
    },
    landingBoardRows: positiveInt("PANEL_LANDING_BOARD_ROWS", 10),
    landingCounterRefreshS: positiveInt("PANEL_LANDING_COUNTER_REFRESH_S", 30),
    boardPulsePoints: positiveInt("PANEL_BOARD_PULSE_POINTS", 12),
    timelineRefreshS: positiveInt("PANEL_TIMELINE_REFRESH_S", 5),
    timelineLogLines: positiveInt("PANEL_TIMELINE_LOG_LINES", 500),
    pdfLinkTtlS: positiveInt("PANEL_PDF_LINK_TTL_S", 300),
    removalRequestsPerDay: positiveInt("PANEL_REMOVAL_REQUESTS_PER_DAY", 5),
    linkFrequencies: list("PANEL_LINK_FREQUENCIES", ["daily", "weekly", "monthly"]),
    codeFrequencies: list("PANEL_CODE_FREQUENCIES", ["weekly", "monthly", "quarterly"]),
  };
}
