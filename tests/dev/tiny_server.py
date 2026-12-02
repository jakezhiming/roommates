"""A minimal HTTP server for the dev-server tests, run as a script (never imported).

    python tiny_server.py PORT

Stock `python -m http.server` calls socket.getfqdn() on the bind address before it listens,
and on some macOS hosts that reverse lookup blocks for tens of seconds, so the port isn't
open in time. This one binds and listens straight away. Requests are logged to stderr.
"""

import http.server
import socketserver
import sys


class Server(http.server.ThreadingHTTPServer):
    def server_bind(self) -> None:
        socketserver.TCPServer.server_bind(self)  # skip HTTPServer's getfqdn()
        self.server_name = "localhost"
        self.server_port = self.server_address[1]


if __name__ == "__main__":
    Server(("127.0.0.1", int(sys.argv[1])), http.server.SimpleHTTPRequestHandler).serve_forever()
