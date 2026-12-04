// Covers web-panel R1, R6: lib/inputs.ts classifies every accepted target input form and rejects
// the rest; components/targets/detect-format.ts calls it and keeps the results it gave before.
// All identifiers below are synthetic (the ORCID iDs are the documented ORCID sample range).
import { expect, test } from "@playwright/test";

import {
  checkQuery,
  detectFormat,
  orcidChecksumOk as orcidChecksumOkFromDetect,
  orcidTypo,
} from "../../components/targets/detect-format";
import { ACCEPTED_KINDS, classify, orcidChecksumOk } from "../../lib/inputs";

const GH = "https://github.com/acme-lab/toy-repo/blob/main/notebooks/demo.ipynb";

test.describe("Covers web-panel R1: classify accepts every documented form", () => {
  const cases: [string, ReturnType<typeof classify>][] = [
    // DOI: bare, doi: prefix, doi.org and dx.doi.org URLs.
    ["10.5555/12345678", { kind: "doi", value: "10.5555/12345678" }],
    ["doi:10.5555/12345678", { kind: "doi", value: "10.5555/12345678" }],
    ["DOI: 10.5555/abc.def-1", { kind: "doi", value: "10.5555/abc.def-1" }],
    ["https://doi.org/10.5555/12345678", { kind: "doi", value: "10.5555/12345678" }],
    ["http://dx.doi.org/10.5555/12345678", { kind: "doi", value: "10.5555/12345678" }],
    // arXiv: new and old style, version suffix, abs and pdf URLs.
    ["2101.00001", { kind: "arxiv", value: "2101.00001" }],
    ["arXiv:2101.00001v3", { kind: "arxiv", value: "2101.00001v3" }],
    ["hep-th/9901001", { kind: "arxiv", value: "hep-th/9901001" }],
    ["math.GT/0309136v2", { kind: "arxiv", value: "math.GT/0309136v2" }],
    ["https://arxiv.org/abs/2101.00001", { kind: "arxiv", value: "2101.00001" }],
    ["https://www.arxiv.org/pdf/2101.00001v2.pdf", { kind: "arxiv", value: "2101.00001v2" }],
    // ORCID: bare, URL, lower-case check character.
    ["0000-0002-1825-0097", { kind: "orcid", value: "0000-0002-1825-0097" }],
    ["https://orcid.org/0000-0001-5109-3700", { kind: "orcid", value: "0000-0001-5109-3700" }],
    ["0000-0002-1694-233x", { kind: "orcid", value: "0000-0002-1694-233X" }],
    // GitHub profile.
    ["github.com/acme-lab", { kind: "github_profile", login: "acme-lab" }],
    ["https://github.com/acme-lab/", { kind: "github_profile", login: "acme-lab" }],
    ["https://www.github.com/a", { kind: "github_profile", login: "a" }],
    // ROR: bare and URL.
    ["03yrm5c26", { kind: "ror", value: "03yrm5c26" }],
    ["https://ror.org/03YRM5C26", { kind: "ror", value: "03yrm5c26" }],
    // Notebooks: Kaggle, Drive-hosted Colab, and the four GitHub spellings.
    [
      "https://www.kaggle.com/code/acme/toy-notebook",
      { kind: "notebook", source: "kaggle", url: "https://www.kaggle.com/code/acme/toy-notebook" },
    ],
    [
      "https://kaggle.com/code/acme/toy-notebook?scriptVersionId=1#top",
      { kind: "notebook", source: "kaggle", url: "https://kaggle.com/code/acme/toy-notebook" },
    ],
    [
      "https://colab.research.google.com/drive/1AbCdEfGhIjKlMnOp",
      {
        kind: "notebook",
        source: "colab",
        url: "https://colab.research.google.com/drive/1AbCdEfGhIjKlMnOp",
      },
    ],
    [GH, { kind: "notebook", source: "github", url: GH }],
    [
      "https://raw.githubusercontent.com/acme-lab/toy-repo/main/notebooks/demo.ipynb",
      {
        kind: "notebook",
        source: "github",
        url: "https://raw.githubusercontent.com/acme-lab/toy-repo/main/notebooks/demo.ipynb",
      },
    ],
    [
      "https://nbviewer.org/github/acme-lab/toy-repo/blob/main/notebooks/demo.ipynb",
      {
        kind: "notebook",
        source: "github",
        url: "https://nbviewer.org/github/acme-lab/toy-repo/blob/main/notebooks/demo.ipynb",
      },
    ],
    [
      "https://colab.research.google.com/github/acme-lab/toy-repo/blob/main/notebooks/demo.ipynb",
      {
        kind: "notebook",
        source: "github",
        url: "https://colab.research.google.com/github/acme-lab/toy-repo/blob/main/notebooks/demo.ipynb",
      },
    ],
    // The host is case-insensitive.
    [
      "HTTPS://GitHub.com/acme-lab/toy-repo/blob/v1/demo.ipynb",
      { kind: "notebook", source: "github", url: "https://github.com/acme-lab/toy-repo/blob/v1/demo.ipynb" },
    ],
  ];

  for (const [input, expected] of cases) {
    test(`accepts ${input}`, () => {
      expect(classify(input)).toEqual(expected);
    });
  }

  test("surrounding whitespace is ignored", () => {
    expect(classify("  0000-0002-1825-0097\n")).toEqual({
      kind: "orcid",
      value: "0000-0002-1825-0097",
    });
  });

  test("classification is idempotent: a classified value classifies to itself", () => {
    for (const [input] of cases) {
      const first = classify(input);
      if (first.kind === "invalid") throw new Error(`${input} should be accepted`);
      const text =
        first.kind === "github_profile"
          ? `github.com/${first.login}`
          : first.kind === "notebook"
            ? first.url
            : first.value;
      expect(classify(text)).toEqual(first);
    }
  });

  test("the four GitHub spellings of one file are all source github", () => {
    const spellings = [
      "https://github.com/acme-lab/toy-repo/blob/main/nb/x.ipynb",
      "https://raw.githubusercontent.com/acme-lab/toy-repo/main/nb/x.ipynb",
      "https://nbviewer.org/github/acme-lab/toy-repo/blob/main/nb/x.ipynb",
      "https://colab.research.google.com/github/acme-lab/toy-repo/blob/main/nb/x.ipynb",
    ];
    for (const s of spellings) {
      const got = classify(s);
      expect(got.kind).toBe("notebook");
      if (got.kind === "notebook") expect(got.source).toBe("github");
    }
  });
});

test.describe("Covers web-panel R1: classify rejects what is not accepted", () => {
  const rejected = [
    "",
    "   ",
    "hello world",
    "Ada Lovelace",
    "10.55/short", // DOI registrant code too short
    "https://example.com/paper.pdf",
    "https://example.com/nb.ipynb", // not a notebook host the resolver reads
    "https://gitlab.com/acme-lab/toy-repo/-/blob/main/demo.ipynb",
    "https://github.com/acme-lab/toy-repo", // a repository, not a profile or a notebook
    "https://github.com/acme-lab/toy-repo/blob/main/README.md", // not an .ipynb
    "https://github.com/acme-lab/toy-repo/tree/main/notebooks",
    "https://github.com/acme-lab/toy-repo/blob/demo.ipynb", // no ref and path pair
    "https://github.com/acme-lab/toy-repo/blob/main/.ipynb", // empty file name
    "https://raw.githubusercontent.com/acme-lab/toy-repo/demo.ipynb", // no ref
    "https://nbviewer.org/github/acme-lab/toy-repo/blob/main/README.md",
    "https://nbviewer.org/url/example.com/nb.ipynb",
    "https://colab.research.google.com/github/acme-lab/toy-repo/blob/main/README.md",
    "https://colab.research.google.com/",
    "https://www.kaggle.com/datasets/acme/toy-dataset",
    "https://www.kaggle.com/code/acme", // no slug
    "ftp://github.com/acme-lab/toy-repo/blob/main/demo.ipynb",
    "javascript:alert(1)",
    "0000-0002-1825-009", // one digit short
    "0000-0002-1825-00977",
    "https://ror.org/abc", // not a ROR ID
  ];

  for (const input of rejected) {
    test(`rejects ${JSON.stringify(input)} with the accepted list`, () => {
      const got = classify(input);
      expect(got.kind).toBe("invalid");
      if (got.kind === "invalid") {
        expect(got.accepted).toEqual([...ACCEPTED_KINDS]);
        expect(got.accepted).toEqual([
          "doi",
          "arxiv",
          "orcid",
          "github_profile",
          "ror",
          "notebook",
        ]);
        expect(got.reason).toBe("unsupported_input");
      }
    });
  }

  test("the accepted list handed back is a copy", () => {
    const got = classify("nope");
    if (got.kind !== "invalid") throw new Error("expected invalid");
    got.accepted.push("x");
    const again = classify("nope");
    if (again.kind !== "invalid") throw new Error("expected invalid");
    expect(again.accepted).not.toContain("x");
  });
});

test.describe("Covers web-panel R1: ORCID ISO 7064 11,2 checksum", () => {
  // Synthetic iDs from the ORCID documented sample range, plus mutations of their check digit.
  const valid = ["0000-0002-1825-0097", "0000-0001-5109-3700", "0000-0002-1694-233X"];

  for (const id of valid) {
    test(`${id} passes`, () => {
      expect(orcidChecksumOk(id)).toBe(true);
      expect(classify(id)).toEqual({ kind: "orcid", value: id });
      expect(classify(`https://orcid.org/${id}`)).toEqual({ kind: "orcid", value: id });
    });
  }

  test("every wrong check character is rejected as invalid_orcid", () => {
    for (const id of valid) {
      const body = id.slice(0, -1);
      const good = id.slice(-1);
      for (const ch of "0123456789X") {
        if (ch === good) continue;
        const wrong = `${body}${ch}`;
        expect(orcidChecksumOk(wrong)).toBe(false);
        const got = classify(wrong);
        expect(got.kind).toBe("invalid");
        if (got.kind === "invalid") {
          expect(got.reason).toBe("invalid_orcid");
          expect(got.accepted).toEqual([...ACCEPTED_KINDS]);
        }
        expect(classify(`https://orcid.org/${wrong}`).kind).toBe("invalid");
      }
    }
  });

  test("the checksum function refuses malformed text", () => {
    expect(orcidChecksumOk("")).toBe(false);
    expect(orcidChecksumOk("0000-0002-1825")).toBe(false);
    expect(orcidChecksumOk("abcd-0002-1825-0097")).toBe(false);
  });

  test("detect-format re-exports the same checksum", () => {
    expect(orcidChecksumOkFromDetect).toBe(orcidChecksumOk);
  });
});

test.describe("Covers web-panel R1, R6: detect-format results are unchanged", () => {
  // What detectFormat returned before it called classify, for the inputs of the add-target form.
  const baseline: [string, { kind: string; normalized: string }][] = [
    ["", { kind: "unknown", normalized: "" }],
    ["10.5555/12345678", { kind: "doi", normalized: "10.5555/12345678" }],
    ["doi:10.5555/12345678", { kind: "doi", normalized: "10.5555/12345678" }],
    ["https://doi.org/10.5555/12345678", { kind: "doi", normalized: "10.5555/12345678" }],
    ["2101.00001v2", { kind: "arxiv", normalized: "2101.00001v2" }],
    ["https://arxiv.org/abs/2101.00001", { kind: "arxiv", normalized: "2101.00001" }],
    ["hep-th/9901001", { kind: "arxiv", normalized: "hep-th/9901001" }],
    ["0000-0002-1825-0097", { kind: "orcid", normalized: "0000-0002-1825-0097" }],
    ["https://orcid.org/0000-0002-1694-233x", { kind: "orcid", normalized: "0000-0002-1694-233X" }],
    // A bad checksum is not an iD, and its shape keeps it from being read as a name.
    ["0000-0002-1825-0098", { kind: "unknown", normalized: "0000-0002-1825-0098" }],
    ["03yrm5c26", { kind: "ror", normalized: "03yrm5c26" }],
    ["https://ror.org/03YRM5C26", { kind: "ror", normalized: "03yrm5c26" }],
    ["github.com/acme-lab", { kind: "github_profile", normalized: "acme-lab" }],
    ["https://github.com/acme-lab/", { kind: "github_profile", normalized: "acme-lab" }],
    [GH, { kind: "notebook_url", normalized: GH }],
    [
      "https://github.com/acme-lab/toy-repo/blob/main/demo.ipynb?plain=1#L3",
      { kind: "notebook_url", normalized: "https://github.com/acme-lab/toy-repo/blob/main/demo.ipynb" },
    ],
    [
      "https://raw.githubusercontent.com/acme-lab/toy-repo/main/demo.ipynb",
      {
        kind: "notebook_url",
        normalized: "https://raw.githubusercontent.com/acme-lab/toy-repo/main/demo.ipynb",
      },
    ],
    [
      "https://nbviewer.org/github/acme-lab/toy-repo/blob/main/demo.ipynb",
      {
        kind: "notebook_url",
        normalized: "https://nbviewer.org/github/acme-lab/toy-repo/blob/main/demo.ipynb",
      },
    ],
    [
      "https://colab.research.google.com/github/acme-lab/toy-repo/blob/main/demo.ipynb",
      {
        kind: "notebook_url",
        normalized: "https://colab.research.google.com/github/acme-lab/toy-repo/blob/main/demo.ipynb",
      },
    ],
    [
      "https://colab.research.google.com/drive/1AbCdEfGhIjKlMnOp",
      {
        kind: "notebook_url",
        normalized: "https://colab.research.google.com/drive/1AbCdEfGhIjKlMnOp",
      },
    ],
    [
      "https://www.kaggle.com/code/acme/toy-notebook",
      { kind: "notebook_url", normalized: "https://www.kaggle.com/code/acme/toy-notebook" },
    ],
    // Names: whitespace collapsed, any script.
    ["Ada   Lovelace", { kind: "name", normalized: "Ada Lovelace" }],
    ["Universität Beispielstadt", { kind: "name", normalized: "Universität Beispielstadt" }],
    ["x", { kind: "unknown", normalized: "x" }],
    ["12345", { kind: "unknown", normalized: "12345" }],
    ["https://example.com/paper.pdf", { kind: "unknown", normalized: "https://example.com/paper.pdf" }],
  ];

  for (const [input, expected] of baseline) {
    test(`detectFormat(${JSON.stringify(input)})`, () => {
      expect(detectFormat(input)).toEqual(expected);
    });
  }

  test("a link the resolver would not read is no longer taken for a notebook", () => {
    // The old shape check took any .ipynb URL and any Kaggle path; the one classifier mirrors the
    // resolver, so the form now says so before a job is enqueued.
    for (const input of [
      "https://example.com/nb.ipynb",
      "https://www.kaggle.com/acme/toy-notebook",
      "https://github.com/acme-lab/toy-repo/blob/main/README.md",
    ]) {
      expect(detectFormat(input)).toEqual({ kind: "unknown", normalized: input });
    }
  });

  test("orcidTypo flags a wrong check character and nothing else", () => {
    expect(orcidTypo("0000-0002-1825-0098")).toBe(true);
    expect(orcidTypo("https://orcid.org/0000-0002-1825-0098")).toBe(true);
    expect(orcidTypo("0000-0002-1825-0097")).toBe(false);
    expect(orcidTypo("Ada Lovelace")).toBe(false);
  });

  test("checkQuery keeps its answers per tab", () => {
    expect(checkQuery("paper", "10.5555/12345678")).toEqual({
      ok: true,
      detected: { kind: "doi", normalized: "10.5555/12345678" },
    });
    expect(checkQuery("paper", "0000-0002-1825-0097")).toEqual({
      ok: false,
      message: "That is an ORCID iD. Use the Person tab for it.",
    });
    expect(checkQuery("person", "0000-0002-1825-0098")).toEqual({
      ok: false,
      message:
        "That has the shape of an ORCID iD, but its last character does not match. Check it for a typo.",
    });
    expect(checkQuery("person", "Ada Lovelace")).toEqual({
      ok: true,
      detected: { kind: "name", normalized: "Ada Lovelace" },
    });
    expect(checkQuery("paper", "hello world")).toEqual({
      ok: false,
      message: "Enter a DOI, an arXiv ID or a link to a notebook on GitHub, Kaggle or Colab.",
    });
  });

  test("detectFormat agrees with classify on every accepted input", () => {
    for (const [input, expected] of baseline) {
      const got = classify(input);
      if (got.kind === "invalid") continue;
      const detected = detectFormat(input);
      expect(detected.kind).toBe(got.kind === "notebook" ? "notebook_url" : got.kind);
      expect(expected.kind).toBe(detected.kind);
    }
  });
});
