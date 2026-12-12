"""A complete, isolated set of inputs for testing the research intake rules."""

import shutil
from pathlib import Path


def prepare_intake_sandbox(repo: Path, target: Path, *, pending: bool = True) -> Path:
    # These examples test the wording of synthetic candidates, not the user's
    # changing research history. Missing histories are tested independently.
    files = {
        "docs/experiments/registry.json": '{"entries": {}}',
        "docs/experiments/experience.json": '{"entries": []}',
        "docs/research/strategy-lab-knowledge.v1.json": '{"verified_edges":[],"anti_patterns":[]}',
        "docs/ops/work-progress/active-board.md": "## 正在做的任务\n\n（当前无占用）\n",
    }
    for rel, contents in files.items():
        path = target / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("x", encoding="utf-8") as file:
            file.write(contents)
    rel = Path("docs/literature-learning")
    dest = target / rel
    dest.mkdir(parents=True)
    names = ["trusted-sources", "research-candidates"]
    if pending:
        names.append("intake-pending-review")
    for name in names:
        shutil.copy2(repo / rel / f"{name}.v1.json", dest / f"{name}.v1.json")
    return dest
