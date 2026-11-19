# Reference image assets

These image regions are cropped directly from the two screenshots supplied by the user. No generated replacement artwork is used by the application.

- `reference-lab.jpg`: laboratory photo from the dark screenshot, bounds (784, 95, 1104, 172).
- `reference-dna-dark.jpg`: unobstructed DNA region from the dark screenshot, bounds (311, 277, 758, 399).
- `reference-dna-light.jpg`: unobstructed DNA region from the light screenshot, bounds (335, 276, 787, 403).
- `reference-dna-full-dark.png` and `reference-dna-full-light.png`: the complete visible diagonal helix from the supplied screenshots. A transparent contour excludes webpage text and the original background; image pixels come from the references.
- `reference-logo-dark.png` and `reference-logo-light.png`: the original cell logo extracted from the supplied screenshots, with transparent backgrounds.

The original page fonts, colors, spacing, header, and controls are preserved. Relative asset URLs work with Flask and static preview servers.
