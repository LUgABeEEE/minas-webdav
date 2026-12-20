# SPDX-License-Identifier: Apache-2.0
"""Smoke tests for the MCP server surface.

The MCP server lives behind the optional ``[mcp]`` extra, so this module is
skipped when that dependency is absent (the plain CLI/CI install does not pull
it in). When it *is* installed, the test pins the tool catalogue: an accidental
rename or a dropped ``@mcp.tool`` decorator must not go unnoticed.
"""

from __future__ import annotations

import asyncio
import importlib.util
import unittest

HAS_MCP = importlib.util.find_spec("mcp") is not None

EXPECTED_TOOLS = {
    "nas_ls",
    "nas_stat",
    "nas_tree",
    "nas_find",
    "nas_du",
    "nas_df",
    "nas_cat",
    "nas_get",
    "nas_put",
    "nas_mkdir",
    "nas_mv",
    "nas_cp",
    "nas_rm",
    "nas_probe",
}

# (readOnlyHint, destructiveHint, idempotentHint) — the worst-case effect of each
# tool's allowed arguments. nas_get/nas_put/nas_cp may overwrite an existing
# local or remote file and nas_mv may overwrite dst with force=True, so their
# destructiveHint must be true; nas_probe writes a unique temp path and is not
# read-only.
EXPECTED_ANNOTATIONS = {
    "nas_ls": (True, False, True),
    "nas_stat": (True, False, True),
    "nas_tree": (True, False, True),
    "nas_find": (True, False, True),
    "nas_du": (True, False, True),
    "nas_df": (True, False, True),
    "nas_cat": (True, False, True),
    "nas_get": (False, True, True),
    "nas_put": (False, True, True),
    "nas_mkdir": (False, False, True),
    "nas_mv": (False, True, False),
    "nas_cp": (False, True, True),
    "nas_rm": (False, True, False),
    "nas_probe": (False, False, False),
}


@unittest.skipUnless(HAS_MCP, "optional 'mcp' extra is not installed")
class TestToolCatalogue(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from minas_webdav.mcp_server import mcp

        cls.tools = asyncio.run(mcp.list_tools())

    def test_exactly_the_expected_tools(self):
        names = {tool.name for tool in self.tools}
        self.assertEqual(names, EXPECTED_TOOLS)

    def test_every_tool_has_a_description(self):
        for tool in self.tools:
            with self.subTest(tool=tool.name):
                self.assertTrue((tool.description or "").strip(), f"{tool.name} has no description")
                schema = getattr(tool, "input_schema", None)
                self.assertTrue(schema, f"{tool.name} has no input schema")

    def test_destructive_tool_takes_confirm(self):
        schema = None
        for tool in self.tools:
            if tool.name == "nas_rm":
                schema = getattr(tool, "input_schema", None)
        self.assertIsNotNone(schema)
        self.assertIn("recursive", schema.get("properties", {}))
        self.assertIn("confirm", schema.get("properties", {}))

    def test_annotations_declare_the_worst_case_effect(self):
        for tool in self.tools:
            with self.subTest(tool=tool.name):
                ann = tool.annotations
                self.assertIsNotNone(ann, f"{tool.name} has no annotations")
                got = (
                    getattr(ann, "read_only_hint", None),
                    getattr(ann, "destructive_hint", None),
                    getattr(ann, "idempotent_hint", None),
                )
                self.assertEqual(
                    got,
                    EXPECTED_ANNOTATIONS[tool.name],
                    f"{tool.name}: (readOnly, destructive, idempotent) must follow worst-case authority",
                )


if __name__ == "__main__":
    unittest.main()
