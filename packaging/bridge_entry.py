"""Single packaged prismxxt Python runtime: versioned JSONL IPC for the Tauri shell.

The sidecar serves the Xuexitong platform only. Everything the GUI runs goes through
this one process, so no second interpreter or external worker executable is needed.
"""
from __future__ import annotations

import sys


def _prepare_jsonl_stdout():
    """Preserve the protocol pipe and redirect incidental process output to stderr.

    This is done before importing platform adapters so import-time diagnostics
    from third-party packages cannot corrupt the first JSONL response.
    """
    import os

    stdout = sys.stdout
    stderr = sys.stderr
    if stdout is None or stderr is None:
        raise RuntimeError("JSONL stdout/stderr is unavailable")
    protocol_fd = os.dup(stdout.fileno())
    protocol_output = os.fdopen(
        protocol_fd, "w", encoding="utf-8", buffering=1
    )
    try:
        os.dup2(stderr.fileno(), stdout.fileno())
    except Exception:
        protocol_output.close()
        raise
    sys.stdout = stderr
    return protocol_output


def main() -> int:
    if len(sys.argv) > 1:
        mode = sys.argv[1]
        if mode == "--xuexitong-env-check" and len(sys.argv) == 2:
            from studyflow.services.runtime_check import check_xuexitong_runtime
            result = check_xuexitong_runtime()
            print("[XUEXITONG_RUNTIME_OK]" if result == 0 else "[XUEXITONG_RUNTIME_MISSING]")
            return result
        if mode == "--check-hidden-login-renderer" and len(sys.argv) == 2:
            from studyflow.platforms.xuexitong.browser import cdp, login_browser

            try:
                browser = login_browser.start()
                try:
                    targets = cdp.page_targets(browser.port)
                    pages = [page for page in targets if page.url == "about:blank"]
                    print("[HIDDEN_LOGIN_TARGETS]", len(targets), len(pages), flush=True)
                    if len(pages) != 1:
                        return 1
                    with cdp.Connection(pages[0].websocket_url, timeout=4.0) as connection:
                        response = connection.call("Runtime.evaluate", {"expression": "6 * 7"})
                    return 0 if (response.get("result") or {}).get("value") == 42 else 1
                finally:
                    browser.close()
            except cdp.CDPError as exc:
                print("[HIDDEN_LOGIN_ERROR]", exc.code, flush=True)
                return 1
        return 2

    protocol_output = _prepare_jsonl_stdout()
    try:
        from studyflow.services.bridge import main as bridge_main
        return bridge_main(protocol_output)
    finally:
        try:
            protocol_output.flush()
        finally:
            protocol_output.close()


if __name__ == "__main__":
    raise SystemExit(main())
