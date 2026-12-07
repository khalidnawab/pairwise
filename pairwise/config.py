from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

DEFAULT_SIM_URL = "http://localhost:8000"
REPO_ROOT = Path(__file__).resolve().parent.parent
SIM_DB_REL = Path("synthetic_hospital") / "benchmark_v1.3.db"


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

    # Set only by default_paths(); a Paths built directly always uses its own root's dataset.
    sim_db_override: Path | None = None

    @property
    def sim_db(self) -> Path:
        return self.sim_db_override or self.root / SIM_DB_REL

    @property
    def ratings_path(self) -> Path:
        return self.runs_dir / "_ratings.json"

    @property
    def names_path(self) -> Path:
        return self.runs_dir / "_raters.json"


def default_paths() -> Paths:
    root = os.environ.get("PAIRWISE_ROOT")
    base = Path(root) if root else REPO_ROOT
    env_db = os.environ.get("PAIRWISE_SIM_DB")
    if env_db:
        return Paths(base, Path(env_db))
    if is_repo_workspace(base) and not (base / SIM_DB_REL).exists():
        return Paths(base, REPO_ROOT / SIM_DB_REL)  # a workspace reads the repo's dataset
    return Paths(base)


def is_repo_workspace(root: Path) -> bool:
    """A root inside the repo (e.g. workspaces/<name>) that shares the repo's dataset and .env."""
    r = Path(root).resolve()
    return r != REPO_ROOT and REPO_ROOT in r.parents


def sim_url() -> str:
    return os.environ.get("PAIRWISE_SIM_URL", DEFAULT_SIM_URL)


def load_dotenv(path: Path) -> list[str]:
    """Load KEY=VALUE lines from `path` into os.environ without overriding variables already set.

    Blank lines and lines starting with # are skipped; an optional `export ` prefix and matching
    surrounding quotes are removed. Returns the names that were set. A missing file is ignored.
    """
    try:
        text = path.read_text(encoding="utf-8-sig")
    except FileNotFoundError:
        return []
    loaded = []
    for raw in text.splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        name, value = line.split("=", 1)
        name = name.strip().removeprefix("export ").strip()
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
            value = value[1:-1]
        if name and name not in os.environ:
            os.environ[name] = value
            loaded.append(name)
    return loaded
