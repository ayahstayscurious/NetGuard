"""Tiny web server run inside the WEB namespace by the real backend.

usage: python3 _webserver.py <bind-ip> <port> <ok|503>
"""
import sys
from http.server import BaseHTTPRequestHandler, HTTPServer


def main():
    ip, port, mode = sys.argv[1], int(sys.argv[2]), sys.argv[3]

    class H(BaseHTTPRequestHandler):
        def _answer(self, body=True):
            code = 200 if mode == "ok" else 503
            text = b"SQU portal: OK\n" if code == 200 else b"Service Unavailable\n"
            self.send_response(code)
            self.send_header("Content-Type", "text/plain")
            self.send_header("Content-Length", str(len(text)))
            self.end_headers()
            if body:
                self.wfile.write(text)

        def do_GET(self):
            self._answer()

        def do_HEAD(self):
            self._answer(body=False)

        def log_message(self, *a):
            pass

    HTTPServer((ip, port), H).serve_forever()


if __name__ == "__main__":
    main()
