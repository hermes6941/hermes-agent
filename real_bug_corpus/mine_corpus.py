#!/usr/bin/env python3
"""Mine real Hermes bug-fix commits and build structured corpus.

Scans git history for real bug-fix commits, extracts metadata,
classifies fix patterns, and builds real_bug_corpus/*.json."""
import json, os, re, subprocess, sys
from pathlib import Path
from datetime import datetime

REPO = Path(__file__).resolve().parent
CORPUS = REPO / "real_bug_corpus"
CORPUS.mkdir(parents=True, exist_ok=True)

# Candidate commits from git log search (May 15 - Jun 12 2026)
CANDIDATES = [
    # (hash, message)
    ("5a4297a11", "fix(model_metadata): prefer hardcoded 1M for MiniMax M3 over stale models.dev probe"),
    ("311900842", "fix(discord): don't auto-disconnect voice when reply mode is off"),
    ("105625d65", "fix(skills): honour overall_timeout and bound ClawHub catalog walk"),
    ("2ce3ae3d1", "fix(error-classifier): don't misclassify unsupported-param 400s as context overflow"),
    ("19c07c403", "fix(params): send max_completion_tokens for newer OpenAI families on custom endpoints"),
    ("1c055a4c5", "fix(xai): accept Grok Build code during loopback wait + tiny screenshot guard"),
    ("9ca969734", "fix(gateway): return tuple from voice transcription on placeholder caption"),
    ("63a421d4c", "fix(dashboard): _require_token endpoints all 401 behind the OAuth gate"),
    ("d4d4c004f", "fix(config): preserve original .env file mode in remove_env_value too"),
    ("8b982a96a", "fix: guard role_authorized check against MagicMock test sources"),
    ("f8fd30942", "fix(cli): prevent duplicate one-shot finalize on interrupted cleanup"),
    ("d03cdd63e", "fix(cli): run one-shot query cleanup before lease release"),
    ("bbceb90d3", "fix(discord): propagate role_authorized flag so DISCORD_ALLOWED_ROLES works end-to-end"),
    ("2fe7a01ae", "fix(web): rank explicit credentials above managed-gateway probe"),
    ("9caa12f4e", "fix(skills): resolve skill_view by frontmatter name when dir name differs"),
    ("464276228", "fix(langfuse): redact base64 data URIs instead of truncating into invalid base64"),
    ("f082b4ec5", "fix(ci): make parallel runner's exit-4 retry robust for newly-added test files"),
    ("5cf6e28a2", "fix(gateway): auto-start after container restart via planned-stop marker"),
    ("b4170f3ac", "fix(cron): don't strict-scan script-injected output in no-skills jobs"),
    ("7df3aa34b", "fix(dashboard-auth): warn when public_url override is silently rejected"),
    ("29036155c", "fix(terminal): lazy-parse docker env config"),
    ("93340fa3c", "fix(tui_gateway): honor target profile's terminal.cwd on desktop profiles"),
    ("218452b05", "fix(state.db): recover from malformed sqlite_master so hidden sessions resurface"),
    ("57c671499", "fix(models): keep curated Anthropic aliases in /model picker"),
    ("46fedef07", "fix(openrouter): never send reasoning field for adaptive Anthropic routing"),
    ("1febb0824", "fix(anthropic): default new Claude models to the modern thinking config"),
    ("967c325da", "fix(models): read OpenRouter live context_length before hardcoded catalog"),
    ("3a74b7521", "fix(agent): recover from char-based output-cap overflow"),
    ("cb4cc08b0", "fix(codex): record app-server token usage in session accounting"),
    ("218452b05", "fix(state.db): recover from malformed sqlite_master"),
]


def run(cmd):
    r = subprocess.run(cmd, shell=True, capture_output=True, text=True, timeout=30)
    return r.returncode, r.stdout, r.stderr


def classify_pattern(diff_text: str, msg: str, files_changed: list) -> str:
    """Classify the fix pattern from diff content."""
    dl = diff_text.lower()
    if "is true" in dl or "is not none" in dl or "is none" in dl:
        return "condition_tightening"
    if "return" in dl and "tuple" in dl:
        return "return_type_fix"
    if "config" in msg.lower() or ".env" in dl:
        return "config_fix"
    if "parser" in msg.lower() or "parse" in dl:
        return "parser_fix"
    if "guard" in msg.lower() or "getattr" in dl or "hasattr" in dl:
        return "missing_guard"
    if "timeout" in msg.lower() or "timeout" in dl:
        return "timeout_concurrency"
    if "memory" in msg.lower():
        return "memory_policy"
    if "verifier" in msg.lower() or "report" in msg.lower():
        return "verifier_report"
    if "model" in msg.lower() or "provider" in msg.lower():
        return "model_config"
    if "error" in msg.lower() or "classif" in msg.lower():
        return "error_handling"
    if "crash" in msg.lower() or "overflow" in dl:
        return "crash_recovery"
    return "other"


def extract_commit(hash_val: str, msg: str) -> dict:
    """Extract metadata from a commit."""
    rc, out, _ = run(f"git diff --stat {hash_val}^..{hash_val}")
    files_raw = [l.strip() for l in out.split('\n') if l.strip() and '|' in l]
    files_changed = []
    test_files = []
    source_files = []
    for l in files_raw:
        parts = l.split('|')
        fname = parts[0].strip() if parts else ""
        if fname:
            files_changed.append(fname)
            if 'test' in fname.lower():
                test_files.append(fname)
            else:
                source_files.append(fname)

    rc2, diff_out, _ = run(f"git diff {hash_val}^..{hash_val}")
    diff_lines = len(diff_out.strip().split('\n')) if diff_out.strip() else 0
    net_insertions = diff_out.count('\n+') - diff_out.count('\n-') if diff_out else 0

    # Single-file check (source only, ignoring tests)
    single_file = len([f for f in source_files if not f.startswith('tests/') and not f.startswith('benchmark/')]) <= 1

    # Bug category from message
    msg_lower = msg.lower()
    if 'model' in msg_lower or 'provider' in msg_lower:
        category = 'model/provider config'
    elif 'discord' in msg_lower or 'gateway' in msg_lower:
        category = 'platform adapter'
    elif 'config' in msg_lower:
        category = 'config management'
    elif 'cli' in msg_lower:
        category = 'CLI'
    elif 'skills' in msg_lower:
        category = 'skills system'
    elif 'dashboard' in msg_lower:
        category = 'dashboard'
    elif 'error' in msg_lower or 'classif' in msg_lower:
        category = 'error handling'
    elif 'cron' in msg_lower:
        category = 'cron/scheduler'
    elif 'state' in msg_lower or 'db' in msg_lower:
        category = 'state/database'
    elif 'memory' in msg_lower:
        category = 'memory'
    elif 'ci' in msg_lower:
        category = 'CI/tooling'
    else:
        category = 'other'

    pattern = classify_pattern(diff_out, msg, files_changed)

    return {
        "hash": hash_val,
        "message": msg,
        "category": category,
        "pattern": pattern,
        "files_changed": files_changed,
        "source_files": [f for f in source_files if f],
        "test_files": [f for f in test_files if f],
        "diff_lines": diff_lines,
        "source_files_count": len([f for f in source_files if not f.startswith('tests/') and not f.startswith('benchmark/')]),
        "single_file": single_file,
        "has_test_changes": len(test_files) > 0,
    }


def main():
    entries = []

    for hash_val, msg in CANDIDATES:
        # Deduplicate
        if hash_val in [e["hash"] for e in entries]:
            continue
        try:
            entry = extract_commit(hash_val, msg)
            entries.append(entry)
            status = "✅" if entry["single_file"] else "📦"
            tests = "🧪" if entry["has_test_changes"] else "  "
            print(f"  {status}{tests} {hash_val[:8]}: {msg[:60]}")
            print(f"       pattern={entry['pattern']} category={entry['category']} files={entry['source_files_count']} diff={entry['diff_lines']}l")
        except Exception as e:
            print(f"  ❌ {hash_val[:8]}: {e}")

    # Write index
    index = {
        "generated_at": datetime.utcnow().isoformat(),
        "total_candidates": len(entries),
        "entries": entries,
    }
    (CORPUS / "index.json").write_text(json.dumps(index, indent=2))

    # Summary
    print(f"\n=== Corpus Summary ===")
    print(f"Total candidates: {len(entries)}")
    single = sum(1 for e in entries if e["single_file"])
    multi = sum(1 for e in entries if not e["single_file"])
    with_tests = sum(1 for e in entries if e["has_test_changes"])
    print(f"Single-file: {single}, Multi-file: {multi}")
    print(f"With test changes: {with_tests}")

    # Pattern distribution
    patterns = {}
    for e in entries:
        p = e["pattern"]
        patterns[p] = patterns.get(p, 0) + 1
    print(f"\nPattern distribution:")
    for p, c in sorted(patterns.items(), key=lambda x: -x[1]):
        print(f"  {p}: {c}")

    print(f"\nCorpus written: {CORPUS / 'index.json'}")


if __name__ == "__main__":
    main()
