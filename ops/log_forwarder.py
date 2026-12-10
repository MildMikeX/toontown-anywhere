"""Forward server errors to a Discord webhook as an hourly text file, with enough context to fix them.

Watches the game server's log files (read-only) and, every DIGEST seconds, posts one text file listing every distinct
problem found since the last one: Python tracebacks, lines logged at (error) / (critical), and Python errors reported by
browsers (client.log). The same error is listed once with a count, when it was first and last seen, how many different
players hit it, and a few examples. Each example carries the log lines just before it, the toons named in it (with their
names), and for browser errors the account name and device the browser reported. Player IP addresses are removed and
raw logs are never sent.

The webhook address is read from /cfg/log_webhook (one line). It is a secret and is not in this repository.
Toon names are read from the toon database, mounted read-only at /toons.

    python3 log_forwarder.py            (run in the ot-logs container, see docs/OPERATIONS.md)
"""
import collections
import json
import os
import re
import time
import urllib.request

LOGS = "/logs"
TOONS = "/toons"
WEBHOOK_FILE = "/cfg/log_webhook"
FILES = ("ai1.log", "ai2.log", "ai3.log", "ud.log", "astron.log", "auth.log", "chat-filter.log", "client.log")
DIGEST = 3600                  # seconds between digests
EXAMPLES = 3                   # examples kept per problem
CONTEXT = 8                    # server log lines kept from before each problem
MAX_BODY = 3500                # characters kept per example
MAX_FILE = 7 * 1024 * 1024     # stay under Discord's upload limit
IP4 = re.compile(r"\b\d{1,3}(?:\.\d{1,3}){3}\b")
IP6 = re.compile(r"\b(?:[0-9a-fA-F]{1,4}:){3,7}[0-9a-fA-F]{1,4}\b")
NUM = re.compile(r"\d+")
TOON_ID = re.compile(r"\b(1000\d{5})\b")
LEVEL = re.compile(r"\((error|critical)\)")
CLIENT = re.compile(r"^(\d{4}-\d\d-\d\d \d\d:\d\d:\d\d) (\S+) (PY|JS)\| (.*)$")     # time, player address, kind, text
NAME = re.compile(r'setName: \("?([^")]*)')


def scrub(text):
    return IP6.sub("[ip]", IP4.sub("[ip]", text))


_names = {}


def toon_name(toon_id):
    if toon_id not in _names:
        try:
            m = NAME.search(open(os.path.join(TOONS, "%s.yaml" % toon_id), errors="replace").read(4000))
            _names[toon_id] = m.group(1) if m else "?"
        except OSError:
            _names[toon_id] = "?"
    return _names[toon_id]


def toons_in(text):
    ids = []
    for m in TOON_ID.finditer(text):
        if m.group(1) not in ids:
            ids.append(m.group(1))
    return ["%s (%s)" % (i, toon_name(i)) for i in ids[:6]]


def device(ua):
    """A short device description from a browser's user-agent line (it holds no address)."""
    m = re.search(r"\(([^)]*)\)", ua)
    inner = m.group(1) if m else ""
    parts = [p.strip() for p in inner.split(";")]
    if "iPhone" in inner or "iPad" in inner:
        os_ = next((p for p in parts if "OS" in p), "iOS")
        what = "iOS (" + os_.replace("CPU ", "").replace(" like Mac OS X", "") + ")"
    elif "Android" in inner:
        what = "Android (" + ", ".join(p for p in parts[1:3] if p and not p.startswith("wv")) + ")"
    elif "Windows" in inner:
        what = "Windows"
    elif "Mac OS" in inner:
        what = "Mac"
    else:
        what = inner[:30] or "unknown"
    browser = ("TTAWebWrap" if "TTAWebWrap" in ua else "Chrome" if "Chrome" in ua else "Safari" if "Safari" in ua
               else "Firefox" if "Firefox" in ua else "")
    size = re.search(r"\b(\d{3,4}x\d{3,4})\b", ua)
    return "%s %s %s" % (what, browser, size.group(1) if size else "")


class Tail:
    def __init__(self, name):
        self.path = os.path.join(LOGS, name)
        self.name = name[:-4]
        self.pos = None
        self.ino = None
        self.trace = None                                   # lines of a server traceback being read
        self.before = []                                    # the lines before that traceback
        self.recent = collections.deque(maxlen=CONTEXT)     # the lines before the current one
        self.who = {}                                       # client.log: address -> account name
        self.ua = {}                                        # client.log: address -> device
        self.block = {}                                     # client.log: address -> python lines of a traceback being read

    def lines(self):
        try:
            st = os.stat(self.path)
        except OSError:
            return []
        if self.pos is None or st.st_ino != self.ino or st.st_size < self.pos:
            # first look (start at the end: no old errors) or the file was rotated (start at the top)
            self.pos = st.st_size if self.pos is None else 0
            self.ino = st.st_ino
        with open(self.path, "rb") as f:
            f.seek(self.pos)
            data = f.read(4 * 1024 * 1024)
        end = data.rfind(b"\n")
        if end < 0:
            return []
        self.pos += end + 1
        return [raw.decode("utf-8", "replace").rstrip("\r") for raw in data[:end].split(b"\n")]

    def problems(self):
        """Yield (source, text, details) for each problem in the new lines; details is a dict of context."""
        for line in self.lines():
            if self.name == "client":
                yield from self.client_line(line)
                continue
            if self.trace is not None:
                if line.startswith((" ", "\t")):
                    self.trace.append(line)
                    continue
                self.trace.append(line)                     # the exception line ends the block
                block = self.trace
                self.trace = None
                yield self.name, "\n".join(block[-16:]), {"context": self.before, "toons": toons_in("\n".join(self.before + block))}
                continue
            if line.startswith("Traceback (most recent call last)"):
                self.trace = [line]
                self.before = list(self.recent)
            elif LEVEL.search(line):
                ctx = list(self.recent)
                yield self.name, line, {"context": ctx, "toons": toons_in("\n".join(ctx + [line]))}
            self.recent.append(line)
        if self.name == "client":
            yield from self.flush_client(None)

    def client_line(self, line):
        m = CLIENT.match(line)
        if not m:
            return
        stamp, addr, kind, text = m.groups()
        if kind == "JS":
            if text.startswith("session user:"):
                self.who[addr] = text.split(":", 1)[1].split(" route")[0].strip()
            elif text.startswith("session: "):
                self.ua[addr] = device(text[9:])
            yield from self.flush_client(addr)              # a browser line ends that browser's traceback
            return
        if "webnet:" in text:
            return
        if text.startswith("Traceback") and self.block.get(addr):
            yield from self.flush_client(addr)
        self.block.setdefault(addr, []).append(text)

    def flush_client(self, addr):
        for a in ([addr] if addr is not None else list(self.block)):
            block = self.block.pop(a, None)
            if not block or not re.search(r"Error|Exception|Traceback", "\n".join(block)):
                continue
            exc = [l for l in block if re.search(r"(Error|Exception)\b", l) and not l.startswith(" ")]
            key_line = (exc[-1] if exc else block[-1]).strip()
            yield "client", "\n".join(block[-16:]), {"key": key_line, "user": self.who.get(a, "unknown"),
                                                      "device": self.ua.get(a, "unknown"), "who": a}


class Problem:
    def __init__(self, now):
        self.count = 0
        self.first = self.last = now
        self.examples = []
        self.players = set()                                # browser addresses, only ever counted, never shown
        self.accounts = collections.Counter()
        self.devices = collections.Counter()


def add(pending, src, text, details):
    now = time.time()
    key_line = details.get("key") or text.strip().split("\n")[-1]
    key = (src, NUM.sub("N", scrub(key_line))[:200])
    p = pending.get(key)
    if p is None:
        p = pending[key] = Problem(now)
    p.count += 1
    p.last = now
    if "who" in details:
        p.players.add(details["who"])
        p.accounts[details["user"]] += 1
        p.devices[details["device"]] += 1
    sample = scrub(text)
    if len(p.examples) < EXAMPLES and all(sample != e["text"] for e in p.examples):
        ex = {"time": now, "text": sample}
        if "user" in details:
            ex["user"] = details["user"]
            ex["device"] = details["device"]
        if details.get("context"):
            ex["context"] = scrub("\n".join(details["context"]))
        if details.get("toons"):
            ex["toons"] = details["toons"]
        p.examples.append(ex)


def clock(t):
    return time.strftime("%m-%d %H:%M:%S", time.localtime(t))


def build_digest(pending, since):
    items = sorted(pending.items(), key=lambda kv: -kv[1].count)
    out = ["Error digest %s to %s (server time)" % (clock(since), clock(time.time())),
           "%d kinds of problem, %d occurrences. Player addresses are removed; times are when the forwarder saw the error." % (
               len(items), sum(p.count for _, p in items)), "", "SUMMARY"]
    for (src, key), p in items:
        who = "  %d players" % len(p.players) if p.players else ""
        out.append("  x%-5d %-11s %s  [%s - %s]%s" % (p.count, src, key[:90], clock(p.first)[6:], clock(p.last)[6:], who))
    out += ["", "DETAILS"]
    for (src, key), p in items:
        out += ["", "=" * 72, "[%s] x%d   first %s   last %s" % (src, p.count, clock(p.first), clock(p.last))]
        if p.players:
            out.append("players affected: %d   accounts: %s" % (len(p.players), ", ".join("%s x%d" % a for a in p.accounts.most_common(6))))
            out.append("devices: " + ", ".join("%s x%d" % d for d in p.devices.most_common(4)))
        for i, ex in enumerate(p.examples, 1):
            out += ["", "-- example %d at %s" % (i, clock(ex["time"]))]
            if "user" in ex:
                out.append("account: %s   device: %s" % (ex["user"], ex["device"]))
            if ex.get("toons"):
                out.append("toons: " + ", ".join(ex["toons"]))
            if ex.get("context"):
                out += ["log lines before it:", ex["context"]]
            out.append(ex["text"][-MAX_BODY:])
    return "\n".join(out)


def post_file(url, message, filename, text):
    """Post a short message with a text file attached (multipart/form-data)."""
    boundary = "----logfwd%d" % int(time.time())
    crlf = "\r\n"
    meta = json.dumps({"content": message[:1900], "allowed_mentions": {"parse": []}})
    parts = [("--" + boundary + crlf + 'Content-Disposition: form-data; name="payload_json"' + crlf +
              "Content-Type: application/json" + crlf + crlf + meta + crlf).encode()]
    if text is not None:
        parts.append(("--" + boundary + crlf + 'Content-Disposition: form-data; name="files[0]"; filename="' + filename + '"' + crlf +
                      "Content-Type: text/plain" + crlf + crlf).encode() + text.encode("utf-8", "replace") + crlf.encode())
    parts.append(("--" + boundary + "--" + crlf).encode())
    req = urllib.request.Request(url, data=b"".join(parts), method="POST", headers={
        "Content-Type": "multipart/form-data; boundary=" + boundary, "User-Agent": "ToontownAnywhere-Logs (1.0)"})
    try:
        urllib.request.urlopen(req, timeout=60).read()
        return True
    except Exception as e:
        print("post failed", e, flush=True)
        return False


def main():
    tails = [Tail(n) for n in FILES]
    print("log forwarder started", flush=True)
    pending = {}
    last = time.time()
    while True:
        try:
            url = open(WEBHOOK_FILE).read().strip()
        except OSError:
            url = ""
        for t in tails:
            for src, text, details in t.problems():
                add(pending, src, text, details)
        if time.time() - last >= DIGEST:
            if url:
                minutes = int((time.time() - last) // 60)
                if pending:
                    body = build_digest(pending, last)[:MAX_FILE]
                    msg = "**Error digest**: %d kinds of problem, %d occurrences in the last %d min. Full list attached." % (
                        len(pending), sum(p.count for p in pending.values()), minutes)
                    post_file(url, msg, time.strftime("errors-%Y%m%d-%H%M.txt"), body)
                else:
                    post_file(url, "**Error digest**: no errors in the last %d min." % minutes, None, None)
            pending = {}
            last = time.time()
        time.sleep(5)


if __name__ == "__main__":
    main()
