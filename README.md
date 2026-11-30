# hkjc-capture

Capture-only reader for public HKJC betting pages (WIN, DBL, QIN) and the public 66888 page.
It stores **nothing** in this repository and prints **no prices or indices** in its logs: each snapshot is pushed straight to a private repository, which does all analysis.

- `capture.py` — gate → fetch → raw snapshot → push → (analysis slots only) notify the private repo
- `fetch_odds.py`, `indices_66888.py` — page readers
- `schedule_window.py` — pre-race window and analysis slots (hourly 13:00–23:59 the day before, then every 3rd hour)
- `post_race_archive.py` — once the pre-race window is over, freezes each settled race's final prices from HKJC's public GraphQL (no browser) into the private repo's `post-race/`
- `snapshot_store.py` — snapshot file + push using the `ODDS_DATA_TOKEN` secret (fine-grained, one private repo, Contents: read/write)

The private repository is given by the `PRIVATE_DATA_REPO` secret (`owner/name`), never written in code.

Not investment advice. Availability of a public page is not a redistribution licence; data is not republished.

Maintenance: GitHub disables scheduled workflows after 60 days without repository activity; re-enable under Actions if that happens. The token expires: renew it before then.
