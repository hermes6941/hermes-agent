#!/usr/bin/env python3
"""Pilot: run full_context_repair pipeline on 8 bugs."""
import json, os, sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", ".."))
from agent.full_context_repair import repair, BugCase

BUGS = [
    {
        "bug_id": "9ca96973",
        "commit_message": "fix(gateway): return tuple from voice transcription on placeholder caption",
        "source_files": ["gateway/run.py"],
        "parent_commit": "63a421d4c0e053f9b3241433941bcbca035ad222",
    },
    {
        "bug_id": "46427622",
        "commit_message": "fix(langfuse): redact base64 data URIs instead of truncating into invalid base64",
        "source_files": ["plugins/observability/langfuse/__init__.py"],
        "parent_commit": "bf7abc2f73acde8c128eedb74d1f563385f3ab84",
    },
    {
        "bug_id": "967c325d",
        "commit_message": "fix(models): read OpenRouter live context_length before hardcoded catalog",
        "source_files": ["agent/model_metadata.py"],
        "parent_commit": "f6f573ebaa6351b5b3146b186696b5a179acafd1",
    },
    {
        "bug_id": "3a74b752",
        "commit_message": "fix(agent): recover from char-based output-cap overflow",
        "source_files": ["agent/model_metadata.py"],
        "parent_commit": "24a934295f7f62f59bf112dfdba94390062bd601",
    },
    {
        "bug_id": "2ce3ae3d1",
        "commit_message": "fix(error-classifier): don't misclassify unsupported-param 400s as context overflow",
        "source_files": ["agent/error_classifier.py"],
        "parent_commit": "19c07c40379ba711e9db6a522bd0b7454d9d971f",
    },
    {
        "bug_id": "46fedef07",
        "commit_message": "fix(openrouter): never send reasoning field for adaptive Anthropic models",
        "source_files": ["plugins/model-providers/openrouter/__init__.py"],
        "parent_commit": "ba44de06da10e90f6fcb673c7ea78b2776a7c5f1",
    },
    {
        "bug_id": "f8fd30942",
        "commit_message": "fix(cli): prevent duplicate one-shot finalize on interrupted cleanup",
        "source_files": ["cli.py"],
        "parent_commit": "1967c590edf066f1f41a92920bd21ac712b53cd3",
    },
    {
        "bug_id": "31190084",
        "commit_message": "fix(discord): don't auto-disconnect voice when reply mode is off",
        "source_files": ["gateway/run.py", "plugins/platforms/discord/adapter.py"],
        "parent_commit": "105625d650df6e0cc6b5336c15d5427364f504a4",
    },
]

results = []
for bug in BUGS:
    bid = bug["bug_id"]
    patch_path = f"/tmp/patch_{bid}.diff"
    
    if not os.path.exists(patch_path):
        print(f"{bid}: NO PATCH FILE")
        results.append({"bug_id": bid, "error": "No patch file"})
        continue
    
    with open(patch_path) as f:
        patch_text = f.read()
    
    case = BugCase(
        bug_id=bid,
        commit_message=bug["commit_message"],
        source_files=bug["source_files"],
        parent_commit=bug["parent_commit"],
    )
    
    result = repair(case, llm_fn=lambda p, pt=patch_text: pt)
    results.append({
        "bug_id": result.bug_id,
        "diff_valid": result.diff_valid,
        "apply_ok": result.apply_ok,
        "syntax_ok": result.syntax_ok,
        "verdict": result.verify_verdict,
        "error": result.error[:80] if result.error else "",
        "runtime": result.runtime_seconds,
    })
    
    status = "✅" if result.apply_ok else "❌"
    print(f"{status} {bid}: valid={result.diff_valid} apply={result.apply_ok} " +
          f"syntax={result.syntax_ok} verdict={result.verify_verdict} " +
          f"err={result.error[:50] if result.error else 'none'}")

print("\n\n=== AGGREGATE ===")
valid = sum(1 for r in results if r.get("diff_valid"))
applied = sum(1 for r in results if r.get("apply_ok"))
print(f"Valid diffs: {valid}/{len(results)}")
print(f"Applied: {applied}/{len(results)}")
print(json.dumps(results, indent=2))
