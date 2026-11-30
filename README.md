# hkjc-capture

Capture-only reader for public HKJC betting pages (WIN, DBL, QIN) and the public 66888 page.
It stores **nothing** in this repository and prints **no prices or indices** in its logs: each snapshot is pushed straight to a private repository, which does all analysis.

- `capture.py` — gate → fetch → raw snapshot → push → (analysis slots only) notify the private repo
- `fetch_odds.py`, `indices_66888.py` — page readers
- `schedule_window.py` — pre-race window and analysis slots (hourly 13:00–23:59 the day before, then every 3rd hour)
- `snapshot_store.py` — snapshot file + push using the `ODDS_DATA_TOKEN` secret (fine-grained, one private repo, Contents: read/write)

Not investment advice. Availability of a public page is not a redistribution licence; data is not republished.

Maintenance: GitHub disables scheduled workflows after 60 days without repository activity; re-enable under Actions if that happens. The token expires: renew it before then.
