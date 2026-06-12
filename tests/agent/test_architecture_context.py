"""Tests for architecture_context module."""
import sys
sys.path.insert(0, '/home/hermes/.hermes/hermes-agent')


class TestArchitectureContext:
    """Architecture extraction from source code."""

    SIMPLE_SOURCE = (
        "import os\n"
        "\n"
        "def caller_func():\n"
        "    return callee_func()\n"
        "\n"
        "def callee_func():\n"
        "    return 42\n"
        "\n"
        "class MyClass:\n"
        "    def method_one(self):\n"
        "        self._callback_handler = self._handle_event\n"
        "        pass\n"
        "\n"
        "    def _handle_event(self):\n"
        "        pass\n"
    )

    def test_function_ranges(self):
        """_find_function_ranges finds top-level defs."""
        from agent.architecture_context import _find_function_ranges
        ranges = _find_function_ranges(self.SIMPLE_SOURCE)
        names = list(ranges.keys())
        assert "caller_func" in names
        assert "callee_func" in names
        assert "MyClass" in names

    def test_call_chains(self):
        """extract_architecture finds caller→callee relationships."""
        from agent.architecture_context import extract_architecture
        arch = extract_architecture(
            {"test.py": self.SIMPLE_SOURCE},
            target_functions=["caller_func", "callee_func"],
        )
        # caller_func should list callee_func as a callee
        for entry in arch["call_chains"]:
            fn = entry[0]
            callees = entry[1]
            if fn == "caller_func":
                assert "callee_func" in callees
                break
        else:
            assert False, "caller_func not found in call_chains"

    def test_callback_map(self):
        """Callback assignments are detected."""
        from agent.architecture_context import extract_architecture
        arch = extract_architecture(
            {"test.py": self.SIMPLE_SOURCE},
            target_functions=["method_one"],
        )
        assert len(arch["callback_map"]) >= 1
        texts = [entry[0] for entry in arch["callback_map"]]
        assert any("_callback_handler" in t for t in texts)

    def test_format_architecture(self):
        """format_architecture produces non-empty text."""
        from agent.architecture_context import (
            extract_architecture, format_architecture,
        )
        arch = extract_architecture(
            {"test.py": self.SIMPLE_SOURCE},
            target_functions=["caller_func", "callee_func"],
        )
        text = format_architecture(arch)
        assert len(text) > 50
        assert "Call Chains" in text

    def test_format_max_chars(self):
        """format_architecture respects max_chars limit."""
        from agent.architecture_context import (
            extract_architecture, format_architecture,
        )
        arch = extract_architecture(
            {"test.py": self.SIMPLE_SOURCE * 50},
            target_functions=["caller_func"],
        )
        text = format_architecture(arch, max_chars=500)
        assert len(text) <= 600  # small overhead for truncation marker

    def test_empty_source(self):
        """Empty source returns empty results."""
        from agent.architecture_context import extract_architecture
        arch = extract_architecture({"empty.py": ""}, target_functions=[])
        assert arch["call_chains"] == []

    def test_context_slice_has_content(self):
        """Context slice contains source code for target functions."""
        from agent.architecture_context import extract_architecture
        arch = extract_architecture(
            {"test.py": self.SIMPLE_SOURCE},
            target_functions=["caller_func"],
        )
        assert len(arch["context_slice"]) > 0
        for key, content in arch["context_slice"].items():
            assert "def " in content or "class " in content
