# Synergy-DRS

Synergy-DRS estimates drug-combination synergy for supported compounds and cell
lines. The website returns predictions from three XGBoost models trained on the
same DrugComb observations with Structure, DS, or DRS drug features.

> Research software only. Predictions are experimental results, not medical
> advice or a substitute for laboratory or clinical validation.

## Documentation

- [Project guide](PROJECT_GUIDE.md): architecture, execution flows, source-file
  map, model evaluation, and a recommended reading order.
- [Deployment guide](DEPLOYMENT.md): local verification, Render deployment,
  database migration, backups, and production checks.
- [Data provenance](datasets/DATA_PROVENANCE.md): upstream datasets, checksums,
  local formats, and reproducibility boundaries.
- [Drug feature maps](datasets/signatures/README.md): DS, DRS, and Structure
  feature artifacts used during training and inference.

## How the application fits together

```text
Browser (frontend/index.html + script.js)
    -> Flask routes (backend/app.py and backend/api/prediction.py)
    -> validation, sessions, and rate limits
    -> prediction/ranking services
    -> verified XGBoost bundle + feature maps
    -> JSON response and browser rendering

Accounts and history -> SQLite locally or PostgreSQL in production
Research training    -> benchmark artifacts -> release exporter -> website bundle/report
```

## Run the website

Use Python 3.11 from the repository root. The checked-in CPU model bundle,
release manifest, and evaluation report are required. On Windows:

```powershell
python -m venv .venv
.venv\Scripts\python.exe -m pip install -r backend/requirements.txt
.venv\Scripts\python.exe -m backend.verify_release
.venv\Scripts\python.exe -m backend.app
```

Open http://127.0.0.1:5000. The API serves options at `GET /api/options`,
evaluation at `GET /api/dashboard`, and predictions at `POST /api/predict`.
A prediction requires string fields `drug1`, `drug2`, and `cell_line`.
API clients can send an `Idempotency-Key` header (16–80 ASCII letters, digits,
underscores, or hyphens) and reuse it for retries of the same signed-in
submission. Logout uses `POST /api/logout` with a JSON body of `{}`.
The API accepts SMILES or drug names. Names require PubChem access.
The interface is for research predictions.

**Compare Combinations** runs two or three predictions with the same model and
shared prediction limit. Guests can compare and export CSV. Comparisons send
`save_history: false` so the predictions stay out of ordinary history. A signed-in
user can explicitly save at least two successful results from the current model
release. Saving verifies the displayed results by running those inputs again.
Opening a saved comparison reads its stored snapshot without running inference.

Open the Flask URL above for predictions and accounts. If Flask was already
running when you updated the code, restart it so the new API routes load.
Accounts are optional. The local SQLite database stores password hashes and
signed-in prediction history in `backend/instance/accounts.sqlite3`.

Run the release smoke test and account tests before changing application code:

```powershell
.venv\Scripts\python.exe -m backend.verify_release
.venv\Scripts\python.exe -m unittest discover -s tests -v
```

The first command verifies static files, health, options, dashboard data,
supported predictions, drug-order invariance, invalid-input handling, and
combination rankings. The second checks account, session, history, rate-limit,
and database behavior. PostgreSQL cases run only when
`SYNERGY_TEST_POSTGRES_URL` points to a disposable test database.

## Main API endpoints

| Method | Path | Purpose |
| --- | --- | --- |
| `GET` | `/health` | Check the model, data, report, and database. |
| `GET` | `/api/options` | Return supported drugs, cell lines, and examples. |
| `GET` | `/api/dashboard` | Return the versioned evaluation report. |
| `POST` | `/api/predict` | Score a drug pair for one supported cell line. |
| `POST`, `GET` | `/api/comparisons` | Save or list the signed-in account's comparisons. |
| `GET` | `/api/comparisons/<id>` | Open a saved comparison snapshot for the signed-in account. |
| `POST` | `/api/rank-combinations` | Rank supported drug pairs for a cell line. |
| `POST` | `/api/signup`, `/api/login`, `/api/logout` | Manage an optional account session. |
| `GET` | `/api/account`, `/api/history` | Return session identity and saved predictions. |

## Deployment

Follow the [deployment and data migration guide](DEPLOYMENT.md).
The Render Free Blueprint serves the frontend and API together with Gunicorn,
checks `/health`, and uses Neon Free PostgreSQL over TLS for durable data.
If you already have accounts, back them up and migrate them before switching
databases. Render Free has no persistent disk; never use its local SQLite for accounts.

Run the account suite with `python -m unittest discover -s tests -v`.
Set `SYNERGY_TEST_POSTGRES_URL` to a **disposable** PostgreSQL database to
exercise PostgreSQL and SQLite together. The test creates and deletes isolated
schemas. The optional mobile browser smoke test is documented in the guide.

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
