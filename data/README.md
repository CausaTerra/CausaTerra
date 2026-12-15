# CausaTerra data home

CausaTerra's own store of fetched free and open data. Everything in this folder except this
README is ignored by git: downloads are large, change over time, and carry their providers'
terms, so they are fetched, never committed.

| Path | Contents |
|---|---|
| `.env` | API keys and account tokens for free-access sources (`NAME=value` lines) |
| `universe.csv` | Master firm list sources map onto: `ticker`, `company_hint`, `jurisdiction`, `sector`, ... |
| `catalog.json` | Per source: when it was fetched and built, each file's SHA-256 and size |
| `reference/` | Hand-staged downloads (emission-factor workbooks, input-output tables) |
| `raw/<source>/` | Downloads as received |
| `processed/` | Normalized tables built from `raw/`, the inputs to panel assembly |
| `panels/` | Assembled panels |

Fill or refresh it with `causaterra-ingest`. Studies never write here: `causaterra-extract`
builds a study's panel from it into the study's own folder.

To keep the data elsewhere, set `CAUSATERRA_HOME` to that folder.
