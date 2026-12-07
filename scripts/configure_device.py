"""Generate local device and MCP client configuration without opening a COM port."""
import argparse
import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
from pcr_mhs.deployment import configure_device, write_client_configs


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--vendor-root", type=Path)
    parser.add_argument("--port")
    parser.add_argument("--serial-number")
    args = parser.parse_args()
    supplied = (args.vendor_root is not None, args.port is not None, args.serial_number is not None)
    if any(supplied) and not all(supplied):
        parser.error("Supply --vendor-root, --port and --serial-number together")
    result = {"hardware_opened": False}
    if all(supplied):
        result["deployment"] = configure_device(ROOT, args.vendor_root, args.port, args.serial_number)
    result["client_configs"] = write_client_configs(ROOT)
    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
