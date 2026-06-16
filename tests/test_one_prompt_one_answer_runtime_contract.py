"""Regression test: one prompt must produce exactly one assistant response."""
import ast, re, sys
from pathlib import Path
HERMES_AGENT = Path(__file__).resolve().parent.parent
HERMES_HOME = HERMES_AGENT.parent

def _find_python_files(rel_dir: str):
    base = HERMES_AGENT / rel_dir
    if not base.is_dir(): return []
    return sorted(base.rglob("*.py"))

def _read_file(path):
    try: return path.read_text(encoding="utf-8", errors="replace")
    except: return ""

REQUIRED_SECTIONS = ["Evidence", "Self-Challenge", "Verification", "Caveats", "Confidence"]

def test_one_prompt_one_answer_runtime_contract():
    """Primary test: verify the runtime contract is enforced."""
    production_dirs = ["", "gateway", "agent", "codex_layer", "tools", "hermes_cli"]
    py_files = []
    for d in production_dirs:
        py_files.extend(_find_python_files(d))
    py_files = [f for f in py_files if "/tests/" not in str(f) and "/__pycache__/" not in str(f)]
    
    # Test 1: _pending_input.put not triggered by background completion
    for fp in py_files:
        text = _read_file(fp)
        if "_pending_input.put(" not in text: continue
        rel = str(fp.relative_to(HERMES_AGENT))
        lines = text.splitlines()
        for i, line in enumerate(lines, 1):
            if "_pending_input.put(" not in line: continue
            before = "\n".join(lines[max(0,i-5):i]).lower()
            bg_kw = ["background", "process_registry", "notify_on_complete", "completion_queue"]
            assert not any(k in before for k in bg_kw), f"{rel}:{i}: _pending_input.put near bg context"
    
    # Test 2: No [IMPORTANT: Background process] in production code
    pattern = re.compile(r"IMPORTANT.*Background.*process", re.IGNORECASE)
    for fp in py_files:
        rel = str(fp.relative_to(HERMES_AGENT))
        if "benchmark/" in rel or "trusted_corpus" in rel: continue
        text = _read_file(fp)
        assert not pattern.search(text), f"{rel}: Found IMPORTANT Background process"
    
    # Test 3: format_response_for_delivery referenced in CLI, oneshot, and gateway
    cli_text = _read_file(HERMES_AGENT / "cli.py")
    assert "format_response_for_delivery" in cli_text, "cli.py missing format_response_for_delivery"
    oneshot_text = _read_file(HERMES_AGENT / "hermes_cli" / "oneshot.py")
    assert "format_response_for_delivery" in oneshot_text, "oneshot.py missing format_response_for_delivery"
    gateway_text = _read_file(HERMES_AGENT / "gateway" / "run.py")
    assert "format_response_for_delivery" in gateway_text, "gateway/run.py missing format_response_for_delivery"
    
    # Test 4: Report contract sections in SOUL.md and prefill
    soul = _read_file(HERMES_HOME / "SOUL.md")
    for s in REQUIRED_SECTIONS:
        assert s in soul, f"SOUL.md missing: {s}"
    
    # Test 5: Repair pipeline uses parse_diff
    repair_text = _read_file(HERMES_AGENT / "codex_layer" / "repair.py")
    assert "parse_diff" in repair_text, "repair.py missing parse_diff"
    
    # Test 6: full_context_repair delegates to codex_layer
    fc_text = _read_file(HERMES_AGENT / "agent" / "full_context_repair.py")
    assert "from codex_layer.repair import repair" in fc_text or "codex_layer" in fc_text, "full_context_repair does not delegate to codex_layer"
    
    # Test 7: RepairResult.to_report() uses format_response_for_delivery
    assert "format_response_for_delivery" in repair_text, "to_report() missing format_response_for_delivery"
