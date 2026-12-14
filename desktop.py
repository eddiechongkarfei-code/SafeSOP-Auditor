"""Open SafeSOP Auditor in its own window instead of a web browser.

    pip install pywebview
    python desktop.py

Uses the same model, API key settings and interface as app.py. Close the window to quit.
"""

import argparse
import faulthandler
import socket
import sys
import threading
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent
LOG = ROOT / "safesop.log"


def _log_to_file_without_console():
    """pythonw.exe (used by SafeSOP.exe) has no console: sys.stdout and sys.stderr are None, so errors would vanish.
    Send them, and a trace of any hard crash, to safesop.log next to this file."""
    if sys.stdout is not None and sys.stderr is not None:
        return None
    try:
        if LOG.exists() and LOG.stat().st_size > 2_000_000:
            LOG.replace(LOG.with_suffix(".old.log"))
        log = open(LOG, "a", encoding="utf-8", buffering=1)
    except OSError:
        return None
    sys.stdout = sys.stdout or log
    sys.stderr = sys.stderr or log
    faulthandler.enable(log)
    print(f"\n==== SafeSOP started {time.strftime('%Y-%m-%d %H:%M:%S')} (Python {sys.version.split()[0]}) ====", flush=True)
    return log


_log_to_file_without_console()

import webview  # noqa: E402  (after the log is set up, so an import error is logged too)

LOADING = """<!doctype html><html><head><meta charset="utf-8"><style>
  body { margin: 0; height: 100vh; display: grid; place-items: center; background: #0d2b27; color: #e4eee8;
         font: 15px system-ui, "Segoe UI", sans-serif; }
  .box { text-align: center; }
  .spin { width: 28px; height: 28px; border-radius: 50%; border: 3px solid #2f5b53; border-top-color: #4fc48f;
          margin: 0 auto 16px; animation: s .8s linear infinite; }
  @keyframes s { to { transform: rotate(360deg); } }
  b { display: block; font-size: 18px; margin-bottom: 4px; }
  span { color: #9db6ac; }
</style></head><body><div class="box"><div class="spin"></div><b>SafeSOP Auditor</b><span>Loading the model…</span></div></body></html>"""

ERROR = """<!doctype html><html><head><meta charset="utf-8"><style>
  body {{ margin: 0; height: 100vh; display: grid; place-items: center; background: #f2f5f3; color: #14201c;
         font: 15px system-ui, "Segoe UI", sans-serif; }}
  .box {{ max-width: 560px; background: #fff; border: 1px solid #efc0bb; border-radius: 12px; padding: 22px 24px; }}
  b {{ display: block; color: #b3261e; font-size: 17px; margin-bottom: 6px; }}
  code {{ display: block; white-space: pre-wrap; background: #fbe9e7; border-radius: 8px; padding: 10px 12px; margin-top: 12px; font-size: 13px; }}
</style></head><body><div class="box"><b>SafeSOP Auditor could not start</b>{message}<code>{detail}</code></div></body></html>"""


def free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def wait_for(port, timeout=30):
    end = time.time() + timeout
    while time.time() < end:
        try:
            with socket.create_connection(("127.0.0.1", port), timeout=0.5):
                return True
        except OSError:
            time.sleep(0.2)
    return False


def start_server(window, weights, base_model):
    try:
        from app import create_app  # imports torch, so load it after the window is showing
        app = create_app(weights, base_model) if base_model else create_app(weights)
    except Exception as e:
        import traceback
        traceback.print_exc()
        window.load_html(ERROR.format(message="The model or its packages failed to load. The detail below says what is missing. "
                                              "模型或依赖加载失败，原因见下方。", detail=f"{type(e).__name__}: {e}"))
        return
    port = free_port()
    def serve():
        try:
            app.run(host="127.0.0.1", port=port, threaded=False, use_reloader=False)
        except BaseException:
            import traceback
            print("The local server stopped:", flush=True)
            traceback.print_exc()
            raise

    threading.Thread(target=serve, daemon=True).start()
    if wait_for(port):
        # replace the loading page instead of adding to the history, so the mouse "back" button or Alt+Left cannot
        # return to the static "Loading the model…" page (FIX-06)
        try:
            window.evaluate_js(f"window.location.replace('http://127.0.0.1:{port}/')")
        except Exception:
            window.load_url(f"http://127.0.0.1:{port}/")
    else:
        window.load_html(ERROR.format(message="The local server did not start.", detail=f"Port {port} did not respond."))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--weights", type=Path, default=ROOT / "safesop_ner" / "safesop_ner_head.safetensors")
    parser.add_argument("--base-model", default=None)
    args = parser.parse_args()
    if not args.weights.is_file():
        parser.error(f"Model weights not found: {args.weights}")

    webview.settings["ALLOW_DOWNLOADS"] = True
    window = webview.create_window("SafeSOP Auditor", html=LOADING, width=1400, height=900,
                                   min_size=(900, 620), text_select=True)
    webview.start(start_server, (window, args.weights, args.base_model))


if __name__ == "__main__":
    main()
