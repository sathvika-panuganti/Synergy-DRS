# Drug feature maps

`DEGWithMASK.npy` stores conventional drug signatures (DS).
`DEGsenWithMASK.npy` stores drug resistance signatures (DRS).
`structure.npz` stores substructure tokens and masks. The trainer looks up
the pair's two drugs directly and creates temporary model matrices.
See [data provenance](../DATA_PROVENANCE.md) for upstream sources.

## Runtime contract

- DS and DRS records provide 165 floating-point feature values per drug after
  the source mask is excluded.
- Structure records provide 100 token values plus their masks per drug.
- Drug identifiers are canonical SMILES. Pair order is normalized before
  feature construction, so swapping the two input drugs does not change the
  prediction.
- `backend/services/signature_features.py` loads and validates signature maps;
  `backend/services/research_features.py` builds pair matrices; and
  `backend/services/prediction_service.py` checks each file against the hashes
  embedded in the release configuration.

These files are model inputs, not general-purpose editable configuration.
Replacing one requires a new benchmark and release export. Do not deserialize
untrusted NumPy or joblib files: these formats can contain object data and must
be treated as executable/trusted project artifacts.

For integrity hashes and upstream filenames, use
[DATA_PROVENANCE.md](../DATA_PROVENANCE.md). For the benchmark and release
commands, use the repository [README](../../README.md).
