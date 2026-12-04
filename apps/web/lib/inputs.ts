/**
 * Input classification for the add-target form and its Server Action. It looks at the shape of
 * what was typed and nothing else: it mirrors the forms the resolver accepts (resolver R1) only to
 * give an inline error before a job is enqueued. The resolver stays the authority on
 * normalization; nothing here is looked up on the network. No server-only import: the browser
 * runs it too.
 */

export type NotebookSource = "kaggle" | "colab" | "github";

export type ClassifiedInput =
  | { kind: "doi"; value: string }
  | { kind: "arxiv"; value: string }
  | { kind: "orcid"; value: string } // checksum ISO 7064 11,2
  | { kind: "github_profile"; login: string }
  | { kind: "ror"; value: string }
  | { kind: "notebook"; source: NotebookSource; url: string };

/** What `classify` answers for an input that is none of the accepted forms. */
export interface InvalidInput {
  kind: "invalid";
  /** The kinds the panel accepts, in the order a hint names them. */
  accepted: string[];
  /**
   * `invalid_orcid` when the text has the shape of an ORCID iD but its check character does not
   * match (resolver R1.4); `unsupported_input` for everything else (resolver R1.8).
   */
  reason: "invalid_orcid" | "unsupported_input";
}

export const ACCEPTED_KINDS: readonly string[] = [
  "doi",
  "arxiv",
  "orcid",
  "github_profile",
  "ror",
  "notebook",
];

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
    const ch = digits[i];
    if (ch < "0" || ch > "9") return false;
    total = (total + Number(ch)) * 2;
  }
  const result = (12 - (total % 11)) % 11;
  const expected = result === 10 ? "X" : String(result);
  return digits[15] === expected;
}

/* ------------------------------------------------------------------ notebook links */

const GITHUB_HOSTS = ["github.com", "www.github.com"];
const KAGGLE_HOSTS = ["kaggle.com", "www.kaggle.com"];
const NBVIEWER_HOSTS = ["nbviewer.org", "www.nbviewer.org"];
const COLAB_HOST = "colab.research.google.com";
const RAW_HOST = "raw.githubusercontent.com";

function isIpynb(segments: string[]): boolean {
  const last = segments[segments.length - 1] ?? "";
  return last.toLowerCase().endsWith(".ipynb") && last.length > ".ipynb".length;
}

/**
 * `<owner>/<repo>/blob/<ref>/<path>.ipynb` at `offset` in the path: the form shared by the
 * github.com, nbviewer and Colab-GitHub spellings.
 */
function isGithubBlobNotebook(segments: string[], offset: number): boolean {
  const rest = segments.slice(offset);
  return rest.length >= 5 && rest[2] === "blob" && isIpynb(rest);
}

function notebookSource(host: string, segments: string[]): NotebookSource | null {
  if (GITHUB_HOSTS.includes(host)) {
    return isGithubBlobNotebook(segments, 0) ? "github" : null;
  }
  if (host === RAW_HOST) {
    // <owner>/<repo>/<ref>/<path>.ipynb
    return segments.length >= 4 && isIpynb(segments) ? "github" : null;
  }
  if (NBVIEWER_HOSTS.includes(host)) {
    return segments[0] === "github" && isGithubBlobNotebook(segments, 1) ? "github" : null;
  }
  if (host === COLAB_HOST) {
    if (segments[0] === "github") {
      return isGithubBlobNotebook(segments, 1) ? "github" : null;
    }
    // A Drive-hosted notebook (or a gist): anything under the host that does not point to GitHub.
    return segments.length >= 1 ? "colab" : null;
  }
  if (KAGGLE_HOSTS.includes(host)) {
    // /code/<owner>/<slug>
    return segments.length >= 3 && segments[0] === "code" ? "kaggle" : null;
  }
  return null;
}

function classifyNotebook(input: string): ClassifiedInput | null {
  if (!/^https?:\/\//i.test(input)) return null;
  let url: URL;
  try {
    url = new URL(input);
  } catch {
    return null;
  }
  if (url.protocol !== "https:" && url.protocol !== "http:") return null;
  const host = url.hostname.toLowerCase();
  const segments = url.pathname.split("/").filter((s) => s !== "");
  const source = notebookSource(host, segments);
  if (source === null) return null;
  // Query and fragment are dropped, the host is lower-cased: the link as the panel shows it.
  return { kind: "notebook", source, url: `${url.protocol}//${host}${url.pathname}` };
}

/* ------------------------------------------------------------------ classify */

function invalid(reason: InvalidInput["reason"]): InvalidInput {
  return { kind: "invalid", accepted: [...ACCEPTED_KINDS], reason };
}

export function classify(input: string): ClassifiedInput | InvalidInput {
  const text = input.trim();
  if (text === "") return invalid("unsupported_input");

  const doi = DOI.exec(text);
  if (doi) return { kind: "doi", value: doi[1] };

  const arxiv = ARXIV.exec(text);
  if (arxiv) return { kind: "arxiv", value: arxiv[1] };

  const orcid = ORCID.exec(text);
  if (orcid) {
    const id = orcid[1].toUpperCase();
    return orcidChecksumOk(id) ? { kind: "orcid", value: id } : invalid("invalid_orcid");
  }

  const ror = ROR.exec(text);
  if (ror) return { kind: "ror", value: ror[1].toLowerCase() };

  const github = GITHUB_PROFILE.exec(text);
  if (github) return { kind: "github_profile", login: github[1] };

  const notebook = classifyNotebook(text);
  if (notebook) return notebook;

  return invalid("unsupported_input");
}
