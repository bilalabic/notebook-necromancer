import type {
  CheckOutcome,
  PaperRecord,
  PulseCheck,
  RepositoryInfo,
  VerificationLevel,
} from "@/lib/types";
import { emogiReport } from "@/lib/demo/emogi-report";

/**
 * The nine demo papers from docs/demo-papers.md. Titles, venues, dates, DOIs, repositories and
 * notebook paths are real. Check histories, labels and reports are illustrative: no engine run
 * has happened yet. No number from any paper's results appears here.
 */

export const DEMO_TODAY = "2026-12-03";

interface CheckExtra {
  level?: VerificationLevel;
  fixed?: boolean;
}

function chk(
  key: string,
  n: number,
  date: string,
  outcome: CheckOutcome,
  note: string,
  extra: CheckExtra = {},
): PulseCheck {
  return { id: `${key}-c${n}`, n, date, outcome, note, ...extra };
}

function repo(
  name: string,
  license: string | null,
  lastPush: string,
  notebookCount: number,
): RepositoryInfo {
  return { name, url: `https://github.com/${name}`, license, lastPush, notebookCount };
}

const ranNote = "The notebook ran as published.";

const pac2bayes: PaperRecord = {
  id: "pac2bayes",
  title: "Learning under Model Misspecification: Applications to Variational and Ensemble methods",
  venue: "arXiv",
  publishedOn: "2019-12-18",
  publishedNote: "arXiv v1",
  doi: "10.48550/arXiv.1912.08335",
  doiUrl: "https://doi.org/10.48550/arXiv.1912.08335",
  paperUrl: "https://arxiv.org/abs/1912.08335",
  repository: repo("PGM-Lab/PAC2BAYES", "Apache-2.0", "2023-03-29", 6),
  notebook: "notebooks/PAC2-Variational-LinearRegression.ipynb",
  label: "Not automatically repairable",
  reasonCode: "no_automatic_fix",
  levelReached: 0,
  checkedAt: "2026-11-30",
  lastCheckFailedAt: null,
  badgeText: "Necromancer: Not automatically repairable",
  checks: [
    chk("pac2bayes", 1, "2026-09-14", "flat", "The notebook stops at the import of tensorflow_probability.edward2.", { level: 0 }),
    chk("pac2bayes", 2, "2026-10-12", "flat", "Same stop.", { level: 0 }),
    chk("pac2bayes", 3, "2026-11-09", "flat", "Same stop.", { level: 0 }),
    chk("pac2bayes", 4, "2026-11-30", "flat", "Same stop.", { level: 0 }),
  ],
  running: null,
  historySummary:
    "Four checks since September 2026. The line lay flat each time: the notebook stops at an import that current TensorFlow Probability no longer ships.",
  report: null,
  dataKind: "demo",
};

const syntactic: PaperRecord = {
  id: "syntactic-generalization",
  title: "A Systematic Assessment of Syntactic Generalization in Neural Language Models",
  venue: "arXiv / ACL 2020",
  publishedOn: "2020-05-07",
  publishedNote: "arXiv v1",
  doi: "10.48550/arXiv.2005.03692",
  doiUrl: "https://doi.org/10.48550/arXiv.2005.03692",
  paperUrl: "https://arxiv.org/abs/2005.03692",
  repository: repo("cpllab/syntactic-generalization", "MIT", "2021-06-18", 1),
  notebook: "notebooks/main.ipynb",
  label: "Reproducible",
  reasonCode: "ran_as_published",
  levelReached: 1,
  checkedAt: "2026-11-30",
  lastCheckFailedAt: null,
  badgeText: "Necromancer: Reproducible",
  checks: [
    chk("syntactic", 1, "2026-08-03", "beat", ranNote, { level: 1 }),
    chk("syntactic", 2, "2026-09-07", "beat", ranNote, { level: 1 }),
    chk("syntactic", 3, "2026-10-05", "beat", ranNote, { level: 1 }),
    chk("syntactic", 4, "2026-11-02", "beat", ranNote, { level: 1 }),
    chk("syntactic", 5, "2026-11-30", "beat", ranNote, { level: 1 }),
  ],
  running: null,
  historySummary: "Five checks since August 2026. The notebook ran every time.",
  report: null,
  dataKind: "demo",
};

const energetic: PaperRecord = {
  id: "energetic-materials",
  title: "Applying machine learning techniques to predict the properties of energetic materials",
  venue: "Scientific Reports",
  publishedOn: "2018-06-13",
  publishedNote: "journal, first online",
  doi: "10.1038/s41598-018-27344-x",
  doiUrl: "https://doi.org/10.1038/s41598-018-27344-x",
  paperUrl: "https://www.nature.com/articles/s41598-018-27344-x",
  repository: repo("delton137/Machine-Learning-Energetic-Molecules-Notebooks", "MIT", "2021-04-07", 11),
  notebook: "notebooks/Coordinate_generation_from_SMILES.ipynb",
  label: "Not checked yet",
  reasonCode: null,
  levelReached: null,
  checkedAt: null,
  lastCheckFailedAt: null,
  badgeText: "Necromancer: Not checked yet",
  checks: [],
  running: null,
  historySummary: "No check has finished for this paper yet.",
  report: null,
  dataKind: "demo",
};

const isotropy: PaperRecord = {
  id: "isotropy-rescience",
  title: "[Re] A Cluster-based Approach for Improving Isotropy in Contextual Embedding Space",
  venue: "ReScience C",
  publishedOn: "2022-05-23",
  publishedNote: "Zenodo record of the article",
  doi: "10.5281/zenodo.6574649",
  doiUrl: "https://doi.org/10.5281/zenodo.6574649",
  paperUrl: "https://doi.org/10.5281/zenodo.6574649",
  repository: repo("bendzu/isotropy_reproduction", null, "2022-04-21", 11),
  notebook: "src/Main_experiment.ipynb",
  label: "Reproducible with a tested fix",
  reasonCode: "fix_tested",
  levelReached: 1,
  checkedAt: "2026-11-23",
  lastCheckFailedAt: null,
  badgeText: "Necromancer: Reproducible with a tested fix",
  checks: [
    chk("isotropy", 1, "2026-09-21", "flat", "The environment file lists Windows-only packages and cannot be solved on Linux.", { level: 0 }),
    chk("isotropy", 2, "2026-10-19", "flat", "Same stop.", { level: 0 }),
    chk("isotropy", 3, "2026-11-16", "flat", "Same stop.", { level: 0 }),
    chk("isotropy", 4, "2026-11-23", "beat", "Beats again. A tested fix builds the environment without the Windows-only packages.", { level: 1, fixed: true }),
  ],
  running: null,
  historySummary:
    "Four checks since September 2026. The line lay flat for three, then beat again after a tested fix.",
  report: null,
  dataKind: "demo",
};

const fairness: PaperRecord = {
  id: "fairness-rescience",
  title: "[Re] Replication Study of \u201CFairness and Bias in Online Selection\u201D",
  venue: "ReScience C",
  publishedOn: "2022-05-23",
  publishedNote: "Zenodo record of the article",
  doi: "10.5281/zenodo.6574689",
  doiUrl: "https://doi.org/10.5281/zenodo.6574689",
  paperUrl: "https://doi.org/10.5281/zenodo.6574689",
  repository: repo("pimpraat/FACT-Ai", null, "2022-05-23", 14),
  notebook: "python implementation/prophet/prophet_results.ipynb",
  label: "Reproducible",
  reasonCode: "ran_as_published",
  levelReached: 1,
  checkedAt: "2026-11-23",
  lastCheckFailedAt: "2026-11-28",
  badgeText: "Necromancer: Reproducible",
  checks: [
    chk("fairness", 1, "2026-08-24", "beat", ranNote, { level: 1 }),
    chk("fairness", 2, "2026-09-28", "beat", ranNote, { level: 1 }),
    chk("fairness", 3, "2026-10-26", "beat", ranNote, { level: 1 }),
    chk("fairness", 4, "2026-11-23", "beat", ranNote, { level: 1 }),
    chk("fairness", 5, "2026-11-28", "lift", "Did not finish. An outage interrupted the check."),
  ],
  running: null,
  historySummary:
    "Five checks since August 2026. The notebook ran in four. The latest check did not finish; the label is from the check before it.",
  report: null,
  dataKind: "demo",
};

const emogi: PaperRecord = {
  id: "emogi",
  title:
    "Integration of multiomics data with graph convolutional networks to identify new cancer genes and their associated molecular mechanisms",
  venue: "Nature Machine Intelligence",
  publishedOn: "2021-04-12",
  publishedNote: "journal, first online",
  doi: "10.1038/s42256-021-00325-y",
  doiUrl: "https://doi.org/10.1038/s42256-021-00325-y",
  paperUrl: "https://www.nature.com/articles/s42256-021-00325-y",
  repository: repo("schulter/EMOGI", "GPL-3.0", "2022-05-17", 42),
  notebook: "example/create_toy_example.ipynb",
  label: "Reproducible with a tested fix",
  reasonCode: "fix_tested",
  levelReached: 1,
  checkedAt: "2026-12-01",
  lastCheckFailedAt: null,
  badgeText: "Necromancer: Reproducible with a tested fix",
  checks: [
    chk("emogi", 1, "2026-06-15", "flat", "The environment builds. The notebook stops at the unpinned GitHub installs.", { level: 0 }),
    chk("emogi", 2, "2026-07-27", "flat", "Same stop.", { level: 0 }),
    chk("emogi", 3, "2026-09-07", "flat", "Same stop.", { level: 0 }),
    chk("emogi", 4, "2026-10-12", "flat", "Same stop.", { level: 0 }),
    chk("emogi", 5, "2026-11-10", "lift", "Did not finish. An outage interrupted the check."),
    chk("emogi", 6, "2026-12-01", "beat", "Beats again. A tested fix pins gcn and DeepExplain.", { level: 1, fixed: true }),
  ],
  running: null,
  historySummary:
    "Six checks, June to December 2026. The line lay flat for four checks, the pen lifted once during an outage, and the line beat again on 2026-12-01.",
  report: emogiReport,
  dataKind: "demo",
};

const malaria: PaperRecord = {
  id: "malaria-cnn",
  title:
    "Pre-trained convolutional neural networks as feature extractors toward improved malaria parasite detection in thin blood smear images",
  venue: "PeerJ",
  publishedOn: "2018-04-16",
  publishedNote: "journal",
  doi: "10.7717/peerj.4568",
  doiUrl: "https://doi.org/10.7717/peerj.4568",
  paperUrl: "https://peerj.com/articles/4568/",
  repository: repo("sivaramakrishnan-rajaraman/CNN-for-malaria-parasite-detection", null, "2018-12-14", 2),
  notebook: "Pretrained CNNs for Malaria Parasite Detection.ipynb",
  label: "Code or data unavailable",
  reasonCode: "data_missing",
  levelReached: 0,
  checkedAt: "2026-11-23",
  lastCheckFailedAt: null,
  badgeText: "Necromancer: Code or data unavailable",
  checks: [
    chk("malaria", 1, "2026-09-28", "flat", "The data folders and the saved weights are not in the repository.", { level: 0 }),
    chk("malaria", 2, "2026-10-26", "flat", "Same stop.", { level: 0 }),
    chk("malaria", 3, "2026-11-23", "flat", "Same stop. The data is reported as missing, not replaced.", { level: 0 }),
  ],
  running: null,
  historySummary:
    "Three checks since September 2026. The line lay flat each time: the notebook needs data and weights that the repository does not hold.",
  report: null,
  dataKind: "demo",
};

const multimodal: PaperRecord = {
  id: "multimodal-emotion",
  title: "Comparing supervised and unsupervised approaches to multimodal emotion recognition",
  venue: "PeerJ Computer Science",
  publishedOn: "2021-12-24",
  publishedNote: "journal",
  doi: "10.7717/peerj-cs.804",
  doiUrl: "https://doi.org/10.7717/peerj-cs.804",
  paperUrl: "https://peerj.com/articles/cs-804/",
  repository: repo("marferca/multimodal-emotion-recognition", null, "2021-12-24", 14),
  notebook: "3.supervised_learning/late_fusion/code/0_0_audio_modeling.ipynb",
  label: "Reproducible",
  reasonCode: "ran_as_published",
  levelReached: 1,
  checkedAt: "2026-11-30",
  lastCheckFailedAt: null,
  badgeText: "Necromancer: Reproducible",
  checks: [
    chk("multimodal", 1, "2026-09-14", "beat", ranNote, { level: 1 }),
    chk("multimodal", 2, "2026-10-12", "beat", ranNote, { level: 1 }),
    chk("multimodal", 3, "2026-11-09", "beat", ranNote, { level: 1 }),
    chk("multimodal", 4, "2026-11-30", "beat", ranNote, { level: 1 }),
  ],
  running: null,
  historySummary: "Four checks since September 2026. The notebook ran every time.",
  report: null,
  dataKind: "demo",
};

const movies: PaperRecord = {
  id: "movie-scenes",
  title: "Towards story-based classification of movie scenes",
  venue: "PLOS ONE",
  publishedOn: "2020-02-11",
  publishedNote: "journal",
  doi: "10.1371/journal.pone.0228579",
  doiUrl: "https://doi.org/10.1371/journal.pone.0228579",
  paperUrl: "https://journals.plos.org/plosone/article?id=10.1371/journal.pone.0228579",
  repository: repo("llafcode/The_FSD_dataset", null, "2020-01-14", 1),
  notebook: "Story Related Scene Classification in the Flintstones.ipynb",
  label: "Reproducible",
  reasonCode: "ran_as_published",
  levelReached: 1,
  checkedAt: "2026-11-30",
  lastCheckFailedAt: null,
  badgeText: "Necromancer: Reproducible",
  checks: [
    chk("movies", 1, "2026-08-17", "beat", ranNote, { level: 1 }),
    chk("movies", 2, "2026-09-21", "beat", ranNote, { level: 1 }),
    chk("movies", 3, "2026-10-26", "beat", ranNote, { level: 1 }),
    chk("movies", 4, "2026-11-30", "beat", ranNote, { level: 1 }),
  ],
  running: {
    n: 5,
    startedAt: "2026-12-03T14:12:00Z",
    stageId: "building_environment",
    stageLabel: "Building environment",
  },
  historySummary:
    "Four checks since August 2026. The notebook ran every time. Check 5 is running now.",
  report: null,
  dataKind: "demo",
};

/** Order of docs/demo-papers.md. */
export const demoPapers: PaperRecord[] = [
  pac2bayes,
  syntactic,
  energetic,
  isotropy,
  fairness,
  emogi,
  malaria,
  multimodal,
  movies,
];
