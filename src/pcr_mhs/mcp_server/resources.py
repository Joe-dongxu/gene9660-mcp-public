"""Evidence and local state resources; no inferred hardware observations."""
import json
from typing import Any
from pcr_mhs.mhs.node import InstrumentNode


def register_resources(server: Any, node: InstrumentNode) -> None:
    @server.resource("pcr://project/device")
    def device_manifest() -> str:
        """Configured project identity and actual implementation stage."""
        return json.dumps(node.describe(), ensure_ascii=False)

    @server.resource("pcr://project/capabilities")
    def capability_manifest() -> str:
        """Implementation, conditions and validation states."""
        return json.dumps(node.capabilities(), ensure_ascii=False)

    @server.resource("pcr://project/evidence")
    def evidence_index() -> str:
        """Release validation scope and supported device profile."""
        return json.dumps(node.evidence(), ensure_ascii=False)

    @server.resource("pcr://project/protocol")
    def protocol_catalog() -> str:
        """Recovered command catalog; never sends a frame."""
        return json.dumps(node.protocol_catalog(), ensure_ascii=False)
