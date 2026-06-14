"""Tests for target location lock module."""
import subprocess
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent.parent


class TestBuildLock:
    """Build lock generates correct constraints for known bugs."""

    def test_build_lock_exists_for_9ca96973(self):
        from codex_layer.location_lock import build_lock
        lock = build_lock("9ca96973")
        assert lock is not None
        assert lock.target_file == "gateway/run.py"
        assert lock.target_method == "_enrich_message_with_transcription"
        assert lock.target_change_before == "return prefix"
        assert lock.target_change_after == "return prefix, successful_transcripts"

    def test_build_lock_returns_none_for_unknown(self):
        from codex_layer.location_lock import build_lock
        assert build_lock("unknown_bug") is None

    def test_format_lock_section(self):
        from codex_layer.location_lock import build_lock, format_lock_section
        lock = build_lock("9ca96973")
        text = format_lock_section(lock)
        assert "## EDIT_ONLY" in text
        assert "## DO_NOT_EDIT" in text
        assert "## REQUIRED_SCOPE" in text
        assert "gateway/run.py" in text
        assert "successful_transcripts" in text
        assert "enriched_parts" in text


class TestValidateLock:
    """Post-validation rejects wrong-location patches, allows correct ones."""

    def test_rejects_patch_outside_required_block(self):
        """Patch targeting line before enriched_parts block → rejected."""
        from codex_layer.location_lock import build_lock, validate_lock

        lock = build_lock("9ca96973")
        # Patch targeting the STT-disabled return (line 11442, before enriched_parts)
        bad_patch = (
            "diff --git a/gateway/run.py b/gateway/run.py\n"
            "--- a/gateway/run.py\n"
            "+++ b/gateway/run.py\n"
            "@@ -11442,1 +11442,1 @@\n"
            "-return prefix\n"
            "+return prefix, successful_transcripts\n"
        )

        passed, reason, detail = validate_lock(
            bad_patch, lock,
            repo_path=str(REPO),
            parent_commit="63a421d4c0e053f9b3241433941bcbca035ad222",
        )
        assert not passed, f"Should reject: {reason} — {detail}"
        assert reason in ("OUTSIDE_REQUIRED_BLOCK", "BEFORE_VARIABLE_DEFINITION")

    def test_rejects_patch_before_variable_definition(self):
        """Patch before successful_transcripts defined → rejected."""
        from codex_layer.location_lock import build_lock, validate_lock

        lock = build_lock("9ca96973")
        # Patch targeting very early in the file (before enriched_parts)
        bad_patch = (
            "diff --git a/gateway/run.py b/gateway/run.py\n"
            "--- a/gateway/run.py\n"
            "+++ b/gateway/run.py\n"
            "@@ -1,1 +1,1 @@\n"
            "-import os\n"
            "+import os  # test\n"
        )

        passed, reason, detail = validate_lock(
            bad_patch, lock,
            repo_path=str(REPO),
            parent_commit="63a421d4c0e053f9b3241433941bcbca035ad222",
        )
        assert not passed

    def test_rejects_patch_in_wrong_file(self):
        """Patch touching a non-target file → rejected."""
        from codex_layer.location_lock import build_lock, validate_lock

        lock = build_lock("9ca96973")
        bad_patch = (
            "diff --git a/some_other_file.py b/some_other_file.py\n"
            "--- a/some_other_file.py\n"
            "+++ b/some_other_file.py\n"
            "@@ -1,1 +1,1 @@\n"
            "-x\n"
            "+y\n"
        )

        passed, reason, detail = validate_lock(
            bad_patch, lock,
            repo_path=str(REPO),
            parent_commit="63a421d4c0e053f9b3241433941bcbca035ad222",
        )
        assert not passed
        assert reason == "WRONG_FILE"

    def test_allows_canonical_human_patch(self):
        """Canonical human patch for 9ca96973 → allowed."""
        from codex_layer.location_lock import build_lock, validate_lock

        lock = build_lock("9ca96973")
        patch_path = REPO / "benchmark" / "canonical_corpus_v1" / "9ca96973.patch"

        # Extract the source-only portion (not the test)
        import subprocess as sp
        r = sp.run(
            ["sed", "-n", "/^diff --git a\\/gateway/,/^diff --git/p",
             str(patch_path)],
            capture_output=True, text=True, timeout=10,
        )
        # Remove the trailing "diff --git" line from sed output
        lines = r.stdout.splitlines()
        human_patch = "\n".join(lines[:-1]) if lines[-1].startswith("diff --git") else r.stdout

        passed, reason, detail = validate_lock(
            human_patch, lock,
            repo_path=str(REPO),
            parent_commit="63a421d4c0e053f9b3241433941bcbca035ad222",
        )
        assert passed, f"Should allow human patch: {reason} — {detail}"


class TestLockIntegration:
    """Lock integrates with harness pipeline."""

    def test_harness_imports_lock(self):
        from codex_layer.location_lock import build_lock, validate_lock
        assert build_lock is not None
        assert validate_lock is not None

    def test_harness_wiring_present(self):
        content = (REPO / "agent" / "codex_harness.py").read_text()
        assert "location_lock" in content or "TARGET_LOCATION_LOCK" in content
