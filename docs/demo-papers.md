# Demo papers

Candidate papers for the demo and the first public board. Each one has a public GitHub repo with Jupyter notebooks that run on a CPU. Five are expected to fail today and four may run as published, so the demo shows every outcome.

Checked on 2026-12-03. The lead confirmed, for all nine, that the DOI resolves (Crossref or DataCite), that the repo is public and not archived, and that the listed notebook paths exist (GitHub tree API). The "what likely breaks" items below preserve necro-scout's pre-run 2026-12-03 notes and are marked **verified** (seen in the code, the README or an HTTP response) or **suspected** (likely, not run at scouting time).

> **Live M5 execution update (2026-12-04):** All nine curated papers completed a clean end-to-end live run on EC2 (`9/9` reported with PDFs and SVG badges in `8m 53s`, `154` claims extracted, `0` false `Reproducible` badges). See [docs/deploy-status.md](deploy-status.md#m5-clean-live-end-to-end-rerun-9-curated-papers-on-9ffed72-2026-12-04) for the observed outcomes.

Wording follows the product's honesty rules: these notes describe the published code and data links, not the science. No result value from any paper is copied here.

## Summary

| # | Paper | Venue | Published | Expected | Main reason |
| --- | --- | --- | --- | --- | --- |
| 1 | Learning under Model Misspecification (PAC2BAYES) | arXiv | 2019-12-18 | likely fails | TensorFlow 1.15 and `tensorflow_probability.edward2`, no environment file |
| 2 | Syntactic Generalization in Neural Language Models | arXiv / ACL 2020 | 2020-05-07 | may run | figure data in the repo; unpinned scientific Python |
| 3 | ML to predict properties of energetic materials | Scientific Reports | 2018-06-13 | likely fails | unpinned external `mmltoolkit`; README notes known bugs |
| 4 | [Re] Cluster-based Approach for Improving Isotropy | ReScience C | 2022-05-23 | likely fails | Windows-only conda export; old `transformers` import path |
| 5 | [Re] Fairness and Bias in Online Selection | ReScience C | 2022-05-23 | may run | data committed in the repo; mostly pinned conda file |
| 6 | EMOGI: multiomics GCN for cancer genes | Nature Machine Intelligence | 2021-04-12 | likely fails | `tensorflow==1.15.3`; unpinned GitHub installs; one data host refuses connections |
| 7 | Pre-trained CNNs for malaria parasite detection | PeerJ | 2018-04-16 | likely fails | Keras 1 API names; data folders and weights not in the repo; dataset URL moved |
| 8 | Supervised vs unsupervised multimodal emotion recognition | PeerJ Computer Science | 2021-12-24 | may run | data in the repo; exact pins for Python 3.7 |
| 9 | Towards story-based classification of movie scenes | PLOS ONE | 2020-02-11 | may run | data in the repo; unpinned `shap` and `xgboost` |

## Demo roles

Decided 2026-12-03:

- **Main "likely fails" demo:** paper 6, EMOGI, run on `example/create_toy_example.ipynb` (its input `example/toy_example.h5` is in the repo, and the full notebooks need days or registered data).
- **Main "may run" demo:** paper 9, story-based classification of movie scenes (its data is in the repo).

The other seven stay on the public board as the wider sample.

## Papers

### 1. Learning under Model Misspecification: Applications to Variational and Ensemble methods
- Paper: [arXiv 1912.08335](https://arxiv.org/abs/1912.08335)
- DOI: 10.48550/arXiv.1912.08335
- Published: 2019-12-18 (arXiv v1; a NeurIPS 2020 version followed)
- Repo: [PGM-Lab/PAC2BAYES](https://github.com/PGM-Lab/PAC2BAYES) (Apache-2.0, last push 2023-03-29)
- Notebooks (6): `notebooks/FirstOrdervsSeconOrderBounds.ipynb`, `notebooks/Bayesian-LinearRegression.ipynb`, `notebooks/PAC2-Variational-LinearRegression.ipynb`, `notebooks/PAC2-Variational-SinusoidalData-NeuralNetwork.ipynb`, `notebooks/PAC2-Ensemble-SinusoidalData-NeuralNetwork.ipynb`, `notebooks/PAC2-Ensemble-MultiModalData-NeuralNetwork.ipynb`
- Dependencies: no file; the README names TensorFlow 1.15.0, TensorFlow Probability 0.8.0 and NumPy 1.18.4 in prose.
- Expected: likely fails
- What likely breaks:
  - Imports `tensorflow_probability.edward2`, which current TensorFlow Probability no longer ships (verified: import cell of `PAC2-Variational-LinearRegression.ipynb`).
  - With no environment file, a fresh install picks current releases that do not match the TF 1.15 code (suspected).
  - Data: generated inside the notebooks, so no link can go missing.

### 2. A Systematic Assessment of Syntactic Generalization in Neural Language Models
- Paper: [arXiv 2005.03692](https://arxiv.org/abs/2005.03692)
- DOI: 10.48550/arXiv.2005.03692
- Published: 2020-05-07 (arXiv v1; ACL 2020)
- Repo: [cpllab/syntactic-generalization](https://github.com/cpllab/syntactic-generalization) (MIT, last push 2021-06-18)
- Notebooks (1): `notebooks/main.ipynb`
- Dependencies: no file; the README asks for "basic scientific Python" without versions.
- Expected: may run as is
- What likely breaks:
  - Unpinned pandas, matplotlib and scipy may have changed APIs the notebook uses (suspected).
  - The figure inputs are in the repo, for example `data/raw/perplexity.csv` (verified). The training corpus is not distributed, but the README says it is only needed to retrain models, not for the figures.

### 3. Applying machine learning techniques to predict the properties of energetic materials
- Paper: [Scientific Reports](https://www.nature.com/articles/s41598-018-27344-x)
- DOI: 10.1038/s41598-018-27344-x
- Published: 2018-06-13 (journal, first online)
- Repo: [delton137/Machine-Learning-Energetic-Molecules-Notebooks](https://github.com/delton137/Machine-Learning-Energetic-Molecules-Notebooks) (MIT, last push 2021-04-07)
- Notebooks (11), including `notebooks/Coordinate_generation_from_SMILES.ipynb`, `notebooks/Huang_Massa_compare_featurizations.ipynb`, `notebooks/Huang_Massa_fingerprint_testing.ipynb`
- Dependencies: no file; the README requires the separate `delton137/mmltoolkit` repo, unpinned.
- Expected: likely fails
- What likely breaks:
  - Needs `mmltoolkit` from GitHub with no version; its last push was 2021-09-24 (verified: README and GitHub API).
  - The README says the notebooks contain "a few bugs and orphaned code fragments" (verified: README).
  - API drift in the toolkit and its chemistry dependencies (suspected).
  - Data: in the repo under `datasets/` (not opened).

### 4. [Re] A Cluster-based Approach for Improving Isotropy in Contextual Embedding Space
- Paper: [ReScience C](https://doi.org/10.5281/zenodo.6574649) (reproduction of [ACL 2021 short paper](https://aclanthology.org/2021.acl-short.73.pdf))
- DOI: 10.5281/zenodo.6574649
- Published: 2022-05-23 (Zenodo record of the ReScience C article)
- Repo: [bendzu/isotropy_reproduction](https://github.com/bendzu/isotropy_reproduction) (no license file, last push 2022-04-21)
- Notebooks (11), including `src/Main_experiment.ipynb`, `src/Punctuation_experiment.ipynb`, `src/RTE.ipynb`, `src/WiC.ipynb`, `src/SST2.ipynb`, `src/Layer_isotropy.ipynb`
- Dependencies: `environment.yml`, a conda export with exact pins (Python 3.8, TensorFlow 2.3.0, transformers 2.11.0).
- Expected: likely fails
- What likely breaks:
  - The conda export is Windows-only: it lists `pywin32`, `vs2015_runtime`, `win_inet_pton` and `winpty` (verified: `environment.yml`). It cannot be solved on Linux as is.
  - `src/Punctuation_experiment.ipynb` imports `transformers.tokenization_utils.TextInputPair`, a path from old transformers releases (verified: notebook source; failure suspected).
  - The README names `src/Verb_tense.ipynb`, but the file is `src/VerbTense.ipynb` (verified).
  - The STS data page returned a TLS certificate error to the scout's fetch, so its status is "could not be checked". GLUE and SuperGLUE downloads through `datasets` 1.14.0 were not checked.

### 5. [Re] Replication Study of "Fairness and Bias in Online Selection"
- Paper: [ReScience C](https://doi.org/10.5281/zenodo.6574689)
- DOI: 10.5281/zenodo.6574689
- Published: 2022-05-23 (Zenodo record of the ReScience C article)
- Repo: [pimpraat/FACT-Ai](https://github.com/pimpraat/FACT-Ai) (no license file, last push 2022-05-23)
- Notebooks (14), including `python implementation/prophet/prophet_results.ipynb`, `python implementation/prophet/prophet_extension_results.ipynb`, `python implementation/secretary/secretary_experiments_results.ipynb`
- Dependencies: `fact_ai.yml` (conda, Python 3.9.7, pinned pip packages; `scipy` and `dataframe_image` unpinned).
- Expected: may run as is
- What likely breaks:
  - `pillow==8.0.1` and Python 3.9 may not build on a current platform (suspected).
  - Unpinned `scipy` and `dataframe_image` can drift (suspected).
  - Data: committed as `.npy` and pickle files (verified); the secretary loader was not checked for external URLs.
  - The folder name `python implementation/` contains a space; the engine must quote paths.

### 6. Integration of multiomics data with graph convolutional networks to identify new cancer genes and their associated molecular mechanisms (EMOGI)
- Paper: [Nature Machine Intelligence](https://www.nature.com/articles/s42256-021-00325-y)
- DOI: 10.1038/s42256-021-00325-y
- Published: 2021-04-12 (journal, first online)
- Repo: [schulter/EMOGI](https://github.com/schulter/EMOGI) (GPL-3.0, last push 2022-05-17)
- Notebooks (42), including `example/create_toy_example.ipynb`, `analysis/performance_evaluation.ipynb`, `analysis/postprocessing.ipynb`, `analysis/newly_predicted_cancergenes.ipynb`, `pancancer/preprocessing/build_multiomics_container.ipynb`
- Dependencies: no file; the README gives `pip install tensorflow==1.15.3 h5py mygene ...` (only TensorFlow pinned) and installs `tkipf/gcn` and `DeepExplain` from GitHub HEAD.
- Expected: likely fails
- What likely breaks:
  - `tensorflow==1.15.3`, tested on Python 3.6 (verified: README); no wheel for current Python (suspected).
  - `gcn` and `DeepExplain` install from unpinned GitHub HEAD and are TF1-era code (verified: README; failure suspected).
  - Dataset paths are hard-coded at the top of `postprocessing.py` (verified: README).
  - The optional DigSEE host `http://210.107.182.61/digseeOld/` refuses connections (verified: ECONNREFUSED). The NCG gene list URL now redirects to `network-cancer-genes.org` over plain HTTP (verified).
  - The pretrained models at `owww.molgen.mpg.de/~sasse/EMOGI/` still list (verified), so model data is not lost.
  - Some label sources (COSMIC, OMIM, OncoKB) need registration (verified: README); the engine reports those inputs as unavailable, never substitutes them. For the demo use `example/create_toy_example.ipynb` (`example/toy_example.h5` is in the repo). Full LRP runs take days (verified: README).

### 7. Pre-trained convolutional neural networks as feature extractors toward improved malaria parasite detection in thin blood smear images
- Paper: [PeerJ](https://peerj.com/articles/4568/)
- DOI: 10.7717/peerj.4568
- Published: 2018-04-16 (journal)
- Repo: [sivaramakrishnan-rajaraman/CNN-for-malaria-parasite-detection](https://github.com/sivaramakrishnan-rajaraman/CNN-for-malaria-parasite-detection) (no license file, last push 2018-12-14)
- Notebooks (2): `Custom CNN for Malaria Parasite Detection.ipynb`, `Pretrained CNNs for Malaria Parasite Detection.ipynb`
- Dependencies: no file; the README lists Keras 2.2.0 and TensorFlow-GPU 1.9.0, other packages unversioned.
- Expected: likely fails
- What likely breaks:
  - Keras 1 keyword names `Model(input=..., output=...)`, `history['acc']`, `ModelCheckpoint(monitor='val_acc')` and `SGD(lr=...)` (verified: pretrained notebook).
  - `TensorBoard(batch_size=...)` was removed in newer Keras (suspected).
  - The `f1_mal/train`, `f1_mal/valid` and `f1_mal/test` folders and the saved weights file under `weights/` are not in the repo (verified: repo tree).
  - The README dataset URL `https://ceb.nlm.nih.gov/repositories/malaria-datasets/` returns HTTP 301 to an NLM downloads page that the scout could not render (verified redirect; availability could not be checked).
  - 100 epochs on about 22,000 images at 224x224 is far beyond a CPU time budget (verified: notebook values); level 1 must use a sample.

### 8. Comparing supervised and unsupervised approaches to multimodal emotion recognition
- Paper: [PeerJ Computer Science](https://peerj.com/articles/cs-804/)
- DOI: 10.7717/peerj-cs.804
- Published: 2021-12-24 (journal)
- Repo: [marferca/multimodal-emotion-recognition](https://github.com/marferca/multimodal-emotion-recognition) (no license file, last push 2021-12-24)
- Notebooks (14), including `3.supervised_learning/late_fusion/code/0_0_audio_modeling.ipynb`, `3.supervised_learning/late_fusion/code/1_0_video_modeling.ipynb`, `3.supervised_learning/late_fusion/code/2_fusion_techniques.ipynb`, `3.supervised_learning/early_fusion/code/early_fusion_modeling_egemaps_aus.ipynb`
- Dependencies: `requirements.txt` with exact pins (numpy 1.18.1, pandas 1.0.3, scikit-learn 0.22.1, scipy 1.4.1, ...; `jupyterlab` unpinned); the README says Python 3.7.
- Expected: may run as is
- What likely breaks:
  - The pins need Python 3.7 wheels, so the environment must be rebuilt with an old interpreter (verified pins; wheel availability suspected).
  - Data is in the repo and read through relative paths; no download URL in the notebook that was opened (verified for `0_0_audio_modeling.ipynb` only).

### 9. Towards story-based classification of movie scenes
- Paper: [PLOS ONE](https://journals.plos.org/plosone/article?id=10.1371/journal.pone.0228579)
- DOI: 10.1371/journal.pone.0228579
- Published: 2020-02-11 (journal)
- Repo: [llafcode/The_FSD_dataset](https://github.com/llafcode/The_FSD_dataset) (no license file, last push 2020-01-14)
- Notebooks (1): `Story Related Scene Classification in the Flintstones.ipynb`
- Dependencies: no file; imports `shap`, `xgboost` and scikit-learn unpinned (verified: import cell).
- Expected: may run as is
- What likely breaks:
  - `shap` and `xgboost` have changed APIs and NumPy requirements since 2020 (suspected).
  - Data is in the repo under `data/features/` and `data/final_annotations/` (verified). The raw videos on Google Drive are not needed by the notebook (link not checked).
  - The README still says code will be released "upon acceptance", though the notebook is present (verified).

## Not used

Rejected during scouting: repos with R, Julia or MATLAB only (`ocal-evaluation`, `olivercliff/inferring-networks-salmonella`, `rgoals/2019_Site-specific-potato-npk-model`), no notebooks (`andyzfchen/truncatedSVD`, `proger/vae`, `matteobrv/repro-homonymy-acl21`, `BigDataBiology/macrel2020benchmark`), GPU-only training (`seungjaeryanlee/pure-noise`, `Emory_Plaquebox_Paper`), data only on request (`hx2A/predictit_plos_one`, `PsyCap-MachineLearning`), and very large data (`mghneurotherapeutics/GalileoTACS`).
