# SPDX-License-Identifier: Apache-2.0
"""What reaches a tool, and what comes back from one, past the reading of a request."""
import sys
import tempfile
import unittest

from suite_gate import gate, mcp


class Dispatch(unittest.TestCase):

    def test_a_lone_surrogate_is_refused_as_an_argument(self):
        """JSON can carry "\\ud800"; no argument list or standard input can, so the call is
        refused instead of failing on the way to the tool."""
        runner = mcp.Runner(5)
        calls = [("git_surface", {"repo": tempfile.gettempdir(), "base": "main",
                                  "refs": ["\ud800"]}),
                 ("gate", {"repo": tempfile.gettempdir(), "base": "\ud800", "ref": "HEAD"}),
                 ("git_pairmerge", {"repo": tempfile.gettempdir(), "pairs": [["a", "b\udcff"]]})]
        for name, args in calls:
            with self.subTest(name):
                with self.assertRaises(mcp.ToolError) as ctx:
                    mcp.call(runner, name, args)
                self.assertIn("lone surrogate", str(ctx.exception))
        with self.assertRaises(mcp.ToolError):
            gate.run(tempfile.gettempdir(), "main", "\ud800", runner=runner)

    def test_output_nested_too_deep_to_read_is_a_tool_error(self):
        runner = mcp.Runner(30)
        with self.assertRaises(mcp.ToolError) as ctx:
            runner.audit("trust-path", [sys.executable, "-c", "print('[' * 200000)"])
        self.assertIn("did not print an audit result", str(ctx.exception))


if __name__ == "__main__":
    unittest.main()
