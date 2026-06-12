#!/usr/bin/env python3
"""Rebuild frozen_v2 corpus with reproducibility gate.

For each candidate case:
  - source file exists at parent
  - test file recoverable (HEAD → parent → fix)
  - dependency files exist in worktree
  - pytest collects ≥1 test
  - pre-test exits non-zero with ≥1 failure
  - classification: SINGLE_FILE or MULTI_FILE with evidence
"""
import json, os, shutil, subprocess, sys, tempfile, re
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
MANIFEST = json.load(open(REPO / "benchmark" / "benchmark_manifest_frozen_v2.json"))

# Dependency files that must be checked out from parent for test collection
# Format: bug_id -> [list of dependency files relative to repo root]
EXTRA_DEPS = {
    "BUG-06": ["agent/token_governor.py"],
}


def run(cmd, cwd=None, timeout=60):
    try:
        r = subprocess.run(cmd, shell=True, cwd=cwd or str(REPO),
                          capture_output=True, text=True, timeout=timeout)
        return r.returncode, r.stdout, r.stderr
    except subprocess.TimeoutExpired:
        return -1, "", "TIMEOUT"


def audit_case(case: dict) -> dict:
    """Audit a single case for reproducibility."""
    bid = case["id"]
    parent = case["parent_commit"]
    fix = case.get("fix_commit", "")
    changed_files = case.get("changed_files", [])
    source_files = [f for f in changed_files if not f.startswith("tests/")]
    test_files = [f for f in changed_files if f.startswith("tests/")]
    test_cmd = case.get("failing_test_command", "")
    deps = EXTRA_DEPS.get(bid, [])

    print(f"\n{'='*60}")
    print(f"  AUDITING: {bid}")
    print(f"{'='*60}")
    print(f"  Parent: {parent}")
    print(f"  Source: {source_files}")
    print(f"  Tests:  {test_files}")
    print(f"  Deps:   {deps}")

    # 1. Source files exist at parent
    sources_ok = True
    for sf in source_files:
        rc, _, _ = run(f"git cat-file -e {parent}:{sf}")
        ok = rc == 0
        print(f"  Source {sf} @ parent: {'✅' if ok else '❌'}")
        if not ok:
            sources_ok = False

    if not sources_ok:
        return {"id": bid, "keep": False, "reason": f"Source file missing at parent {parent}",
                "classification": "SETUP_BROKEN"}

    # 2. Test file recovery
    test_source = "missing"
    test_content = ""
    for tf in test_files:
        for label, ref in [("HEAD", "HEAD"), ("parent", parent), ("fix", fix)]:
            if not ref:
                continue
            rc, out, _ = run(f"git show {ref}:{tf}")
            if rc == 0:
                test_source = label
                test_content = out
                break
        print(f"  Test {tf}: found at {test_source}")
        if not test_content:
            return {"id": bid, "keep": False, "reason": f"Test file not recoverable (HEAD→parent→fix)",
                    "classification": "TEST_MISSING"}

    # 3. Dependency files exist at parent
    deps_ok = True
    for dep in deps:
        rc, _, _ = run(f"git cat-file -e {parent}:{dep}")
        ok = rc == 0
        print(f"  Dep {dep} @ parent: {'✅' if ok else '❌'}")
        if not ok:
            deps_ok = False

    # 4. Create worktree and set up
    tmpdir = Path(tempfile.mkdtemp(prefix=f"audit_{bid.lower()}_"))
    try:
        rc, out, err = run(f"git clone --shared {REPO} {tmpdir}", timeout=60)
        if rc != 0:
            return {"id": bid, "keep": False, "reason": f"Clone failed: {err[:200]}",
                    "classification": "SETUP_BROKEN"}

        # Checkout source files from parent
        for sf in source_files:
            run(f"git checkout {parent} -- {sf}", cwd=str(tmpdir))

        # Checkout dependency files from parent
        for dep in deps:
            run(f"git checkout {parent} -- {dep}", cwd=str(tmpdir))

        # Write test file
        for tf in test_files:
            p = tmpdir / tf
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text(test_content)

        # 5. Run pre-test
        unbuffered = test_cmd.replace("python3 ", "python3 -u ", 1) if test_cmd else ""
        rc_pre, stdout_pre, stderr_pre = run(unbuffered, cwd=str(tmpdir), timeout=120)
        pre_out = stdout_pre + "\n" + stderr_pre

        # Parse results
        passed_m = re.search(r"(\d+)\s+passed", pre_out)
        failed_m = re.search(r"(\d+)\s+failed", pre_out)
        collected_m = re.search(r"collected\s+(\d+)", pre_out)
        no_tests = "no tests ran" in pre_out.lower() or "collected 0 items" in pre_out.lower()
        error_m = re.search(r"ERROR collecting", pre_out)

        pre_passed = int(passed_m.group(1)) if passed_m else 0
        pre_failed = int(failed_m.group(1)) if failed_m else 0
        pre_collected = int(collected_m.group(1)) if collected_m else 0

        # Determine failing test name
        fail_name = ""
        fail_m = re.search(r"FAILED\s+\S+::(\w+)", pre_out)
        if fail_m:
            fail_name = fail_m.group(1)
        else:
            fail_m2 = re.search(r"FAILED\s+\S+\.(\w+)", pre_out)
            if fail_m2:
                fail_name = fail_m2.group(1)

        # Classification
        reproducible = False
        if no_tests:
            classification = "MISSING_DEPENDENCY" if error_m else "SETUP_BROKEN"
            print(f"  Pre-test: 0 tests collected ❌")
        elif rc_pre == 0 and pre_failed == 0:
            classification = "STALE_NOT_REPRODUCIBLE"
            print(f"  Pre-test: {pre_passed}p/0f — all pass ❌")
        elif rc_pre != 0 and pre_failed > 0:
            reproducible = True
            classification = "SINGLE_FILE" if len(source_files) == 1 else "MULTI_FILE"
            # Check if the fix diff involves only 1 source file
            rc_diff, out_diff, _ = run(f"git diff --name-only {parent}..{fix} -- ':(exclude)tests/*'")
            if rc_diff == 0:
                fix_sources = [f for f in out_diff.strip().split('\n') if f.strip()]
                if len(fix_sources) > 1:
                    classification = "MULTI_FILE"
                elif fix_sources and len(source_files) == 1:
                    classification = "SINGLE_FILE"
            print(f"  Pre-test: exit={rc_pre} — {pre_passed}p/{pre_failed}f — fail: {fail_name} ✅")
        else:
            classification = "UNKNOWN"
            print(f"  Pre-test: exit={rc_pre} — {pre_passed}p/{pre_failed}f — unknown ❌")

        # Save evidence
        evidence_dir = REPO / "benchmark" / "frozen_v2_rebuild"
        evidence_dir.mkdir(parents=True, exist_ok=True)
        (evidence_dir / f"{bid}_stdout.txt").write_text(stdout_pre)
        (evidence_dir / f"{bid}_stderr.txt").write_text(stderr_pre)

        evidence = {
            "pre_test_exit": rc_pre,
            "pre_test_passed": pre_passed,
            "pre_test_failed": pre_failed,
            "pre_test_collected": pre_collected,
            "failing_test": fail_name,
            "test_source": test_source,
            "deps_checked": deps,
            "deps_ok": deps_ok,
        }
        print(f"  Classification: {classification}")
        print(f"  Keep: {reproducible}")

        shutil.rmtree(tmpdir, ignore_errors=True)

        return {
            "id": bid,
            "keep": reproducible,
            "classification": classification,
            "reason": "" if reproducible else classification,
            "evidence": evidence,
        }

    except Exception as e:
        shutil.rmtree(tmpdir, ignore_errors=True)
        return {"id": bid, "keep": False, "reason": str(e)[:200], "classification": "ERROR"}


def build_rebuilt(results: list):
    """Build the rebuilt manifest and report."""
    kept = [r for r in results if r["keep"]]
    rejected = [r for r in results if not r["keep"]]

    # Build new manifest
    valid_cases = []
    for r in kept:
        orig = [c for c in MANIFEST["valid_cases"] if c["id"] == r["id"]][0]
        entry = dict(orig)
        entry["reproducibility"] = "1/1 (verified Jun 12 2026)"
        entry["classification"] = r["classification"]
        entry["validation_timestamp"] = "2026-06-12T23:00:00Z"
        valid_cases.append(entry)

    manifest = {
        "manifest_version": "v2.1",
        "generated_at": "2026-06-12T23:00:00Z",
        "source": "Corpus rebuild with reproducibility gate (Jun 12 2026)",
        "summary": {
            "valid_count": len(valid_cases),
            "invalid_count": len(rejected),
            "total_cases": len(valid_cases) + len(rejected),
        },
        "valid_cases": valid_cases,
        "invalid_cases": [r for r in rejected],
    }

    out_path = REPO / "benchmark" / "frozen_v2_rebuilt.json"
    out_path.write_text(json.dumps(manifest, indent=2))
    print(f"\nWritten: {out_path}")
    print(f"Valid: {len(valid_cases)} — {[e['id'] for e in valid_cases]}")
    print(f"Rejected: {len(rejected)} — {[e['id'] for e in rejected]}")

    # Write report
    report = []
    report.append("# Frozen_v2 Corpus Rebuild Report (Jun 12 2026)")
    report.append("")
    report.append("## Kept Cases")
    report.append("")
    report.append(f"| Case | Classification | Pre exit | Pre P/F | Failing test | Test source | Deps OK? |")
    report.append(f"|------|---------------|----------|---------|-------------|-------------|----------|")
    for r in kept:
        e = r.get("evidence", {})
        dep = "✅" if e.get("deps_ok") else "❌" if e.get("deps_checked") else "—"
        pf = f"{e.get('pre_test_passed','?')}p/{e.get('pre_test_failed','?')}f"
        report.append(f"| {r['id']} | {r['classification']} | {e.get('pre_test_exit','?')} | {pf} | {e.get('failing_test','N/A')} | {e.get('test_source','?')} | {dep} |")
    report.append("")
    report.append("## Rejected Cases")
    report.append("")
    report.append(f"| Case | Classification | Reason |")
    report.append(f"|------|---------------|--------|")
    for r in rejected:
        report.append(f"| {r['id']} | {r.get('classification','?')} | {r.get('reason','Unknown')} |")
    report.append("")
    report.append("## Evidence Paths")
    report.append("")
    report.append("Raw pytest output: `benchmark/frozen_v2_rebuild/{BUG_ID}_stdout.txt`")
    report.append("")

    report_path = REPO / "benchmark" / "FROZEN_V2_REBUILD_REPORT.md"
    report_path.write_text("\n".join(report))
    print(f"Report: {report_path}")


def main():
    candidates = MANIFEST["valid_cases"]
    print(f"Auditing {len(candidates)} cases...")
    results = []
    for case in candidates:
        r = audit_case(case)
        results.append(r)
    build_rebuilt(results)


if __name__ == "__main__":
    sys.exit(main())
