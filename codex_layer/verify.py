"""Transparent verify_patch wrapper for codex_layer.

Delegates to verify_patch_standalone when available.
Falls back to a graceful IMPORT_ERROR response.
"""
from typing import Optional


def verify_via_existing(
    patch_text: str,
    test_command: str,
    parent_commit: str = "HEAD",
    source_files: Optional[list] = None,
    timeout: int = 120,
) -> dict:
    """Verify a proposed patch via the standalone verify_patch module.

    Falls back gracefully if verify_patch_standalone is not installed.
    """
    try:
        from verify_patch_standalone import verify_patch
        return verify_patch(
            patch_text=patch_text,
            test_command=test_command,
            repo_path=".",
            parent_commit=parent_commit,
            source_files=source_files,
            timeout=timeout,
        )
    except ImportError:
        return {"verdict": "IMPORT_ERROR", "detail": {"error": "verify_patch_standalone not available"}}
    except Exception as e:
        return {"verdict": "VERIFY_ERROR", "detail": {"error": str(e)[:200]}}
