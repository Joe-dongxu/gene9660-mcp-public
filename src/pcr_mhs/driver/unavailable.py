"""The scaffold never opens a device, launches an EXE, or loads a vendor DLL."""

from pcr_mhs.safety.policy import require_backend
from pcr_mhs.state.models import NodeSnapshot


class UnavailableDriver:
    def snapshot(self) -> NodeSnapshot:
        return NodeSnapshot()

    def connect(self) -> None:
        require_backend("connect_instrument")

    def start_run(self, prepared_program: dict) -> str:
        require_backend("start_run")

    def stop_run(self, run_id: str) -> None:
        require_backend("stop_run")

    def get_run_data(self, run_id: str) -> dict:
        require_backend("get_run_data")
