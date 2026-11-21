# Synergy-DRS project guide

This guide explains the repository from startup through prediction, persistence,
research evaluation, and release creation. Start with the reading order and
execution flows, then use the file map when changing a specific subsystem.

## Recommended reading order

1. `README.md` for setup and the public commands.
2. `backend/app.py` for application construction, security policy, accounts,
   static-file routes, health checks, and top-level APIs.
3. `backend/api/prediction.py` for prediction and ranking request validation.
4. `backend/services/prediction_service.py` for model verification and inference.
5. `backend/services/research_features.py` and `signature_features.py` for the
   exact feature construction shared by training and serving.
6. `frontend/script.js` and `frontend/index.html` for browser behavior.
7. `backend/services/database.py` and `account_service.py` for persistence.
8. `train_research.py`, `research_metrics.py`, and `release_research.py` for the
   benchmark-to-release path.
9. `DEPLOYMENT.md` and `render.yaml` for production operation.

## Architecture

The project is a server-rendered static website plus a JSON API. Flask serves
the HTML, CSS, JavaScript, fonts, and API from one origin. There is no frontend
build step. The browser calls relative `/api` paths, so development and
production use the same request paths.

```text
frontend/index.html
  + frontend/style.css
  + frontend/script.js
          |
          | JSON over same-origin /api
          v
backend/app.py (Flask application factory)
  |-- account endpoints ------> account_service.py ----> database.py
  |-- prediction blueprint ---> api/prediction.py
  |                                  |-- prediction_service.py
  |                                  |-- combination_service.py
  |                                  `-- request_security.py
  |-- options/dashboard ------> data_service.py
  `-- health -----------------> model + data + report + database checks
                                      |
                                      v
            research_bundle.joblib + feature maps + model_report.json
```

Local account data uses SQLite. Production uses PostgreSQL when `DATABASE_URL`
is set; production SQLite is accepted only beneath a verified persistent mount.
Model inference is CPU-only even when a release was trained with CUDA.

## Startup flow

Development starts with `python -m backend.app`. Production Gunicorn imports
`backend.wsgi:app`, which calls `create_app(production=True)`.

1. `create_app` decides whether production rules apply and validates the secret
   and proxy configuration.
2. Flask is configured to serve `frontend/` at the same origin as the API.
3. `Database.from_env` selects PostgreSQL or SQLite and `initialize` performs
   additive schema creation/upgrades.
4. RDKit diagnostic logging is disabled so invalid user input is not echoed.
5. The prediction blueprint, account routes, error handlers, request guards,
   response security headers, static routes, dashboard, and health routes are
   registered.
6. The development server listens on `127.0.0.1:5000`; Gunicorn binds to the
   provider's `PORT` in production.

The release bundle is loaded lazily on the first route that needs it. Loading
checks the manifest checksum, bundle schema, release ID, model families, and
feature-file checksums. The result is cached once per worker.

## Prediction flow

```text
Prediction form
 -> POST /api/predict
 -> validate JSON, lengths, encoding, session, and idempotency key
 -> apply the IP rate limit
 -> resolve names through PubChem when input is not already valid SMILES
 -> canonicalize and order the drug pair
 -> construct Structure, DS, and DRS feature matrices
 -> run the three packaged XGBoost estimators
 -> select the release's final family (DRS)
 -> optionally save the exact response to signed-in history
 -> render the score, classification, family comparison, and warnings
```

The same unordered pair produces the same model input regardless of input
order. A signed-in client may send an `Idempotency-Key`; retrying the same key
and inputs replays the stored response, while reusing the key with different
inputs returns a conflict.

Ranking follows `POST /api/rank-combinations`. It builds all unordered pairs of
supported drugs, scores them in one matrix with the DRS model, marks exact
drug-pair/cell-line observations found in the local assay datasets, and returns
10, 20, or 25 results. Confidence is a relative training-support indicator,
not clinical confidence. A per-worker semaphore limits concurrent ranking work.

## Account and history flow

Passwords are hashed with scrypt; raw passwords are not stored. Successful
signup or login creates a random session token, stores only its SHA-256 hash,
and sends the token in an HTTP-only, same-site cookie. Production cookies are
secure and use the `__Host-` prefix. Sessions expire after seven days and can be
revoked by logout. Rate-limit counters are stored in the database so they work
across restarts and workers. History is account-scoped and returned newest-first
in pages of 50.

Database initialization manages `users`, `prediction_history`,
`comparison_history`, `account_sessions`, and `request_limits`. SQL placeholders
and identity details are adapted for SQLite and PostgreSQL while keeping the
same username rules.

Comparison cards call the prediction API with `save_history: false`. The
comparison blueprint verifies the account, expected release, and displayed
results when saving. It uses the same per-IP prediction budget, with one unit
per recomputed card. Each save stores the verified group as a single
`comparison_history` row, including original card order and the save retry key.
Completed saves can replay by key without inference. The list and detail APIs
scope every query to the session account, and detail reads the original snapshot.

## Browser flow

`frontend/index.html` supplies the semantic page and dialog structure.
`frontend/style.css` provides the responsive layout and local font styling.
`frontend/script.js` loads account state, supported inputs, recommendations, and
dashboard data; binds forms and dialogs; calls the API; escapes dynamic HTML;
and draws the evaluation charts as inline SVG. Preferences are stored locally
when browser storage is available. No Node.js runtime is required to serve the
website.

## Source-file map

### Application and API

| File | Responsibility |
| --- | --- |
| `backend/app.py` | Flask factory, accounts, security headers, static files, dashboard, and health. |
| `backend/wsgi.py` | Minimal production entry point used by Gunicorn. |
| `backend/api/prediction.py` | Prediction/ranking routes, validation, throttling, and retry semantics. |
| `backend/api/comparisons.py` | Account-scoped comparison save, list, and detail routes. |
| `backend/verify_release.py` | End-to-end Flask smoke test for the packaged release. |
| `backend/db_admin.py` | Verified SQLite backup and one-way migration into empty PostgreSQL. |
| `backend/api/__init__.py` | Marks the API directory as a Python package. |

### Runtime services

| File | Responsibility |
| --- | --- |
| `backend/services/prediction_service.py` | Checks and loads the bundle, resolves drug names, builds inputs, and predicts. |
| `backend/services/combination_service.py` | Batch-ranks supported pairs and reports relative data support. |
| `backend/services/comparison_history.py` | Verifies comparison results and stores versioned account snapshots. |
| `backend/services/data_service.py` | Supplies supported options, labels, recommendations, and dashboard report data. |
| `backend/services/account_service.py` | User validation, password hashing, sessions, rate limits, idempotency, and history. |
| `backend/services/database.py` | SQLite/PostgreSQL selection, connections, schema upgrades, and health ping. |
| `backend/services/request_security.py` | Flask request helpers for database access, identity, client IP, and throttling. |
| `backend/services/signature_features.py` | SMILES canonicalization, pair ordering, and cached DS/DRS feature-map loading. |
| `backend/services/research_features.py` | Dataset loading, cohort filtering, drug matrices, and cell encodings. |
| `backend/services/__init__.py` | Marks the service directory as a Python package. |

### Research and release

| File | Responsibility |
| --- | --- |
| `backend/services/train_research.py` | Grouped cross-validation CLI for XGBoost and classical comparisons. |
| `backend/services/research_metrics.py` | Regression/classification metrics and paired bootstrap RMSE intervals. |
| `backend/services/release_research.py` | Verifies completed benchmarks, refits CPU models, and exports the website release. |
| `backend/services/model_training.py` | Older standalone training workflow; not the current benchmark/release path. |
| `datasets/fetch_drug_names.py` | Builds human-readable PubChem drug-name metadata for known structures. |
| `datasets/requirements-training.txt` | Extra dependency list used only for research training. |

### Frontend, data, tests, and operations

| File | Responsibility |
| --- | --- |
| `frontend/index.html` | Accessible page structure, forms, account dialogs, dashboard, and result panels. |
| `frontend/style.css` | Responsive visual system and component states. |
| `frontend/script.js` | API client, account/history UI, prediction UI, ranking explorer, and SVG charts. |
| `frontend/comparison.js` | Comparison cards, predictions, chart, CSV export, and saved snapshots. |
| `frontend/data/model_report.json` | Versioned metrics and diagnostics displayed by the dashboard. |
| `frontend/fonts/` | Self-hosted Manrope and DM Sans files, CSS declarations, and licenses. |
| `backend/models/research_bundle.joblib` | Serialized serving estimators and their feature/cell encodings. |
| `backend/models/research_bundle.json` | Release ID, selected model metadata, and bundle checksum. |
| `datasets/raw/` | Five processed assay tables used by research and ranking audits. |
| `datasets/signatures/` | Structure, DS, and DRS drug feature maps. |
| `datasets/cell_lines/profiles.npz` | Biological cell-line profiles for optional PCA encoding. |
| `datasets/metadata/drug_names.json` | Display names keyed by canonical drug structure. |
| `tests/test_accounts.py` | Shared SQLite/PostgreSQL account, migration, security, and history tests. |
| `tests/browser_smoke.py` | Optional Playwright desktop/mobile and account-flow smoke test. |
| `render.yaml` | Render web service, PostgreSQL, build, start, health, and environment configuration. |
| `results/research/` | Reproducible run configurations, audits, folds, predictions, metrics, and logs. |
| `datasets/trained/`, `datasets/metadata/*.ipynb` | Historical notebooks retained for provenance, not the serving path. |
| `backend/utils/` | Reserved package; currently contains no runtime implementation. |

## Configuration

| Variable | Meaning |
| --- | --- |
| `PORT` | Development port or provider-supplied Gunicorn port. |
| `SYNERGY_ENV=production` | Enables production validation and secure cookies. |
| `SYNERGY_SECRET_KEY` | Session/rate-limit secret; at least 32 characters in production. |
| `SYNERGY_PROXY_HOPS` | Number of trusted HTTPS proxy hops. |
| `DATABASE_URL` | PostgreSQL connection URL; takes precedence over SQLite. |
| `SYNERGY_PG_PRIVATE_NETWORK=1` | Allows provider-private PostgreSQL connection defaults. |
| `SYNERGY_DATABASE_PATH` | Explicit SQLite file path. |
| `SYNERGY_PERSISTENT_DIR` | Verified production persistent-mount root for SQLite. |
| `SYNERGY_TEST_POSTGRES_URL` | Disposable PostgreSQL server used only by tests. |

Never commit the values of secrets or database URLs. See `DEPLOYMENT.md` for
the production-specific values and migration procedure.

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

## Verification checklist

After documentation-only edits, verify links and commands manually. After
runtime changes, run:

```powershell
.venv\Scripts\python.exe -m backend.verify_release
.venv\Scripts\python.exe -m unittest discover -s tests -v
```

For a production candidate, also run the optional Playwright smoke test from
`DEPLOYMENT.md`, inspect `/health`, test both prediction classes, confirm a
ranking response, and verify that history survives a redeploy.
