
import json, random, sys, time
from http.server import ThreadingHTTPServer, BaseHTTPRequestHandler

K = json.loads(sys.argv[1])

class Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        bagian = self.path.strip("/").split("/")
        if len(bagian) != 2 or bagian[0] != "file" or not bagian[1].isdigit():
            self.send_error(404)
            return
        i = int(bagian[1])
        rng = random.Random(K["seed"] * 7919 + i)
        jeda = rng.uniform(K["delay_ms"][0], K["delay_ms"][1]) / 1000
        ukuran = rng.randint(K["ukuran_kb"][0] * 1024, K["ukuran_kb"][1] * 1024)
        isi = rng.randbytes(ukuran)
        time.sleep(jeda)
        self.send_response(200)
        self.send_header("Content-Type", "application/octet-stream")
        self.send_header("Content-Length", str(ukuran))
        self.end_headers()
        self.wfile.write(isi)

    def log_message(self, *args):
        pass

class Server(ThreadingHTTPServer):
    daemon_threads = True
    request_queue_size = 1024

srv = Server(("127.0.0.1", 0), Handler)
print(srv.server_address[1], flush=True)
srv.serve_forever()
