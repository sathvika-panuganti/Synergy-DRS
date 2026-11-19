# Assay and feature provenance

This file records where model inputs came from and how the local artifacts
relate to upstream research data. It is not a grant of redistribution rights.
Before publishing a repository or derived bundle, review the upstream licenses
and terms for every included dataset.

The five source tables are the study's processed assay observations under
`dbs/` in the [author repository](https://github.com/mozaffarilegha/DrugCombinationPrediction_DRS/tree/e59502c184fabbcbfd5cc0a0036208877459c5e9).
The raw DrugComb and DrugCombDB tables are distinct. Earlier repository
versions accidentally used a copy of DrugCombDB for DrugComb. That
historical evaluation is superseded by the regenerated DrugComb runs.

| Local artifact | Upstream name | Upstream SHA-256 |
|---|---|---|
| `signatures/DEGWithMASK.npy` | `data/DEGWithMASK.npy` | `ebad74e9425363b07ca95376bcbfc4142a88d0eaedb81083c5f3ddda44813507` |
| `signatures/DEGsenWithMASK.npy` | `data/DEGsenWithMASK.npy` | `bc6d3f95d3db0d14d7307d03188e38f0771cf0fcf55efc2aa4dc480847ece2ff` |
| `signatures/structure.npz` | `data/drugSmile_drugSubEmbed_2644.npy` | `2fcb0acca7be71be2436abe3890aa98e8099f6c7a13cf8dd13f8e441fab898e6` |
| `cell_lines/profiles.npz` | `data/985_cellGraphs_exp_mut_cn_eff_dep_met_4079_genes_norm.npy` | `662ef634165e60c6fad262b926a980e0fff8b16d4c62d28f828252bb38bf1deb` |

The NPZ files store parallel identifier and float32 value arrays. The
Structure file has 2,643 string identifiers and 100 values per compound
after discarding one non-string key. The cell-line file has 168 identifiers
with 24,474 values per identifier. Training reads the 165-value signature
array from each DS or DRS record. The author-provided signature mask remains
in the source and is excluded from the classical input.

The DRS lookup reproduced every vector in the four removed legacy processed
tables. See the legacy feature parity and benchmark overlap audits in
`results/research/`.

## How the application uses these files

- `backend/services/research_features.py` loads assay rows and optional
  cell-line profiles, filters a common eligible cohort, and constructs model
  matrices.
- `backend/services/signature_features.py` canonicalizes SMILES and loads the DS
  and DRS maps.
- `backend/services/prediction_service.py` verifies feature-file hashes against
  the release bundle before serving predictions.
- `backend/services/combination_service.py` rechecks source hashes before using
  assay rows to compute support and exclude already-observed combinations.
- `backend/services/train_research.py` records input hashes in each run config;
  `release_research.py` refuses to export if those inputs have changed.

Do not edit binary arrays or raw CSVs in place. Put changed inputs under new
versioned paths, rerun the complete evaluation, export a new release, and run
`python -m backend.verify_release`. A checksum mismatch is a release-integrity
failure, not a signal to update the manifest by hand.

## Audit artifacts

`results/research/*/config.json` records run settings and input hashes;
`cohorts.json` records exclusions and eligible row counts; compressed split and
prediction files allow fold-level reconstruction; `metrics.csv` and
`paired_rmse.json` contain the published summaries. The top-level
`results/research/benchmark_overlap.json` and `legacy_feature_parity.json`
document cross-dataset overlap and migration parity.
