"""Unknown device values remain null until a backend provides observations."""

from dataclasses import asdict, dataclass


@dataclass(frozen=True)
class NodeSnapshot:
    source: str = "no_device"
    connection_state: str = "not_connected"
    hardware_verified: bool = False
    instrument_model: str | None = None
    run_id: str | None = None
    run_state: str = "unknown"
    block_temperature_c: float | None = None
    lid_temperature_c: float | None = None
    cycle: int | None = None
    device_error: str | None = None
    observed_at: str | None = None

    def to_dict(self) -> dict:
        return asdict(self)
