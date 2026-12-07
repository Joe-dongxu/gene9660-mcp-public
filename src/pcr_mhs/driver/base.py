"""Backend boundary; future vendor bridges implement this contract."""

from typing import Protocol

from pcr_mhs.state.models import NodeSnapshot


class InstrumentDriver(Protocol):
    def snapshot(self) -> NodeSnapshot: ...

    def connect(self) -> None: ...

    def start_run(self, prepared_program: dict) -> str: ...

    def stop_run(self, run_id: str) -> None: ...

    def get_run_data(self, run_id: str) -> dict: ...
