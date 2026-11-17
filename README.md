# Synergy-DRS

Synergy-DRS estimates drug-combination synergy for supported compounds and cell
lines. The website returns predictions from three XGBoost models trained on the
same DrugComb observations with Structure, DS, or DRS drug features.

## Run the website

Use Python 3.11 from the repository root. The checked-in CPU model bundle,
release manifest, and evaluation report are required.

```powershell
python -m pip install -r backend/requirements.txt
python -m backend.verify_release
python -m backend.app
```

Open http://127.0.0.1:5000. The API serves options at `GET /api/options`,
evaluation at `GET /api/dashboard`, and predictions at `POST /api/predict`.
A prediction requires string fields `drug1`, `drug2`, and `cell_line`.
The API accepts SMILES or drug names. Names require PubChem access.
The interface is for research predictions.

Open the Flask URL above for predictions and accounts. If Flask was already
running when you updated the code, restart it so the new API routes load.
Accounts are optional. The local SQLite database stores password hashes and
signed-in prediction history in `backend/instance/accounts.sqlite3`.

## Deployment

Use the repository's Render Blueprint. The build installs dependencies and
runs the production Flask release smoke test. Gunicorn loads the verified
bundle and Render checks `/healthz`. Include the model bundle, its manifest,
the report, and the feature maps when publishing a release.
The Blueprint stores accounts and history on a persistent disk and configures
a generated session secret and HTTPS-only session cookies.

## Reproduce the benchmark and release

```powershell
python -m backend.services.train_research --folds 1 --output results/research/quick-check
python -m backend.services.train_research --repeats 10 --output results/research/drugcomb-xgb
python -m backend.services.train_research --models LASSO "Random Forest" AdaBoost --jobs 5 --output results/research/classical
python -m backend.services.train_research --datasets Almanac DrugCombDB OncologyScreen Oneil --jobs 4 --output results/research/supplementary
python -m backend.services.train_research --tune --alternative conservative --jobs 4 --output results/research/tuning-conservative
python -m backend.services.train_research --xgb-variant conservative --device cuda --jobs 3 --repeats 10 --output results/research/drugcomb-confirmation
python -m backend.services.train_research --xgb-variant conservative --device cuda --jobs 3 --datasets Almanac DrugCombDB OncologyScreen Oneil --output results/research/supplementary-confirmation
python -m backend.services.release_research results/research/drugcomb-confirmation --supplements results/research/classical results/research/supplementary-confirmation --jobs 3
python -m backend.verify_release
```

Use `--encoding pca` to test fold-fitted compact biological cell-line
profiles. Use `--tune` for the optional, equal-budget XGBoost configuration
search inside each outer training fold. Choose a new output directory when
changing settings. Re-running a matching command reuses completed fold
predictions. The exporter refits each website model to the full eligible
DrugComb cohort. DRS is the headline model. The website publishes all three
scores and their measured evaluation metrics.
Serving uses CPU inference. On a CPU-only training machine, use
`--device cpu` and separate output directories for the confirmation runs.

See [Project Guide](PROJECT_GUIDE.md) for evaluation details and
[data provenance](datasets/DATA_PROVENANCE.md) for source lineage.
