"""Runs the configured steps in order, sharing one database and a results dict between them.

Each step is a function `run(ctx) -> dict`. Whatever it returns is stored in
`ctx.results[step_name]`, so a later step can pick up where an earlier one
left off (for example, the run_id of the products the scrape just saved).
"""
from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path

from .steps import STEPS
from .storage import Storage


@dataclass
class Context:
    config: dict
    data_dir: Path
    db: Storage
    results: dict = field(default_factory=dict)


def run_pipeline(config: dict, steps: list[str] | None = None) -> dict:
    names = steps or config["pipeline"]["steps"]
    unknown = [n for n in names if n not in STEPS]
    if unknown:
        raise SystemExit(f"Unknown step(s): {', '.join(unknown)}. Available: {', '.join(STEPS)}")
    data_dir = Path(config["pipeline"]["data_dir"])
    data_dir.mkdir(parents=True, exist_ok=True)
    with Storage(data_dir / "pipeline.db") as db:
        ctx = Context(config=config, data_dir=data_dir, db=db)
        for i, name in enumerate(names, 1):
            print(f"\n== Step {i}/{len(names)}: {name}")
            ctx.results[name] = STEPS[name](ctx)
        return ctx.results
