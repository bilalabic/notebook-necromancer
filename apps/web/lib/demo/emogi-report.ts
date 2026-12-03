import type { Report } from "@/lib/types";

/**
 * Illustrative report for the EMOGI paper (docs/demo-papers.md, paper 6). No engine run has
 * happened yet. Paper and repository facts are real; the run story is an example.
 * The pin is written as a placeholder on purpose: no commit hash is invented.
 */
export const emogiReport: Report = {
  id: "report-emogi-6",
  checkNumber: 6,
  checkedAt: "2026-12-01",
  finalState: "repaired",
  label: "Reproducible with a tested fix",
  levelReached: 1,
  findings: [
    {
      id: "emogi-f1",
      title: "Two packages install from GitHub without a commit",
      kind: "plumbing",
      whatBroke: [
        "The notebook example/create_toy_example.ipynb needs two packages, gcn and DeepExplain, that the README installs from GitHub without naming a commit. What installs depends on the day a check runs, not on the paper's date. Checks 1 to 4 stopped at those installs.",
      ],
      classNote:
        "Class: plumbing. The fix touches versions and installs only. No formula, parameter or data rule changes.",
      evidence: {
        caption: "Install steps in the README. The repository has no environment file.",
        head: ["Package", "How the README installs it"],
        rows: [
          { key: "tensorflow", value: "Pinned: ==1.15.3, tested on Python 3.6" },
          { key: "h5py, mygene", value: "No version named" },
          { key: "gcn", value: "GitHub HEAD, no commit named" },
          { key: "DeepExplain", value: "GitHub HEAD, no commit named" },
        ],
      },
      fix: {
        description:
          "Pin both packages to their last commit on or before the publication date. Nothing newer than 2021-04-12 is installed.",
        target: "README install step",
        diff: [
          { kind: "del", text: "gcn          GitHub HEAD" },
          { kind: "add", text: "gcn          @<last commit on or before 2021-04-12>" },
          { kind: "del", text: "DeepExplain  GitHub HEAD" },
          { kind: "add", text: "DeepExplain  @<last commit on or before 2021-04-12>" },
        ],
        status: "tried_works",
        statusText: "tried in sandbox, works",
        footnote:
          "Not applied to the authors' repository. The decision stays with the authors.",
      },
      needsAuthorAttention: false,
    },
  ],
  claims: [],
  claimsNote:
    "No claims were compared in this check. Claims are compared at level 2, and this check reached level 1.",
  environment: [
    { term: "Revision", detail: "Default branch, last push 2022-05-17" },
    { term: "Environment file", detail: "None in the repository" },
    { term: "Pinned in README", detail: "tensorflow==1.15.3, tested on Python 3.6" },
    { term: "Date cutoff", detail: "2021-04-12" },
    { term: "Input", detail: "example/toy_example.h5, in the repository" },
    { term: "Notebooks run", detail: "1 of 42" },
  ],
  links: {
    dead: [
      {
        label: "DigSEE host",
        url: "210.107.182.61/digseeOld/",
        note: "The optional DigSEE host refuses connections.",
      },
    ],
    couldNotCheck: [
      { label: "COSMIC", note: "Needs registration. The engine does not sign in." },
      { label: "OMIM", note: "Needs registration. The engine does not sign in." },
      { label: "OncoKB", note: "Needs registration. The engine does not sign in." },
    ],
    recovered: [],
    works: [
      {
        label: "Pretrained models",
        url: "owww.molgen.mpg.de/~sasse/EMOGI/",
        note: "The pretrained models still list.",
      },
      {
        label: "NCG gene list",
        note: "The URL redirects to network-cancer-genes.org over plain HTTP.",
      },
    ],
    outages: [],
  },
  stages: [
    { id: "queued", label: "Queued", state: "done" },
    { id: "resolving", label: "Resolving", state: "done" },
    { id: "link_check", label: "Link check", state: "done" },
    { id: "building_environment", label: "Building environment", state: "done" },
    { id: "running", label: "Running", state: "done" },
    { id: "repairing", label: "Repairing", state: "done" },
    { id: "verifying", label: "Verifying", state: "done", note: "no claims at level 1" },
    { id: "reported", label: "Reported", state: "done" },
  ],
  currentVersion: {
    publishedOn: "2021-04-12",
    dateSource: "the journal's first online date",
    revisionNote:
      "The check used the default branch. Its last push, 2022-05-17, is later than the paper, so the code may differ from what the authors ran.",
  },
  badgeText: "Necromancer: Reproducible with a tested fix",
  badgeDate: "2026-12-01",
  pdfAvailable: false,
};
