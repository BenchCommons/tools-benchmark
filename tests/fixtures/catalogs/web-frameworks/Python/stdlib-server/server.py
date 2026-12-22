"""Fixture web implementation: json and plaintext on port 8080 (stdlib only)."""
import os
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

WRONG = os.environ.get("SERVER_MODE") == "wrong"


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_GET(self):
        if self.path == "/json":
            body = b'{"message": "Hello, Moon!"}' if WRONG else b'{"message": "Hello, World!"}'
            ctype = "application/json"
        elif self.path == "/plaintext":
            body, ctype = b"Hello, World!", "text/plain"
        else:
            self.send_error(404)
            return
        self.send_response(200)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


ThreadingHTTPServer(("0.0.0.0", 8080), Handler).serve_forever()
