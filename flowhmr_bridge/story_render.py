"""Render only the saved character with the installed FlowHMR WebView2 runtime."""
from pathlib import Path
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
import json
import secrets
import sys
import threading
import tempfile
import time
import os
import webview

base = Path(__file__).resolve().parent
sys.path.insert(0,str(base))
from story_motion import prepare


def run(root,job,folder):
    prepare(root,job,folder)
    token = "/" + secrets.token_hex(20) + "/"
    static = (root/"tools/web/static").resolve()
    config = json.loads((folder/"source.json").read_text(encoding="utf-8"))
    from urllib.request import url2pathname
    from urllib.parse import urlparse
    paths = {"motion.bin":folder/"motion.bin","index.html":folder/"index.html"}
    for i,item in enumerate(config["files"]):
        name = f"asset{i}"
        paths[name] = Path(url2pathname(urlparse(item[1]).path))
        item[1] = name
    html = (base/"story_view.html").read_text(encoding="utf-8")
    html = html.replace("@STATIC@","./static").replace("@CONFIG@",json.dumps(config).replace("<","\\u003c"))
    (folder/"index.html").write_text(html,encoding="utf-8")

    class Handler(SimpleHTTPRequestHandler):
        def log_message(self,*args):
            pass

        def translate_path(self,path):
            if path.startswith(token):
                key = path[len(token):]
                if key in paths:
                    return str(paths[key])
                if key.startswith("static/") and key.endswith(".js"):
                    file = (static/key[7:]).resolve()
                    if static in file.parents and file.is_file():
                        return str(file)
            return str(folder/"missing")

        def guess_type(self,path):
            return "application/javascript" if path.endswith(".js") else super().guess_type(path)

    server = ThreadingHTTPServer(("127.0.0.1",0),Handler)
    threading.Thread(target=server.serve_forever,daemon=True).start()
    url = f"http://127.0.0.1:{server.server_port}{token}index.html"
    window = webview.create_window("FlowHMR preview",url,hidden=True,width=420,height=420)

    def worker():
        try:
            for _ in range(300):
                status = window.evaluate_js("window.poseStatus || ''")
                if status:
                    break
                time.sleep(.1)
            if status != "ready":
                raise ValueError(status or "Renderer timeout")
            for line in sys.stdin:
                request = json.loads(line)
                frame, settings, *photo = request if isinstance(request,list) else (request,{})
                frame = str(frame) if photo else int(frame)
                options = json.dumps(settings, allow_nan=False)
                if photo:
                    args = json.dumps(photo[0], allow_nan=False)
                    data = window.evaluate_js(f"window.drawPhoto({args},{options})")
                else:
                    data = window.evaluate_js(f"window.drawPose({frame},{options})")
                if not data:
                    raise ValueError("Empty character render")
                print(frame,data,flush=True)
        except Exception as exc:
            print(str(exc)[:600],file=sys.stderr,flush=True)
        finally:
            window.destroy()
    webview.start(worker,gui="edgechromium",private_mode=True,storage_path=str(folder/"profile"))
    server.shutdown()


if __name__ == "__main__":
    with tempfile.TemporaryDirectory(prefix="hmr_sheet_",ignore_cleanup_errors=True) as folder:
        run(Path(sys.argv[1]),sys.argv[2],Path(folder))
