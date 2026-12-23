"""
A small in-memory imitation of the UniFi Network Integration API (DNS policies only), plus
the older API's client list, used by the test suite. As on a real console, DNS records set
on clients are missing from the DNS policies. Its behaviour can be switched to simulate failures.

Run standalone for manual testing:
    python3 tests/mock_unifi.py 8765        # API key: testkey
"""

import json
import sys
import threading
import time
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

SITE_ID = "88f7af54-98f8-306a-a1c7-c9349722b1f6"
API_KEY = "testkey-0123456789abcdef"
BASE = "/proxy/network/integration/v1"
CLIENTS_PATH = "/proxy/network/api/s/default/rest/user"


class MockUniFi:
    def __init__(self):
        self.store = {}
        self.clients = []            # client devices, as the older API returns them
        self.clients_status = 200    # anything else: the client list fails with this status
        self.key = API_KEY
        self.no_dns = False          # 404 on the DNS endpoint (old Network version)
        self.html = False            # answer with an HTML login page
        self.fail_domains = set()    # POST/PUT for these domains -> 400
        self.flaky = 0               # this many 503s before answering normally
        self.slow = 0.0              # seconds to sleep before answering
        self.drop_writes_after = None  # close the connection on writes after N successful writes
        self.writes = 0
        self.requests = []
        self.lock = threading.Lock()

    def add(self, rtype, domain, enabled=True, **fields):
        i = str(uuid.uuid4())
        self.store[i] = dict(id=i, type=rtype, enabled=enabled, domain=domain, **fields)
        return i

    def add_client(self, name, dns="", ip="", enabled=True, **fields):
        c = {"_id": uuid.uuid4().hex[:24], "mac": "02:00:00:00:00:%02x" % len(self.clients), "name": name,
             "use_fixedip": bool(ip), "local_dns_record": dns, "local_dns_record_enabled": enabled}
        if ip:
            c["fixed_ip"] = ip
        c.update(fields)
        self.clients.append(c)
        return c

    def by_domain(self, domain):
        return [p for p in self.store.values() if p["domain"] == domain]

    def serve(self, port=0, ssl_context=None):
        mock = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def send(self, code, obj=None, ctype="application/json"):
                body = (json.dumps(obj) if ctype == "application/json" and obj is not None
                        else (obj or "")).encode()
                self.send_response(code)
                self.send_header("Content-Type", ctype)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def error(self, code, msg):
                self.send(code, {"statusCode": code, "statusName": "ERROR", "message": msg})

            def pre(self):
                mock.requests.append((self.command, self.path))
                if mock.slow:
                    time.sleep(mock.slow)
                if mock.html:
                    self.send(200, "<html><body>Login</body></html>", "text/html")
                    return False
                with mock.lock:
                    if mock.flaky > 0:
                        mock.flaky -= 1
                        self.error(503, "Service Unavailable")
                        return False
                if self.headers.get("X-API-KEY") != mock.key:
                    self.error(401, "Unauthorized")
                    return False
                return True

            def body(self):
                n = int(self.headers.get("Content-Length", 0))
                return json.loads(self.rfile.read(n) or b"{}")

            def write_guard(self):
                if mock.drop_writes_after is not None and mock.writes >= mock.drop_writes_after:
                    self.close_connection = True
                    self.connection.shutdown(2)
                    return False
                return True

            def do_GET(self):
                if not self.pre():
                    return
                u = urlparse(self.path)
                q = parse_qs(u.query)
                off, lim = int(q.get("offset", [0])[0]), min(int(q.get("limit", [25])[0]), 200)
                if u.path == BASE + "/sites":
                    data = [{"id": SITE_ID, "internalReference": "default", "name": "Default"}]
                elif u.path == f"{BASE}/sites/{SITE_ID}/dns/policies" and not mock.no_dns:
                    data = list(mock.store.values())
                elif u.path == CLIENTS_PATH:
                    if mock.clients_status != 200:
                        return self.send(mock.clients_status, {"meta": {"rc": "error", "msg": "api.err.NoPermission"}})
                    return self.send(200, {"meta": {"rc": "ok"}, "data": mock.clients})
                else:
                    return self.error(404, "Not Found")
                page = data[off:off + lim]
                self.send(200, {"offset": off, "limit": lim, "count": len(page),
                                "totalCount": len(data), "data": page})

            def do_POST(self):
                if not self.pre():
                    return
                if urlparse(self.path).path != f"{BASE}/sites/{SITE_ID}/dns/policies":
                    return self.error(404, "Not Found")
                if not self.write_guard():
                    return
                b = self.body()
                if b.get("domain") in mock.fail_domains:
                    return self.error(400, "'domain' is invalid")
                for p in mock.by_domain(b["domain"]):
                    if (p["type"] == "CNAME_RECORD") != (b["type"] == "CNAME_RECORD"):
                        return self.error(409, "A CNAME record cannot coexist with other records")
                i = str(uuid.uuid4())
                b["id"] = i
                mock.store[i] = b
                mock.writes += 1
                self.send(201, b)

            def do_PUT(self):
                if not self.pre():
                    return
                if not self.write_guard():
                    return
                i = self.path.rsplit("/", 1)[-1]
                if i not in mock.store:
                    return self.error(404, "Not Found")
                b = self.body()
                if b.get("domain") in mock.fail_domains:
                    return self.error(400, "'domain' is invalid")
                b["id"] = i
                mock.store[i] = b
                mock.writes += 1
                self.send(200, b)

            def do_DELETE(self):
                if not self.pre():
                    return
                i = self.path.rsplit("/", 1)[-1]
                if mock.store.pop(i, None) is None:
                    return self.error(404, "Not Found")
                self.send(200, None)

        class Server(ThreadingHTTPServer):
            daemon_threads = True

            def handle_error(self, request, client_address):
                pass  # clients that time out or hang up on purpose are expected in tests

        self.httpd = Server(("127.0.0.1", port), Handler)
        if ssl_context:
            self.httpd.socket = ssl_context.wrap_socket(self.httpd.socket, server_side=True)
        self.port = self.httpd.server_address[1]
        self.thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)
        self.thread.start()
        scheme = "https" if ssl_context else "http"
        self.url = f"{scheme}://127.0.0.1:{self.port}"
        return self

    def stop(self):
        self.httpd.shutdown()
        self.httpd.server_close()


if __name__ == "__main__":
    m = MockUniFi()
    m.add("A_RECORD", "nas.home.lan", ipv4Address="192.168.1.10", ttlSeconds=300)
    m.add_client("Office camera", "camera.home.lan", "192.168.1.70")
    m.serve(int(sys.argv[1]) if len(sys.argv) > 1 else 8765)
    print(f"Mock UniFi API on {m.url}  (API key: {API_KEY})")
    m.thread.join()
