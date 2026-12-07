"""Start the local stdio server or inspect its metadata without MCP dependencies."""

import argparse
import json
from pathlib import Path

from pcr_mhs.mhs.node import InstrumentNode


def main() -> None:
    parser = argparse.ArgumentParser(description="Gene-9660 local MCP services")
    parser.add_argument("--project-root", type=Path, default=Path.cwd())
    parser.add_argument("--describe", action="store_true", help="Print project metadata, then exit")
    args = parser.parse_args()
    node = InstrumentNode(args.project_root)
    if args.describe:
        print(json.dumps(node.describe(), ensure_ascii=False, indent=2))
        return
    from pcr_mhs.mcp_server.server import create_server

    create_server(node).run(transport="stdio")


if __name__ == "__main__":
    main()
