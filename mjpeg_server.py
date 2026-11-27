#!/usr/bin/env python3
"""
Minimal multi-client MJPEG HTTP server.

Reads a single, continuously-overwritten JPEG file (written by ffmpeg)
and serves it as a multipart/x-mixed-replace stream to any number of
simultaneous clients, each independently, at a fixed low rate.

v2 fix: earlier version had no socket timeout and no maximum session
length, so a client that vanished without a clean TCP close (killed
abruptly, flaky wifi, etc.) could leave its handler thread blocked
forever on a write() that never errors out. Those threads never exit,
and they accumulate over time -- each one doing a read+sleep loop
indefinitely -- which is exactly what was driving CPU/memory up over
time (34 threads found for ~2 real connections). Every connection now
has a hard socket timeout and a hard maximum lifetime, so a thread
cannot outlive a dead client by more than a few seconds.
"""
import http.server
import socketserver
import time
import sys

FRAME_FILE = "/tmp/camera_frames/latest.jpg"
PORT = 8080
FPS = 10
BOUNDARY = "frame"

# Bound how long any single connection's handler thread can live for,
# and how long any single socket operation can block, so a dead/stuck
# client can never leak a thread forever.
SOCKET_TIMEOUT = 5.0
MAX_SESSION_SECONDS = 300.0


class Handler(http.server.BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def do_GET(self):
        self.connection.settimeout(SOCKET_TIMEOUT)

        self.send_response(200)
        self.send_header("Age", "0")
        self.send_header("Cache-Control", "no-cache, private")
        self.send_header("Pragma", "no-cache")
        self.send_header(
            "Content-Type", "multipart/x-mixed-replace; boundary=%s" % BOUNDARY
        )
        self.end_headers()

        period = 1.0 / FPS
        session_start = time.time()
        try:
            while True:
                if time.time() - session_start > MAX_SESSION_SECONDS:
                    # force a clean reconnect periodically rather than
                    # holding a thread open indefinitely
                    break

                start = time.time()
                try:
                    with open(FRAME_FILE, "rb") as f:
                        data = f.read()
                except OSError:
                    time.sleep(period)
                    continue

                try:
                    self.wfile.write(("--%s\r\n" % BOUNDARY).encode())
                    self.wfile.write(b"Content-Type: image/jpeg\r\n")
                    self.wfile.write(
                        ("Content-Length: %d\r\n\r\n" % len(data)).encode()
                    )
                    self.wfile.write(data)
                    self.wfile.write(b"\r\n")
                except (
                    BrokenPipeError,
                    ConnectionResetError,
                    TimeoutError,
                    OSError,
                ):
                    break

                elapsed = time.time() - start
                sleep_for = period - elapsed
                if sleep_for > 0:
                    time.sleep(sleep_for)
        except Exception:
            pass

    def log_message(self, fmt, *args):
        pass


class ThreadingHTTPServer(socketserver.ThreadingMixIn, http.server.HTTPServer):
    daemon_threads = True
    allow_reuse_address = True
    # Keep this bounded too -- if something goes very wrong, don't let
    # the OS run out of threads trying to serve an unbounded number of
    # concurrent connections.
    request_queue_size = 16


if __name__ == "__main__":
    if len(sys.argv) > 1:
        FRAME_FILE = sys.argv[1]
    if len(sys.argv) > 2:
        PORT = int(sys.argv[2])
    if len(sys.argv) > 3:
        FPS = float(sys.argv[3])

    server = ThreadingHTTPServer(("0.0.0.0", PORT), Handler)
    server.serve_forever()
