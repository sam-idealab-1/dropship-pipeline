"""SQLite storage shared by every pipeline step, plus CSV/JSON export helpers.

Tables:
  runs                one row per step run (when, with what settings, how many items, ok/failed)
  alibaba_products    latest known data for every Alibaba product ever seen (one row per product)
  alibaba_snapshots   price/margin of each product in each run, for price history
  selections          the shortlist each select_products run picked, in rank order
"""
from __future__ import annotations

import csv
import json
import sqlite3
from datetime import datetime, timedelta, timezone
from pathlib import Path

from .sources.alibaba import PRODUCT_FIELDS

_NUMERIC = {"cost_from", "suggested_retail", "profit_margin_pct", "rating"}
_INTEGER = {"supplier_years"}
_BOOL = {"free_shipping", "ships_in_48h", "is_trending", "tiktok_us_ready", "local_warehouse"}


def _col_type(name: str) -> str:
    if name in _NUMERIC:
        return "REAL"
    if name in _INTEGER or name in _BOOL:
        return "INTEGER"
    return "TEXT"


_PRODUCT_COLUMNS = ",\n    ".join(
    f"{f} {_col_type(f)}" + (" PRIMARY KEY" if f == "product_id" else "") for f in PRODUCT_FIELDS
)

SCHEMA = f"""
CREATE TABLE IF NOT EXISTS runs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    step TEXT NOT NULL,
    started_at TEXT NOT NULL,
    finished_at TEXT,
    status TEXT NOT NULL DEFAULT 'running',
    item_count INTEGER,
    params TEXT,
    error TEXT
);
CREATE TABLE IF NOT EXISTS alibaba_products (
    {_PRODUCT_COLUMNS},
    first_seen_at TEXT NOT NULL,
    last_seen_at TEXT NOT NULL,
    last_run_id INTEGER REFERENCES runs(id)
);
CREATE TABLE IF NOT EXISTS alibaba_snapshots (
    run_id INTEGER NOT NULL REFERENCES runs(id),
    product_id TEXT NOT NULL,
    position INTEGER,
    price TEXT,
    original_price TEXT,
    cost_from REAL,
    suggested_retail REAL,
    profit_margin_pct REAL,
    seen_at TEXT NOT NULL,
    PRIMARY KEY (run_id, product_id)
);
CREATE INDEX IF NOT EXISTS idx_snapshots_product ON alibaba_snapshots(product_id);
CREATE TABLE IF NOT EXISTS selections (
    run_id INTEGER NOT NULL REFERENCES runs(id),
    source_run_id INTEGER REFERENCES runs(id),
    rank INTEGER NOT NULL,
    product_id TEXT NOT NULL,
    profit_margin_pct REAL,
    profit_per_unit REAL,
    score REAL,
    why TEXT,
    PRIMARY KEY (run_id, product_id)
);
"""


def utcnow() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


class Storage:
    def __init__(self, path: str | Path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.conn = sqlite3.connect(self.path)
        self.conn.row_factory = sqlite3.Row
        self.conn.executescript(SCHEMA)

    def close(self):
        self.conn.close()

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()

    # --- runs -------------------------------------------------------------
    def start_run(self, step: str, params: dict | None = None) -> int:
        cur = self.conn.execute(
            "INSERT INTO runs (step, started_at, params) VALUES (?, ?, ?)",
            (step, utcnow(), json.dumps(params or {}, sort_keys=True)),
        )
        self.conn.commit()
        return cur.lastrowid

    def finish_run(self, run_id: int, status: str, item_count: int, error: str | None = None):
        self.conn.execute(
            "UPDATE runs SET finished_at = ?, status = ?, item_count = ?, error = ? WHERE id = ?",
            (utcnow(), status, item_count, error, run_id),
        )
        self.conn.commit()

    def latest_run_id(self, step: str, status: str = "ok") -> int | None:
        row = self.conn.execute(
            "SELECT id FROM runs WHERE step = ? AND status = ? ORDER BY id DESC LIMIT 1", (step, status)
        ).fetchone()
        return row["id"] if row else None

    # --- selections -------------------------------------------------------
    def save_selection(self, run_id: int, source_run_id: int | None, picks: list[dict]):
        with self.conn:
            self.conn.executemany(
                "INSERT OR REPLACE INTO selections (run_id, source_run_id, rank, product_id, profit_margin_pct, "
                "profit_per_unit, score, why) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                [(run_id, source_run_id, p["rank"], p["product_id"], p.get("profit_margin_pct"),
                  p.get("profit_per_unit"), p.get("score"), p.get("why")) for p in picks],
            )

    def recently_selected_ids(self, step: str, days: int) -> set[str]:
        """Product ids picked by successful runs of `step` in the last `days` days."""
        cutoff = (datetime.now(timezone.utc) - timedelta(days=days)).strftime("%Y-%m-%dT%H:%M:%SZ")
        rows = self.conn.execute(
            "SELECT DISTINCT s.product_id FROM selections s JOIN runs r ON r.id = s.run_id "
            "WHERE r.step = ? AND r.status = 'ok' AND r.started_at >= ?",
            (step, cutoff),
        ).fetchall()
        return {r["product_id"] for r in rows}

    def selection_for_run(self, run_id: int) -> list[dict]:
        """A shortlist with full product data, best first."""
        rows = self.conn.execute(
            "SELECT p.*, s.rank, s.profit_per_unit, s.score, s.why FROM selections s "
            "JOIN alibaba_products p USING (product_id) WHERE s.run_id = ? ORDER BY s.rank",
            (run_id,),
        ).fetchall()
        return [_from_db(dict(r)) for r in rows]

    # --- alibaba products -------------------------------------------------
    def save_alibaba_products(self, run_id: int, products: list[dict], seen_at: str | None = None):
        """Upsert products and record a price snapshot for this run.

        first_seen_at is kept from the first time a product appeared; everything
        else is overwritten with the latest values.
        """
        seen_at = seen_at or utcnow()
        cols = PRODUCT_FIELDS + ["first_seen_at", "last_seen_at", "last_run_id"]
        updates = ", ".join(f"{c} = excluded.{c}" for c in cols if c not in ("product_id", "first_seen_at"))
        sql = (
            f"INSERT INTO alibaba_products ({', '.join(cols)}) VALUES ({', '.join('?' for _ in cols)}) "
            f"ON CONFLICT(product_id) DO UPDATE SET {updates}"
        )
        rows = [[_to_db(p.get(f), f) for f in PRODUCT_FIELDS] + [seen_at, seen_at, run_id] for p in products]
        snaps = [
            (run_id, p["product_id"], p.get("position"), p.get("price"), p.get("original_price"),
             p.get("cost_from"), p.get("suggested_retail"), p.get("profit_margin_pct"), seen_at)
            for p in products
        ]
        with self.conn:
            self.conn.executemany(sql, rows)
            self.conn.executemany(
                "INSERT OR REPLACE INTO alibaba_snapshots (run_id, product_id, position, price, original_price, "
                "cost_from, suggested_retail, profit_margin_pct, seen_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                snaps,
            )

    def alibaba_products_for_run(self, run_id: int) -> list[dict]:
        """Products as they were seen in one run, in the order they were scraped."""
        rows = self.conn.execute(
            "SELECT p.*, s.position FROM alibaba_snapshots s JOIN alibaba_products p USING (product_id) "
            "WHERE s.run_id = ? ORDER BY s.position",
            (run_id,),
        ).fetchall()
        return [_from_db(dict(r)) for r in rows]

    def get_product(self, product_id: str) -> dict | None:
        row = self.conn.execute("SELECT * FROM alibaba_products WHERE product_id = ?", (str(product_id),)).fetchone()
        return _from_db(dict(row)) if row else None

    def alibaba_price_history(self, product_id: str) -> list[dict]:
        rows = self.conn.execute(
            "SELECT run_id, seen_at, price, cost_from, suggested_retail, profit_margin_pct "
            "FROM alibaba_snapshots WHERE product_id = ? ORDER BY seen_at",
            (str(product_id),),
        ).fetchall()
        return [dict(r) for r in rows]


def _to_db(value, field):
    if field in _BOOL:
        return None if value is None else int(bool(value))
    return value


def _from_db(row: dict) -> dict:
    for f in _BOOL:
        if row.get(f) is not None:
            row[f] = bool(row[f])
    return row


# --- exports --------------------------------------------------------------
def write_csv(path: str | Path, rows: list[dict], fields: list[str]):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=fields, extrasaction="ignore")
        w.writeheader()
        w.writerows(rows)


def write_json(path: str | Path, rows: list[dict]):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        json.dump(rows, f, indent=2, ensure_ascii=False)
