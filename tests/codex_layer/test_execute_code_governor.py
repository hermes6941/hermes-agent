"""Tests for Execute Code Governor."""

from __future__ import annotations

from codex_layer.execute_code_governor import (
    classify_execute_code,
    guard_execute_code,
    has_source_write_pattern,
    extract_target_files,
    has_high_risk_target,
)


class TestClassifyExecuteCode:
    def test_read_only(self):
        result = classify_execute_code("print('hello')")
        assert not result["has_write_pattern"]
        assert not result["verdict_required"]

    def test_tmp_write_allowed(self):
        result = classify_execute_code("with open('/tmp/test.txt', 'w') as f: f.write('x')")
        assert result["has_write_pattern"]
        assert not result["verdict_required"]

    def test_high_risk_write_detected(self):
        result = classify_execute_code("with open('model_tools.py', 'w') as f: f.write('x')")
        assert result["has_write_pattern"]
        assert result["has_high_risk_target"]
        assert result["verdict_required"]

    def test_pathlib_high_risk(self):
        result = classify_execute_code("Path('codex_layer/runtime_contract.py').write_text('x')")
        assert result["has_write_pattern"]
        assert result["has_high_risk_target"]

    def test_subprocess_write(self):
        result = classify_execute_code(
            "import subprocess\nsubprocess.run(['python3', '-c', 'open(\"test.py\",\"w\")'])"
        )
        assert result["has_write_pattern"]
        assert len(result["target_files"]) > 0

    def test_codex_layer_high_risk(self):
        result = classify_execute_code(
            "with open('codex_layer/codex_reviewer.py', 'w') as f: f.write('x')"
        )
        assert result["has_high_risk_target"]
        assert result["verdict_required"]

    def test_agent_dir_high_risk(self):
        result = classify_execute_code(
            "with open('agent/conversation_loop.py', 'w') as f: f.write('x')"
        )
        assert result["has_high_risk_target"]

    def test_test_file_not_high_risk(self):
        result = classify_execute_code(
            "with open('tests/test_foo.py', 'w') as f: f.write('x')"
        )
        assert not result["has_high_risk_target"]


class TestHasSourceWritePattern:
    def test_open_write(self):
        assert has_source_write_pattern("open('x.py', 'w')")

    def test_path_write_text(self):
        assert has_source_write_pattern("Path('x.py').write_text()")

    def test_path_write_bytes(self):
        assert has_source_write_pattern("Path('x.py').write_bytes()")

    def test_write_file_tool(self):
        assert has_source_write_pattern("write_file_tool(path='x.py')")

    def test_print_no_write(self):
        assert not has_source_write_pattern("print('hello')")

    def test_math_no_write(self):
        assert not has_source_write_pattern("result = 2 + 2")

    def test_subprocess_python(self):
        assert has_source_write_pattern("subprocess.run(['python3', '-c', 'code'])")

    def test_shell_redirect(self):
        assert has_source_write_pattern("> test.py")

    def test_sed_inplace(self):
        assert has_source_write_pattern("sed -i 's/x/y/g'")


class TestGuardExecuteCode:
    def test_read_only_allowed(self):
        guard = guard_execute_code("print('hello')")
        assert guard["allowed"]
        assert "READ_ONLY" in guard["status"]

    def test_tmp_write_allowed(self):
        guard = guard_execute_code("with open('/tmp/x.txt', 'w') as f: f.write('x')")
        assert guard["allowed"]

    def test_high_risk_blocked_without_verdict(self):
        guard = guard_execute_code("with open('model_tools.py', 'w') as f: f.write('x')")
        assert not guard["allowed"]
        assert "BLOCKED" in guard["status"]


class TestExtractTargetFiles:
    def test_extract_simple(self):
        targets = extract_target_files("open('model_tools.py', 'w')")
        assert "model_tools.py" in targets

    def test_extract_path(self):
        targets = extract_target_files("Path('codex_layer/runtime_contract.py').write_text('')")
        assert "codex_layer/runtime_contract.py" in targets
