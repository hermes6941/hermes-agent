#!/usr/bin/env python3
"""Minimal verify_patch — verify a proposed patch without LLM repair.

Verifies a patch is syntactically valid, applies cleanly, and passes
the targeted test suite.

Reuses repair_bridge infrastructure: diff gate, syntax gate, test runner,
path normalization, verifier/self-challenge format.

Does NOT:
  - generate patches (no LLM call)
  - claim the bug existed
  - claim semantic correctness beyond tests
  - claim full production safety
"""

import json, logging, os, re, shutil, subprocess, sys, tempfile, time
from pathlib import Path
from typing import Optional, Tuple

logger = logging.getLogger(__name__)

REPO_ROOT = Path(__file__).resolve().parent.parent

# ---------------------------------------------------------------------------
# Reused from repair_bridge
# ---------------------------------------------------------------------------


def _run(cmd: str, cwd: str, timeout: int = 120) -> Tuple[int, str, str]:
    try:
        r = subprocess.run(
            cmd, shell=True, cwd=cwd, capture_output=True, text=True,
            timeout=timeout,
        )
        return r.returncode, r.stdout, r.stderr
    except subprocess.TimeoutExpired as e:
        return -1, e.stdout or "", e.stderr or ""
    except Exception as e:
        return -1, "", str(e)


_HUNK_RE = re.compile(r"^@@ -(\d+)(?:,(\d+))? \+(\d+)(?:,(\d+))? @@")


def _validate_diff(diff_text: str, target_file: str,
                   worktree_source_files: list,
                   worktree_dir: Optional[Path] = None) -> dict:
    """Validate a unified diff. Returns {valid, status, reason}."""
    if not diff_text or not diff_text.strip():
        return {"valid": False, "status": "EMPTY_DIFF", "reason": "Diff text is empty"}
    lines = diff_text.splitlines()
    if len(lines) < 3:
        return {"valid": False, "status": "MALFORMED_DIFF",
                "reason": f"Too few lines ({len(lines)})"}
    has_diff_hdr = any(l.startswith("diff --git") or l.startswith("--- ") or l.startswith("+++ ") for l in lines)
    if not has_diff_hdr:
        return {"valid": False, "status": "MALFORMED_DIFF",
                "reason": "No unified diff headers found"}
    hunk_hdrs = [l for l in lines if _HUNK_RE.match(l.strip())]
    if not hunk_hdrs:
        return {"valid": False, "status": "MALFORMED_DIFF",
                "reason": "No hunk headers (@@ ... @@) found"}
    for hh in hunk_hdrs:
        m = _HUNK_RE.match(hh.strip())
        if not m:
            continue
        oc = int(m.group(2)) if m.group(2) else 1
        nc = int(m.group(4)) if m.group(4) else 1
        if oc < 0 or nc < 0:
            return {"valid": False, "status": "HUNK_MISMATCH",
                    "reason": "Negative line count in hunk"}
    # Target file existence check
    if target_file and worktree_dir:
        tp = worktree_dir / target_file
        if not tp.exists() and target_file in worktree_source_files:
            return {"valid": False, "status": "TARGET_MISSING",
                    "reason": f"Target file {target_file} does not exist in worktree"}
    return {"valid": True, "status": "VALID_DIFF", "reason": "All integrity checks passed"}


def _get_all_diff_files(diff_text: str) -> list:
    """Extract ALL modified files from a unified diff."""
    files = set()
    for line in diff_text.splitlines():
        s = line.strip()
        if s.startswith("+++ b/"):
            f = s[6:]
            if f and f != "/dev/null":
                files.add(f)
        elif s.startswith("--- a/"):
            f = s[6:]
            if f and f != "/dev/null":
                files.add(f)
    return sorted(files)


def _get_modified_files(diff_text: str) -> list:
    files = set()
    for line in diff_text.splitlines():
        s = line.strip()
        if s.startswith("+++ b/"):
            f = s[6:]
            if f.endswith(".py"):
                files.add(f)
    return sorted(files)


def _run_syntax_gate(worktree_dir: Path, modified_files: list,
                     artifact_path: Path) -> dict:
    """Run py_compile on modified .py files."""
    if not modified_files:
        return {"status": "SKIPPED", "files_checked": [], "error_saved_to": ""}
    results = []
    all_passed = True
    errors_text = []
    for f in modified_files:
        fp = worktree_dir / f
        if not fp.exists():
            results.append({"file": f, "passed": False, "error": "File not found"})
            all_passed = False
            continue
        rc, _, err = _run(f"python3 -m py_compile {fp}", cwd=str(fp.parent), timeout=30)
        passed = rc == 0
        results.append({"file": f, "passed": passed, "error": err[:200] if not passed else ""})
        if not passed:
            all_passed = False
            errors_text.append(f"{f}: {err[:100]}")
    error_path = ""
    if not all_passed:
        error_path = str(artifact_path / "syntax_error.txt")
        Path(error_path).write_text("\n".join(errors_text))
    return {
        "status": "PASSED" if all_passed else "SYNTAX_REJECTED",
        "files_checked": results,
        "error_saved_to": error_path,
    }


def _normalize_path(target_file: str, source_files: list) -> str:
    """Normalize basename-only path to full path if uniquely identifiable."""
    if "/" in target_file or not source_files:
        return target_file
    for sf in source_files:
        if sf.endswith(f"/{target_file}"):
            return sf
    return target_file


# ---------------------------------------------------------------------------
# Verify logic
# ---------------------------------------------------------------------------


def verify_patch(
    patch_text: str,
    test_command: str,
    parent_commit: str = "HEAD",
    source_files: Optional[list] = None,
    timeout: int = 120,
) -> dict:
    """Verify a proposed patch.

    Returns dict with:
        verdict: VERIFIED_SAFE | SYNTAX_REJECTED | TEST_FAILED |
                 PATCH_APPLY_FAILED | INVALID_DIFF | INCONCLUSIVE
        detail: per-stage results
        evidence: artifact paths
        self_challenge: dict
        runtime_seconds: float
    """
    t_start = time.monotonic()
    result = {
        "verdict": "INCONCLUSIVE",
        "detail": {},
        "evidence": {},
        "self_challenge": {},
        "runtime_seconds": 0.0,
    }

    # ── Validate patch ──
    if not patch_text or not patch_text.strip():
        result["verdict"] = "INCONCLUSIVE"
        result["detail"]["error"] = "Empty patch"
        result["runtime_seconds"] = time.monotonic() - t_start
        return result

    # Extract target file
    target_file = ""
    for line in patch_text.splitlines():
        s = line.strip()
        if s.startswith("+++ b/"):
            target_file = s[6:]
            break
        if s.startswith("--- a/"):
            target_file = s[6:]
            break

    if not target_file:
        result["verdict"] = "INVALID_DIFF"
        result["detail"]["error"] = "Cannot determine target file from patch"
        result["runtime_seconds"] = time.monotonic() - t_start
        return result

    target_file = _normalize_path(target_file, source_files or [])
    result["detail"]["target_file"] = target_file

    # ── Create worktree ──
    worktree_dir = Path(tempfile.mkdtemp(prefix="verify_"))
    rc, out, err = _run(f"git clone --shared {REPO_ROOT} {worktree_dir}", cwd=str(REPO_ROOT), timeout=60)
    if rc != 0:
        shutil.rmtree(worktree_dir, ignore_errors=True)
        result["verdict"] = "INCONCLUSIVE"
        result["detail"]["error"] = f"Clone failed: {err[:200]}"
        result["runtime_seconds"] = time.monotonic() - t_start
        return result

    # Checkout parent — reset ALL diff files to parent commit so the patch applies cleanly
    if parent_commit != "HEAD":
        all_files = _get_all_diff_files(patch_text)
        for f in all_files:
            _run(f"git checkout {parent_commit} -- {f}", cwd=str(worktree_dir), timeout=30)

    # ── Diff integrity gate ──
    gate = _validate_diff(patch_text, target_file, source_files or [], worktree_dir)
    result["detail"]["diff_gate"] = gate
    if not gate["valid"]:
        result["verdict"] = "INVALID_DIFF"
        result["detail"]["error"] = f"Diff gate: {gate['status']} — {gate['reason']}"
        result["runtime_seconds"] = time.monotonic() - t_start
        shutil.rmtree(worktree_dir, ignore_errors=True)
        return result

    # ── Apply patch ──
    patch_path = worktree_dir / ".verify_patch.diff"
    patch_path.write_text(patch_text)
    rc_apply, _, err_apply = _run(f"git apply {patch_path.name}",
                                   cwd=str(worktree_dir), timeout=30)
    apply_ok = rc_apply == 0
    result["detail"]["apply"] = {"exit": rc_apply, "error": err_apply[:200]}

    if not apply_ok:
        # Try patch -p1
        rc_patch, _, err_patch = _run(f"patch -p1 < {patch_path.name}",
                                      cwd=str(worktree_dir), timeout=30)
        apply_ok = rc_patch == 0
        result["detail"]["apply"] = {"method": "patch_p1", "exit": rc_patch,
                                     "error": err_patch[:200]}

    if not apply_ok:
        result["verdict"] = "PATCH_APPLY_FAILED"
        result["detail"]["error"] = "Patch failed: git apply and patch -p1 both failed"
        result["runtime_seconds"] = time.monotonic() - t_start
        shutil.rmtree(worktree_dir, ignore_errors=True)
        return result

    # ── Syntax gate ──
    modified_files = _get_modified_files(patch_text)
    artifacts_dir = REPO_ROOT / "benchmark" / "verify_patch_output"
    artifacts_dir.mkdir(parents=True, exist_ok=True)
    syntax = _run_syntax_gate(worktree_dir, modified_files, artifacts_dir)
    result["detail"]["syntax_gate"] = syntax

    if syntax["status"] == "SYNTAX_REJECTED":
        result["verdict"] = "SYNTAX_REJECTED"
        result["detail"]["error"] = "Syntax gate rejected patched files"
        result["runtime_seconds"] = time.monotonic() - t_start
        shutil.rmtree(worktree_dir, ignore_errors=True)
        return result

    # ── Run tests ──
    unbuffered = test_command.replace("python3 ", "python3 -u ", 1) if test_command else ""
    rc_test, stdout_test, stderr_test = _run(unbuffered, cwd=str(worktree_dir), timeout=timeout)
    test_output = stdout_test + "\n" + stderr_test

    # Save artifacts
    (artifacts_dir / "test_stdout.txt").write_text(stdout_test)
    (artifacts_dir / "test_stderr.txt").write_text(stderr_test)

    import re
    passed_m = re.search(r"(\d+)\s+passed", test_output)
    failed_m = re.search(r"(\d+)\s+failed", test_output)
    passed = int(passed_m.group(1)) if passed_m else 0
    failed = int(failed_m.group(1)) if failed_m else 0

    result["detail"]["test"] = {
        "exit": rc_test,
        "passed": passed,
        "failed": failed,
        "output_path": str(artifacts_dir / "test_stdout.txt"),
    }

    if rc_test == 0 and failed == 0:
        result["verdict"] = "VERIFIED_SAFE"
    else:
        result["verdict"] = "TEST_FAILED"

    # ── Self-challenge ──
    result["self_challenge"] = {
        "claims": [
            {"claim": f"Patch applies cleanly", "classification": "PROVEN",
             "evidence": f"git apply exit={rc_apply}"},
            {"claim": f"Syntax check passes", "classification": "PROVEN",
             "evidence": f"{len(modified_files)} files checked"},
            {"claim": f"Test suite: {passed}p/{failed}f", "classification": "PROVEN",
             "evidence": f"exit={rc_test}"},
        ],
        "confidence": "HIGH" if result["verdict"] == "VERIFIED_SAFE" else "MEDIUM",
        "overstated_risk": [
            "Verification does not prove the bug existed",
            "Tests may not cover all edge cases",
            "Full production safety not guaranteed",
        ],
        "falsification": [
            "Different test environment may produce different results",
            "Missing dependency may cause false failures",
        ],
        "not_verified": [
            "Does NOT verify semantic correctness",
            "Does NOT verify the patch fixes the intended issue",
            "Does NOT run integration/production tests",
        ],
    }

    result["evidence"] = {
        "test_stdout": str(artifacts_dir / "test_stdout.txt"),
        "test_stderr": str(artifacts_dir / "test_stderr.txt"),
        "patch_diff": str(patch_path),
    }

    result["runtime_seconds"] = round(time.monotonic() - t_start, 1)
    shutil.rmtree(worktree_dir, ignore_errors=True)
    return result


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------


def main():
    import argparse

    parser = argparse.ArgumentParser(
        description="Verify a proposed patch without LLM repair.\n"
                    "Checks: diff integrity, syntax, target test suite.\n"
                    "Does NOT claim the bug existed or semantic correctness."
    )
    parser.add_argument("--patch", help="Path to patch file (.diff)")
    parser.add_argument("--commit", help="Git commit hash to extract diff from")
    parser.add_argument("--test", required=True, help="Test command to run (e.g. 'python3 -m pytest tests/...')")
    parser.add_argument("--parent", default="HEAD", help="Parent commit for checkout (default: HEAD)")
    parser.add_argument("--verbose", "-v", action="store_true")

    args = parser.parse_args()

    logging.basicConfig(
        level=logging.DEBUG if args.verbose else logging.INFO,
        format="%(levelname)s [%(name)s] %(message)s",
    )

    if not args.patch and not args.commit:
        print("Error: Provide --patch or --commit")
        sys.exit(1)

    # Get patch text
    if args.patch:
        patch_path = Path(args.patch)
        if not patch_path.exists():
            print(f"Error: Patch file not found: {args.patch}")
            sys.exit(1)
        patch_text = patch_path.read_text()
    else:
        rc, out, _ = _run(f"git diff {args.commit}^..{args.commit}", cwd=str(REPO_ROOT))
        if rc != 0:
            rc, out, _ = _run(f"git show {args.commit} --format='' --no-color", cwd=str(REPO_ROOT))
        patch_text = out
        if not patch_text.strip():
            print(f"Error: Could not get diff for commit {args.commit}")
            sys.exit(1)

    result = verify_patch(
        patch_text=patch_text,
        test_command=args.test,
        parent_commit=args.parent,
    )

    # ── Report ──
    print()
    print("=" * 60)
    print(f"  VERIFY PATCH RESULT: {result['verdict']}")
    print("=" * 60)
    print(f"  Target file:   {result['detail'].get('target_file', '?')}")
    print(f"  Diff gate:     {result['detail'].get('diff_gate', {}).get('status', 'N/A')}")
    print(f"  Apply:         exit={result['detail'].get('apply', {}).get('exit', '?')}")
    syntax_s = result['detail'].get('syntax_gate', {}).get('status', 'N/A')
    print(f"  Syntax gate:   {syntax_s}")
    test_d = result['detail'].get('test', {})
    if test_d:
        print(f"  Test:          exit={test_d.get('exit','?')}  {test_d.get('passed','?')}p/{test_d.get('failed','?')}f")
    print(f"  Runtime:       {result['runtime_seconds']}s")
    if result['detail'].get('error'):
        print(f"  Error:         {result['detail']['error']}")
    print()

    # Self-challenge
    sc = result.get("self_challenge", {})
    if sc.get("claims"):
        print("  SELF-CHALLENGE:")
        print(f"  Confidence: {sc.get('confidence', 'N/A')}")
        for c in sc["claims"]:
            icon = {"PROVEN": "✅", "FALSE": "❌"}.get(c["classification"], "⚠️")
            print(f"  {icon} {c['claim']}: {c.get('evidence','')[:80]}")
        print()

    # Save report
    report_path = REPO_ROOT / "benchmark" / "verify_patch_output" / "report.json"
    report_path.parent.mkdir(parents=True, exist_ok=True)
    report_path.write_text(json.dumps(result, indent=2, default=str))
    logger.info("Report saved: %s", report_path)

    return 0 if result["verdict"] == "VERIFIED_SAFE" else 1


if __name__ == "__main__":
    sys.exit(main())
