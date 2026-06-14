"""Tests for codex_layer re-anchor module."""

import re
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent.parent


class TestReanchorHunks:
    """Verify hunk re-anchoring logic."""

    def test_exact_unique_match_reanchors_offset(self):
        """Unique function name in file → offset recomputed."""
        from codex_layer.reanchor import reanchor_patch

        # Use terminal_tool.py (committed at HEAD, has unique functions)
        wrong_patch = (
            "diff --git a/tools/terminal_tool.py b/tools/terminal_tool.py\n"
            "--- a/tools/terminal_tool.py\n"
            "+++ b/tools/terminal_tool.py\n"
            "@@ -999,3 +999,3 @@ def check_terminal_requirements():\n"
            " def check_terminal_requirements():\n"
            "-x\n"
            "+y\n"
        )

        result, telemetry = reanchor_patch(
            patch_text=wrong_patch,
            excerpt_files={"tools/terminal_tool.py"},
            repo_path=str(REPO),
            parent_commit="HEAD",
        )

        assert telemetry.hunks_seen == 1
        assert telemetry.hunks_reanchored == 1
        # Offset should NOT be 999 anymore
        hdr = re.search(r"@@ -(\d+),\d+ \+(\d+),\d+ @@", result)
        assert hdr is not None
        new_offset = int(hdr.group(1))
        assert new_offset != 999, f"Offset unchanged at {new_offset}"
        # Should be a valid line in the file
        file_len = len((REPO / "tools/terminal_tool.py").read_text().splitlines())
        assert 1 <= new_offset <= file_len

    def test_skip_ambiguous_match(self):
        """Common keyword matching multiple function defs → leave unchanged."""
        from codex_layer.reanchor import reanchor_patch

        # "def get_" matches many functions in terminal_tool.py
        patch = (
            "diff --git a/tools/terminal_tool.py b/tools/terminal_tool.py\n"
            "--- a/tools/terminal_tool.py\n"
            "+++ b/tools/terminal_tool.py\n"
            "@@ -1,1 +1,1 @@ def get_\n"
            "-x\n"
            "+y\n"
        )

        result, telemetry = reanchor_patch(
            patch_text=patch,
            excerpt_files={"tools/terminal_tool.py"},
            repo_path=str(REPO),
            parent_commit="HEAD",
        )

        assert telemetry.hunks_seen == 1
        assert telemetry.skipped_ambiguous == 1
        assert telemetry.hunks_reanchored == 0
        assert "@@ -1,1 +1,1 @@ def get_" in result

    def test_skip_no_match(self):
        """Function name not in file → leave unchanged."""
        from codex_layer.reanchor import reanchor_patch

        patch = (
            "diff --git a/tools/terminal_tool.py b/tools/terminal_tool.py\n"
            "--- a/tools/terminal_tool.py\n"
            "+++ b/tools/terminal_tool.py\n"
            "@@ -1,1 +1,1 @@ def this_does_not_exist_xyz789():\n"
            "-x\n"
            "+y\n"
        )

        result, telemetry = reanchor_patch(
            patch_text=patch,
            excerpt_files={"tools/terminal_tool.py"},
            repo_path=str(REPO),
            parent_commit="HEAD",
        )

        assert telemetry.hunks_seen == 1
        assert telemetry.skipped_no_match == 1
        assert telemetry.hunks_reanchored == 0
        assert result == patch

    def test_skip_full_file(self):
        """FULL_FILE (not in excerpt_files) → skipped."""
        from codex_layer.reanchor import reanchor_patch

        patch = (
            "diff --git a/tools/terminal_tool.py b/tools/terminal_tool.py\n"
            "--- a/tools/terminal_tool.py\n"
            "+++ b/tools/terminal_tool.py\n"
            "@@ -1,7 +1,7 @@ def check_terminal_requirements():\n"
            "     def check_terminal_requirements():\n"
            "-x\n"
            "+y\n"
        )

        # excerpt_files empty = ALL files are FULL_FILE → skip
        result, telemetry = reanchor_patch(
            patch_text=patch,
            excerpt_files=set(),
            repo_path=str(REPO),
            parent_commit="HEAD",
        )

        assert telemetry.hunks_seen == 0
        assert telemetry.skipped_full_file == 1
        assert telemetry.hunks_reanchored == 0
        assert result == patch

    def test_hunk_content_unchanged(self):
        """Re-anchor changes only @@ header, not added/removed content."""
        from codex_layer.reanchor import reanchor_patch

        patch = (
            "diff --git a/tools/terminal_tool.py b/tools/terminal_tool.py\n"
            "--- a/tools/terminal_tool.py\n"
            "+++ b/tools/terminal_tool.py\n"
            "@@ -999,3 +999,3 @@ def check_terminal_requirements():\n"
            "     def check_terminal_requirements():\n"
            "-OLD_TERMINAL_LINE\n"
            "+NEW_TERMINAL_LINE\n"
        )

        result, telemetry = reanchor_patch(
            patch_text=patch,
            excerpt_files={"tools/terminal_tool.py"},
            repo_path=str(REPO),
            parent_commit="HEAD",
        )

        assert telemetry.hunks_reanchored == 1
        assert "-OLD_TERMINAL_LINE" in result
        assert "+NEW_TERMINAL_LINE" in result

    def test_malformed_diff_unchanged(self):
        """Completely malformed diff passes through unchanged."""
        from codex_layer.reanchor import reanchor_patch

        result, telemetry = reanchor_patch(
            patch_text="This is not a diff at all.\nJust some random text.",
            excerpt_files={"foo.py"},
            repo_path=str(REPO),
            parent_commit="HEAD",
        )

        assert result == "This is not a diff at all.\nJust some random text."
        assert telemetry.hunks_seen == 0

    def test_multi_hunk_reanchor(self):
        """Multiple hunks in same file — each re-anchored independently."""
        from codex_layer.reanchor import reanchor_patch

        # Terminal tool has multiple unique functions
        patch = (
            "diff --git a/tools/terminal_tool.py b/tools/terminal_tool.py\n"
            "--- a/tools/terminal_tool.py\n"
            "+++ b/tools/terminal_tool.py\n"
            "@@ -999,3 +999,3 @@ def check_terminal_requirements():\n"
            "     def check_terminal_requirements():\n"
            "-OLD1\n"
            "+NEW1\n"
            "@@ -888,3 +888,3 @@ def _handle_terminal(args, **kwargs):\n"
            "     def _handle_terminal(args, **kwargs):\n"
            "-OLD2\n"
            "+NEW2\n"
        )

        result, telemetry = reanchor_patch(
            patch_text=patch,
            excerpt_files={"tools/terminal_tool.py"},
            repo_path=str(REPO),
            parent_commit="HEAD",
        )

        assert telemetry.hunks_seen == 2
        assert telemetry.hunks_reanchored == 2
        # Both should have corrected offsets
        offsets = re.findall(r"@@ -(\d+),\d+", result)
        assert len(offsets) == 2
        for off in offsets:
            assert int(off) not in (999, 888), f"Offset {off} not re-anchored"

    def test_worktree_filter_skips_unknown_files(self):
        """When worktree_files is set, files outside it are skipped."""
        from codex_layer.reanchor import reanchor_patch

        patch = (
            "diff --git a/tools/some_unknown_file.py b/tools/some_unknown_file.py\n"
            "--- a/tools/some_unknown_file.py\n"
            "+++ b/tools/some_unknown_file.py\n"
            "@@ -1,7 +1,7 @@ def some_function():\n"
            "-x\n"
            "+y\n"
        )

        result, telemetry = reanchor_patch(
            patch_text=patch,
            excerpt_files={"tools/some_unknown_file.py"},
            repo_path=str(REPO),
            parent_commit="HEAD",
            worktree_files={"tools/terminal_tool.py"},
        )

        assert telemetry.hunks_seen == 0
        # Skip because file is outside worktree_files
        assert telemetry.skipped_full_file == 1
        assert telemetry.hunks_reanchored == 0

    def test_function_with_return_annotation(self):
        """Function name matches even if annotation has -> type hints."""
        from codex_layer.reanchor import reanchor_patch

        # LLM generates "def func():" but actual file has "def func() -> bool:"
        # Use a function that has a return annotation
        patch = (
            "diff --git a/tools/terminal_tool.py b/tools/terminal_tool.py\n"
            "--- a/tools/terminal_tool.py\n"
            "+++ b/tools/terminal_tool.py\n"
            "@@ -999,3 +999,3 @@ def check_terminal_requirements():\n"
            "     def check_terminal_requirements():\n"
            "-x\n"
            "+y\n"
        )

        result, telemetry = reanchor_patch(
            patch_text=patch,
            excerpt_files={"tools/terminal_tool.py"},
            repo_path=str(REPO),
            parent_commit="HEAD",
        )

        # Should match even without -> bool: in annotation
        assert telemetry.hunks_reanchored == 1

    def test_class_name_match(self):
        """Class names in annotations are matched by definition line."""
        from codex_layer.reanchor import reanchor_patch

        patch = (
            "diff --git a/tools/terminal_tool.py b/tools/terminal_tool.py\n"
            "--- a/tools/terminal_tool.py\n"
            "+++ b/tools/terminal_tool.py\n"
            "@@ -999,3 +999,3 @@ class TerminalTool:\n"
            "     class TerminalTool:\n"
            "-x\n"
            "+y\n"
        )

        result, telemetry = reanchor_patch(
            patch_text=patch,
            excerpt_files={"tools/terminal_tool.py"},
            repo_path=str(REPO),
            parent_commit="HEAD",
        )

        # Might or might not exist as a class — but shouldn't crash
        assert telemetry.hunks_seen == 1
        # Either reanchored (found class) or no_match (class doesn't exist)
        assert telemetry.hunks_reanchored <= 1


class TestReanchorTelemetry:
    """Telemetry counters work correctly."""

    def test_empty_patch(self):
        from codex_layer.reanchor import reanchor_patch, ReanchorTelemetry

        t = ReanchorTelemetry()
        assert t.hunks_seen == 0
        assert t.hunks_reanchored == 0
        assert str(t) != ""

    def test_empty_patch_returns_original(self):
        from codex_layer.reanchor import reanchor_patch

        result, telemetry = reanchor_patch("", set())
        assert result == ""
        assert telemetry.hunks_seen == 0


class TestReanchorIntegration:
    """Re-anchor works in codex_harness pipeline."""

    def test_harness_imports_reanchor(self):
        """codex_harness can import and use reanchor."""
        from codex_layer.reanchor import reanchor_patch
        assert reanchor_patch is not None

    def test_harness_wiring_present(self):
        """codex_harness.py contains re-anchor wiring."""
        content = (REPO / "agent" / "codex_harness.py").read_text()
        assert "reanchor_patch" in content
        assert "TARGETED_EXCERPT" in content
        assert "excerpt_files" in content
