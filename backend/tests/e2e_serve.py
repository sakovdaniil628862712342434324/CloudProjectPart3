import json
import os
import sys
import threading
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

HERE = Path(__file__).resolve().parent
BACKEND = HERE.parent
ROOT = BACKEND.parent
sys.path.insert(0, str(BACKEND))
sys.path.insert(0, str(HERE))

HOST = "127.0.0.1"
API_PORT = 7071
WEB_PORT = 4280
API = f"http://{HOST}:{API_PORT}/api"

import dev_server
from fakeblob import FakeBlobServiceClient, FakeStore
from test_users import FakeContainer

import cache
import pipeline
import users

store = FakeStore()
store.put_source((ROOT / "data" / "All_Diets.csv").read_bytes())
pipeline.BlobServiceClient.from_connection_string = staticmethod(lambda *a, **k: FakeBlobServiceClient(store))
cache.BlobServiceClient.from_connection_string = staticmethod(lambda *a, **k: FakeBlobServiceClient(store))
users._container = FakeContainer()
os.environ["DIETS_STORAGE_CONNECTION"] = "AccountName=e2edev;AccountKey=x"
os.environ["OAUTH_REDIRECT_BASE"] = API
os.environ["DASHBOARD_URL"] = f"http://{HOST}:{WEB_PORT}"
cache.reset()

dev_server.load_settings = lambda: None


class ApiHandler(dev_server.Handler):
	def _dispatch(self, method):
		parts = urlsplit(self.path)
		if parts.path == "/__upload":  # simulate a blob change: put a repo CSV as the new source, fire the trigger
			name = parse_qs(parts.query).get("file", ["All_Diets.csv"])[0]
			path = ROOT / "data" / name
			if not path.is_file() or path.parent != ROOT / "data":
				return self._send(404, json.dumps({"error": "no such data file"}).encode())
			store.put_source(path.read_bytes())
			manifest = pipeline.rebuild(log=lambda m: print("trigger:", m))
			return self._send(200, json.dumps({"version": manifest["version"], "cleanRows": manifest["cleanRows"], "builtAt": manifest["builtAt"]}).encode())
		super()._dispatch(method)


dev_server.Handler.routes = dev_server.build_routes()
api_server = ThreadingHTTPServer(("0.0.0.0", API_PORT), ApiHandler)

frontend = ROOT / "frontend"


class WebHandler(SimpleHTTPRequestHandler):
	def __init__(self, *a, **k):
		super().__init__(*a, directory=str(frontend), **k)

	def do_GET(self):
		if self.path.split("?")[0] == "/js/config.js":
			payload = f'window.APP_CONFIG = {{ apiBaseUrl: "{API}" }};'.encode()
			self.send_response(200)
			self.send_header("Content-Type", "application/javascript")
			self.send_header("Content-Length", str(len(payload)))
			self.end_headers()
			self.wfile.write(payload)
			return
		super().do_GET()

	def log_message(self, *a):
		pass


web_server = ThreadingHTTPServer(("0.0.0.0", WEB_PORT), WebHandler)
print(f"API {API}  dashboard http://{HOST}:{WEB_PORT}  (local doubles; /__upload?file=All_Diets_v2.csv fires the trigger)")
threading.Thread(target=web_server.serve_forever, daemon=True).start()
api_server.serve_forever()
