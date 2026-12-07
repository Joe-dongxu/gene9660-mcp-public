"""Actual MCP SDK and stdio checks against offline services and device boundaries."""
import json
import shutil
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from mcp import Client, StdioServerParameters
from pcr_mhs.mcp_server.server import create_server
from pcr_mhs.mhs.node import InstrumentNode


from test_data import synthetic_experiment_bytes


class McpIntegrationTests(unittest.IsolatedAsyncioTestCase):
    async def test_in_memory_offline_services_and_error_boundary(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        for name in ("configs/default.json", "manifest/device.json", "manifest/capabilities.json", "manifest/validation.json"):
            destination = root / name
            destination.parent.mkdir(exist_ok=True)
            shutil.copyfile(ROOT / name, destination)
        sample = root / "data/samples/synthetic.fqd"
        sample.parent.mkdir(parents=True)
        sample.write_bytes(synthetic_experiment_bytes())
        node = InstrumentNode(root)
        async with Client(create_server(node), raise_exceptions=False) as client:
            tools = await client.list_tools()
            advertised = {tool.name for tool in tools.tools}
            self.assertEqual(advertised, {c["id"] for c in node.capabilities()["capabilities"] if c["enabled"]})
            status = await client.call_tool("get_status", {})
            self.assertFalse(status.is_error)
            self.assertIsNone(status.structured_content["block_temperature_c"])
            bad_program = await client.call_tool("validate_program", {"program": {}})
            self.assertFalse(bad_program.structured_content["structure_valid"])
            self.assertFalse(bad_program.structured_content["execution_ready"])
            # An actual device action must surface as an MCP error, not a success object.
            blocked = await client.call_tool("connect_instrument", {"port": "COM999", "confirm": True})
            self.assertTrue(blocked.is_error)
            self.assertIn("OPERATION_DISABLED", blocked.content[0].text)
            files = await client.call_tool("list_experiment_files", {"limit": 1})
            self.assertFalse(files.is_error)
            self.assertGreater(files.structured_content["total"], 0)
            sample_path = str(sample.resolve())
            self.assertIn(sample_path, [file["path"] for file in files.structured_content["files"]])
            inspected = await client.call_tool("inspect_experiment_file", {"path": sample_path})
            self.assertFalse(inspected.is_error)
            summary = await client.call_tool("read_experiment_file", {"path": sample_path})
            self.assertFalse(summary.is_error)
            resources = await client.list_resources()
            self.assertEqual(len(resources.resources), 4)
            evidence = await client.read_resource("pcr://project/evidence")
            self.assertIn("sources", json.loads(evidence.contents[0].text))
            prompts = await client.list_prompts()
            self.assertEqual(len(prompts.prompts), 2)
            prompt = await client.get_prompt("review_pcr_program", {"program_json": "{}"})
            self.assertIn("execution_ready", prompt.messages[0].content.text)

    async def test_stdio_process_exposes_the_implemented_services(self):
        parameters = StdioServerParameters(
            command=sys.executable, args=["-m", "pcr_mhs", "--project-root", str(ROOT)],
            cwd=str(ROOT), env={"PYTHONUTF8": "1"})
        async with Client(parameters, raise_exceptions=True, read_timeout_seconds=30) as client:
            result = await client.call_tool("get_project_info", {})
            self.assertFalse(result.is_error)
            self.assertEqual(result.structured_content["stage"], "implemented_offline")
            self.assertFalse(result.structured_content["hardware_verified"])
            tools = await client.list_tools()
            self.assertIn("read_experiment_file", {t.name for t in tools.tools})
            self.assertIn("prepare_run", {t.name for t in tools.tools})


if __name__ == "__main__":
    unittest.main()
