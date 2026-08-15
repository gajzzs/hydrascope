import tempfile
import textwrap
import unittest
from pathlib import Path

from hydrascope import CodeGraphBuilder


class CodeGraphTests(unittest.TestCase):
    def test_build_captures_calls_imports_and_types(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "lib").mkdir()
            (root / "app").mkdir()
            (root / "tests").mkdir()

            (root / "lib" / "helpers.py").write_text(
                textwrap.dedent(
                    """
                    def helper() -> str:
                        return "ok"
                    """
                ).strip()
                + "\n",
                encoding="utf-8",
            )
            (root / "lib" / "service.py").write_text(
                textwrap.dedent(
                    """
                    from lib.helpers import helper

                    def run() -> str:
                        return helper()
                    """
                ).strip()
                + "\n",
                encoding="utf-8",
            )
            (root / "app" / "main.py").write_text(
                textwrap.dedent(
                    """
                    from lib.service import run

                    if __name__ == "__main__":
                        run()
                    """
                ).strip()
                + "\n",
                encoding="utf-8",
            )
            (root / "tests" / "test_service.py").write_text("from lib.service import run\n", encoding="utf-8")
            (root / "pyproject.toml").write_text("[project]\nname = 'sample'\n", encoding="utf-8")

            graph = CodeGraphBuilder(root).build()

            run_symbol = "symbol:lib/service.py::run"
            helper_symbol = "symbol:lib/helpers.py::helper"
            self.assertIn(run_symbol, graph.nodes)
            self.assertIn(helper_symbol, graph.nodes)
            self.assertEqual(graph.nodes[run_symbol]["return_type"], "str")
            self.assertEqual(graph.nodes[helper_symbol]["return_type"], "str")
            self.assertIn("file:lib/service.py", {e.target for e in graph.edges if e.source == "file:app/main.py" and e.relation == "IMPORTS"})
            self.assertIn(helper_symbol, {e.target for e in graph.edges if e.source == run_symbol and e.relation == "CALLS"})

    def test_context_prioritizes_tests_startup_and_config(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "lib").mkdir()
            (root / "app").mkdir()
            (root / "tests").mkdir()

            (root / "lib" / "service.py").write_text("def run() -> str:\n    return 'ok'\n", encoding="utf-8")
            (root / "app" / "main.py").write_text("from lib.service import run\nrun()\n", encoding="utf-8")
            (root / "tests" / "test_service.py").write_text("from lib.service import run\n", encoding="utf-8")
            (root / "pyproject.toml").write_text("[project]\nname='sample'\n", encoding="utf-8")

            graph = CodeGraphBuilder(root).build()
            context = graph.context_for_query("run", hop_limit=4, limit=20)
            ids = {item["id"] for item in context}

            self.assertIn("file:tests/test_service.py", ids)
            self.assertIn("file:app/main.py", ids)
            self.assertIn("file:pyproject.toml", ids)


if __name__ == "__main__":
    unittest.main()
