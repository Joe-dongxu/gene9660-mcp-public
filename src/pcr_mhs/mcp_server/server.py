"""Official SDK v2 server with a deterministic node lifetime."""
from contextlib import asynccontextmanager
from mcp.server import MCPServer
from pcr_mhs import __version__
from pcr_mhs.mcp_server.prompts import register_prompts
from pcr_mhs.mcp_server.resources import register_resources
from pcr_mhs.mcp_server.tools import register_tools
from pcr_mhs.mhs.node import InstrumentNode


def create_server(node: InstrumentNode) -> MCPServer:
    @asynccontextmanager
    async def lifespan(server):
        try:
            yield {"node": node}
        finally:
            node.disconnect_instrument()
    server = MCPServer("gene9660", version=__version__, lifespan=lifespan)
    register_tools(server, node)
    register_resources(server, node)
    register_prompts(server)
    return server
