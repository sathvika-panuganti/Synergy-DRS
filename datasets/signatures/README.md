# Drug feature maps

`DEGWithMASK.npy` stores conventional drug signatures (DS).
`DEGsenWithMASK.npy` stores drug resistance signatures (DRS).
`structure.npz` stores substructure tokens and masks. The trainer looks up
the pair's two drugs directly and creates temporary model matrices.
See [data provenance](../DATA_PROVENANCE.md) for upstream sources.
