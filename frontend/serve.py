from http.server import ThreadingHTTPServer, SimpleHTTPRequestHandler
from pathlib import Path
import os
os.chdir(Path(__file__).parent)


class FrontendHandler(SimpleHTTPRequestHandler):
    """Serve the local demo without letting stale frontend bundles survive edits."""

    def end_headers(self):
        self.send_header("Cache-Control", "no-store, no-cache, must-revalidate, max-age=0")
        self.send_header("Pragma", "no-cache")
        self.send_header("Expires", "0")
        super().end_headers()


ThreadingHTTPServer(('0.0.0.0',5166),FrontendHandler).serve_forever()
