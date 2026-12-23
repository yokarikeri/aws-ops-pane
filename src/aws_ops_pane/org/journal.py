"""Record of one ``org apply`` run (ORG-10)."""

import json
import secrets
from collections.abc import Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from aws_ops_pane.core.errors import AppError
from aws_ops_pane.org.plan import Step


def _now() -> str:
    return datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


class Journal:
    """Files under ``<audit dir>/org/<run id>/``. Creation fails if they cannot be written."""

    def __init__(
        self, audit_dir: Path, context: dict[str, str], definition: str, steps: Sequence[Step]
    ) -> None:
        run_id = f"{datetime.now(UTC):%Y%m%dT%H%M%SZ}-{secrets.token_hex(2)}"
        self.directory = audit_dir / "org" / run_id
        self._result: dict[str, Any] = {
            "schema": "aws-ops-pane.org-run/v1",
            "run_id": run_id,
            "status": "pending",
            "started_at": _now(),
            "finished_at": None,
            "context": context,
            "steps": [
                {"index": index, "action": step.action.value, "target": step.target}
                | {"detail": step.detail, "result": "not-run", "error": None, "finished_at": None}
                for index, step in enumerate(steps, start=1)
            ],
        }
        plan = [
            {"stage": s.stage.value, "action": s.action.value, "target": s.target}
            | {"detail": s.detail, "marks": [mark.value for mark in s.marks]}
            for s in steps
        ]
        try:
            self.directory.mkdir(parents=True, mode=0o700)
            (self.directory / "definition.yaml").write_text(definition, encoding="utf-8")
            self._write("plan.json", plan)
            self._write("result.json", self._result)
        except OSError as exc:
            raise AppError(f"cannot write the run record: {exc}") from exc

    def _write(self, name: str, data: Any) -> None:
        path = self.directory / name
        temporary = path.with_suffix(".tmp")
        temporary.write_text(
            json.dumps(data, indent=2, ensure_ascii=False) + "\n", encoding="utf-8"
        )
        temporary.replace(path)

    def step_finished(self, index: int, result: str, error: str | None = None) -> None:
        """``index`` counts from 1, as in the printed plan."""
        self._result["steps"][index - 1] |= {
            "result": result,
            "error": error,
            "finished_at": _now(),
        }
        self._write("result.json", self._result)

    def finish(self, status: str) -> None:
        self._result |= {"status": status, "finished_at": _now()}
        self._write("result.json", self._result)
