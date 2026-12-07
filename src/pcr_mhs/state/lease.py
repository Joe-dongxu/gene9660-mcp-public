"""Exclusive cross-process controller ownership; uncertain launches retain their lease."""
import json
from datetime import datetime, timezone
from pathlib import Path
from uuid import uuid4


class DeviceLease:
    def __init__(self, runtime: Path):
        self.path = runtime / "state" / "device-controller.lock"
        self.owner = uuid4().hex

    def acquire(self, operation: str) -> dict:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        record = {"owner": self.owner, "operation": operation,
                  "created_at": datetime.now(timezone.utc).isoformat()}
        try:
            with self.path.open("x", encoding="utf-8") as handle:
                json.dump(record, handle)
        except FileExistsError as exc:
            raise RuntimeError("Another controller owns the device lease; inspect local run/connection state before reconnecting") from exc
        return record

    def release(self) -> None:
        if not self.path.exists():
            return
        value = json.loads(self.path.read_text(encoding="utf-8"))
        if value.get("owner") != self.owner:
            raise RuntimeError("Cannot release another controller's lease")
        self.path.unlink()

    def inspect(self) -> dict | None:
        if not self.path.exists():
            return None
        return json.loads(self.path.read_text(encoding="utf-8"))
