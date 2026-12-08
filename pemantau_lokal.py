
import json, os, sys, threading, time
import psutil

target = psutil.Process(int(sys.argv[1]))
diri = os.getpid()


def baca_ctx(p):
    c = p.num_ctx_switches()
    return c.voluntary, c.involuntary


def sampel(st):
    t = time.perf_counter() - st["t0"]
    st["cpu"].append([t, psutil.cpu_percent(percpu=True)])
    rss = 0
    try:
        procs = [target] + target.children(recursive=True)
    except psutil.Error:
        procs = [target]
    for p in procs:
        if p.pid in st["kecuali"]:
            continue
        try:
            rss += p.memory_info().rss
            st["ctx"][p.pid] = baca_ctx(p)
        except psutil.Error:
            pass
    st["rss"] = max(st["rss"], rss)


st = None
for baris in sys.stdin:
    perintah = baris.split()
    if perintah[0] == "mulai":
        interval = float(perintah[1])
        st = {"cpu": [], "rss": 0, "ctx": {}, "ctx0": {},
              "kecuali": {diri, int(perintah[2])}, "henti": threading.Event()}
        try:
            st["ctx0"][target.pid] = baca_ctx(target)
        except psutil.Error:
            pass
        psutil.cpu_percent(percpu=True)
        st["t0"] = time.perf_counter()

        def loop(st=st, interval=interval):
            while not st["henti"].wait(interval):
                sampel(st)

        st["th"] = threading.Thread(target=loop, daemon=True)
        st["th"].start()
        print("ok", flush=True)
    elif perintah[0] == "henti":
        st["henti"].set()
        st["th"].join()
        sampel(st)
        vol = nonvol = 0
        for pid, (v, n) in st["ctx"].items():
            v0, n0 = st["ctx0"].get(pid, (0, 0))
            vol += max(0, v - v0)
            nonvol += max(0, n - n0)
        print(json.dumps({"cpu": st["cpu"], "rss": st["rss"], "ctx": [vol, nonvol]}), flush=True)
