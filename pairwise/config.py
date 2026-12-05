from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

DEFAULT_SIM_URL = "http://localhost:8000"


@dataclass(frozen=True)
class Paths:
    root: Path

    @property
    def tasks_dir(self) -> Path:
        return self.root / "tasks"

    @property
    def runs_dir(self) -> Path:
        return self.root / "runs"

    @property
    def charts_dir(self) -> Path:
        return self.runs_dir / "_charts"

    @property
    def site_dir(self) -> Path:
        return self.root / "site"

    @property
    def page_path(self) -> Path:
        return self.site_dir / "index.html"

    @property
    def key_path(self) -> Path:
        return self.root / "key.json"

    @property
    def sim_db(self) -> Path:
        return self.root / "synthetic_hospital" / "benchmark_v1.3.db"

    @property
    def ratings_path(self) -> Path:
        return self.runs_dir / "_ratings.json"

    @property
    def names_path(self) -> Path:
        return self.runs_dir / "_raters.json"


def default_paths() -> Paths:
    root = os.environ.get("PAIRWISE_ROOT")
    return Paths(Path(root) if root else Path(__file__).resolve().parent.parent)


def sim_url() -> str:
    return os.environ.get("PAIRWISE_SIM_URL", DEFAULT_SIM_URL)
