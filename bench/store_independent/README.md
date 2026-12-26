# An independent calculation of the store spec in Polars

The 36 requests of the store spec (the questions of a store's analytics team on the REES46 events), computed straight
from the seven raw monthly files in Polars, without the library: the independent side of a comparison with the
library's answers. Written from the spec alone, without reading the library, its tests or its model.

- `data.py`: spec sections 1-2. A compact copy of the events (same rows; the session UUID as a 128-bit number, prices in
  whole cents so that sums are exact), the products' attributes, the users' first days, the purchase events.
- `rules.py`: spec section 3, one helper per rule (filling, empty and 0, life windows, steps of life, windows, previous
  periods, whales, shares, a session's own totals, the funnel).
- `prices.py`: a product's price over time (section 2) and q34.
- `calc.py`: one function per request, named by its id, and the command line.

Readings of the spec that were not obvious are marked `SPEC-AMBIGUITY` in the code.

```bash
PY=.venv/Scripts/python.exe
$PY bench/store_independent/calc.py DATA_DIR prepare          # once: DATA_DIR/store/polars_work (~ a few GB)
$PY bench/store_independent/calc.py DATA_DIR run              # DATA_DIR/store/polars/<id>.csv
$PY bench/store_independent/calc.py DATA_DIR run --only q09_user_funnel
```

`DATA_DIR` holds `parquet/events/2019-10.parquet` ... `2020-04.parquet` (from `bench/rees46/prepare.py`). With
`--sample K` both steps keep only the users with `user_id % K == 0` and write to `polars_dev_work` / `polars_dev`:
a quick development run on whole users.

Answers follow spec section 4: one CSV per request, dates as `YYYY-MM-DD`, an empty value as an empty field, numbers
unrounded (the shortest text that reads back as the same double).
