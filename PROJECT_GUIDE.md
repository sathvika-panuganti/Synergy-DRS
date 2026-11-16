# Synergy-DRS project guide

## Inputs

The raw assay CSVs store two compound SMILES, a cell-line ID, and a synergy
score. Features are looked up by canonical SMILES or cell-line ID. Repeated
assay observations are kept. The DS and DRS maps supply two 165-value vectors
per pair and the Structure map supplies two length-100 vectors containing
substructure tokens and masks. A comparison uses a shared eligible cohort
across the three representations. Missing or invalid fields are counted by
dataset in the run's cohort report.

For the efficient benchmark the cell line is one-hot encoded using the
training-fold categories. The optional biological variant projects the
authors' 24,474-value profiles into at most 16 principal components. Each PCA
is fitted using the training-fold cell lines and applied to held-out profiles.

## Evaluation

The primary benchmark is DrugComb. Ten repeats of five-fold cross-validation
use quantile-binned synergy scores for stratification and keep each canonical
unordered drug pair in a single fold per repeat. All three representations
use the same outer folds. Fold scores are out-of-fold predictions. The
release compares pooled out-of-fold RMSE, MSE, MAE, R², Pearson, Spearman, and
ROC AUC for scores above 10. Paired RMSE intervals bootstrap whole drug
pairs, carrying their observations and predictions across all repeats.

The supplementary benchmarks run separate grouped five-fold comparisons
within ALMANAC, DrugCombDB, Oncology Screen, and O'Neil. Their overlaps with
DrugComb are documented in the benchmark overlap audit. The three non-serving
classical models use one complete DrugComb repeat. The compact biological
profile pilot uses one outer fold and is reported separately.

The author scripts provide classical hyperparameters and the public feature
vectors. The original fold assignments are unavailable. XGBoost uses the
released tree settings with CPU histograms for the paper-settings baseline.
Two alternatives were evaluated through inner grouped validation on one
repeat. The lower-learning-rate variant uses 260 trees, depth 8, learning
rate 0.18, and 90% row and column sampling. The repeated confirmation
applies these fixed settings to all three feature sets. It reuses the
DrugComb cohort and folds, so it is a paired method comparison.
Random Forest and AdaBoost use
the released tree counts and depth or learning rate, with seeds fixed.
LASSO uses the released alpha with training-fold standardization and explicit
convergence settings. The benchmark omits SynergyX. The paper reference is
[Mozaffarilegha and Gharaghani (2025)](https://doi.org/10.3389/fphar.2025.1614758).

## Artifacts

- `backend/models/research_bundle.joblib` contains the three CPU inference
  estimators, their feature encodings, and the observed DrugComb examples.
- `backend/models/research_bundle.json` contains the release ID and checksum.
- `frontend/data/model_report.json` is the versioned website evaluation.
- `results/research/` contains configs, logs, folds, predictions, metrics, and
  paired intervals. The training CLI can regenerate them from the raw tables.
  Top-level results from the earlier workflow are historical.

The older notebooks in `datasets/trained` and `datasets/metadata` are
historical. For their materialized feature archives and pre-migration code,
use Git revision `2f89f97`.
