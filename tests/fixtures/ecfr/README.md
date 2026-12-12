# eCFR fixtures (Title 34)

Fetched from the eCFR versioner API on 2026-12-11 (Title 34 latest issue date 2026-12-08):

- `titles.json`: `/api/versioner/v1/titles.json`, Title 34 entry only
- `structure.json`: `/api/versioner/v1/structure/2026-12-08/title-34.json`, pruned to Parts 100, 106, 600, 602, 668
- `part-N.xml`: `/api/versioner/v1/full/2026-12-08/title-34.xml?part=N`, unmodified for 100, 106, 600, 602;
  Part 668 trimmed to 668.14 (Subpart B) and 668.41-668.43 (Subpart D); the full part is 235 KB
- `versions-N.json`: for Part 668 only the entries of 668.14 and 668.41-668.43 are kept
- `versions-N.json`: `/api/versioner/v1/versions/title-34.json?part=N`, unmodified

The CFR is a U.S. Government work (public domain). Tests read these files through `EcfrClient(fixtures_dir=...)`
and never call the network.
