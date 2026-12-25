"""The remote model, with a small server in place of the other PC. Needs Hokusai Bench in the same Python."""

import json
import os
import shutil
import sys
import textwrap
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

from atelier import offline, plugins
from atelier.config import DEFAULTS
from atelier.euler.studio import Refused
from atelier.volta.studio import Volta

NAME = "big@remote-model"


HERE = Path(__file__).parents[1] / "remote-model"


@pytest.fixture(autouse=True)
def added(tmp_path, monkeypatch):
    """The plugin as Hokusai has it after "add"."""
    monkeypatch.setattr(plugins, "data_dir", lambda: tmp_path)
    shutil.copytree(HERE, tmp_path / "plugins" / "remote-model", ignore=shutil.ignore_patterns("__pycache__"))


@pytest.fixture
def remote(added):
    return plugins._code("remote-model")


@pytest.fixture
def other(tmp_path, monkeypatch):
    """The other PC: a server like llama-server, with a key."""
    monkeypatch.setattr(plugins, "data_dir", lambda: tmp_path)
    state = {"id": "big", "asked": [], "key": "s3cret"}

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def answer(self, body, code=200, kind="application/json"):
            self.send_response(code)
            self.send_header("Content-Type", kind)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self):
            if self.headers.get("Authorization") != "Bearer " + state["key"]:
                return self.answer(b"{}", 401)
            self.answer(json.dumps({"data": [{"id": state["id"], "tags": ["16 GB RAM", "GTX 1660 SUPER"], "meta": {"n_ctx": 65536, "size": 13 * 2**30}}]} if self.path == "/v1/models" else [{"is_processing": True}] if self.path == "/slots" else
                                   {"default_generation_settings": {"n_ctx": 65536}, "chat_template": "{% if enable_thinking %}"}).encode())

        def do_POST(self):
            state["asked"].append(json.loads(self.rfile.read(int(self.headers["Content-Length"]))))
            self.answer(b'data: {"choices":[{"delta":{"content":"hello"},"finish_reason":"stop"}]}\n\ndata: [DONE]\n\n', kind="text/event-stream")
    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    state["address"] = f"http://127.0.0.1:{server.server_address[1]}"
    yield state
    server.shutdown()
    server.server_close()


@pytest.fixture
def volta(other):
    said = []
    v = Volta(DEFAULTS, lambda event, **d: said.append({"event": event, **d}))
    v.said, v._models = said, []
    yield v
    v.close()


def on(other):
    return plugins.switch_on("remote-model", {"address": other["address"], "key": "s3cret"})


def test_wrong_key_and_nobody_there(other):
    with pytest.raises(plugins.PluginError, match="Schlüssel"):
        plugins.switch_on("remote-model", {"address": other["address"], "key": "wrong"})
    assert plugins.models() == []
    with pytest.raises(plugins.PluginError, match="bench serve"):
        plugins.switch_on("remote-model", {"address": "http://127.0.0.1:9", "key": "x"})


def test_volta_uses_it(other, volta):
    on(other)
    shown = next(m for m in volta.usable() if m["name"] == NAME)
    assert shown["fits"] and shown["away"] and shown["rooms"][0]["size"] == 65536
    assert volta.best() is None  # only the user sends work to another PC
    volta.fit(NAME)
    volta.load(NAME)
    assert volta.away and volta.ctx == 65536 and volta.server is None
    assert volta.client.chat([{"role": "user", "content": "hi"}]).content == "hello"
    assert other["asked"][0]["model"] == "big"
    volta.unload()
    assert not volta.away and volta.link is None


def test_another_model_runs_there_now(other, volta):
    on(other)
    other["id"] = "small"
    with pytest.raises(Refused, match="small"):
        volta.load(NAME)
    assert [m["id"] for m in plugins.models()] == ["small"] and volta.link is None


@pytest.mark.parametrize("bad", ["-oProxyCommand=x", "a b", "me@-x", "me@pc;ls", "me@pc:22:33", ""])
def test_ssh_address_is_checked(remote, bad):
    with pytest.raises(plugins.PluginError):
        remote.connect({"address": bad, "key": "x"}, "m")
    with pytest.raises(plugins.PluginError):
        remote.check({"address": bad})


@pytest.mark.parametrize("url, good", [("http://192.168.1.4:11500", True), ("http://100.90.1.2:11500/v1", True), ("http://pc.tail1.ts.net", True), ("https://example.com", True),
                                       ("http://example.com", False), ("http://8.8.8.8", False), ("ftp://192.168.1.4", False), ("http://a:b@192.168.1.4", False)])
def test_no_key_in_the_open(remote, url, good):
    if good:
        assert not remote.web(url).endswith("/v1")
    else:
        with pytest.raises(plugins.PluginError):
            remote.web(url)


def test_offline_means_no_ssh(remote):
    offline.enable()
    try:
        with pytest.raises(plugins.PluginError, match="Offline"):
            remote.connect({"address": "me@pc", "key": "x"}, "m")
    finally:
        offline.disable()


@pytest.mark.skipif(sys.platform == "win32", reason="a script stands in for ssh")
def test_ssh_problem_is_explained_and_ends(remote, tmp_path, monkeypatch):
    fake = tmp_path / "ssh"
    fake.write_text("#!/bin/sh\necho 'me@pc: Permission denied (publickey).' >&2\nexit 255\n")
    fake.chmod(0o755)
    monkeypatch.setenv("PATH", f"{tmp_path}:{os.environ['PATH']}")
    with pytest.raises(plugins.PluginError, match="ssh-copy-id"):
        remote.connect({"address": "me@pc", "key": "x"}, "m")


# In place of ssh: runs the command here, and forwards the port like -L. In place of Hokusai there: a server that ends with stdin.
SSH = """
import socket, subprocess, sys, threading
a = sys.argv[1:]; host = a.index("--") + 1; command = a[host + 1]
here, _, far = (a[a.index("-L") + 1].split(":")[1:] if "-L" in a else (0, 0, 0))
def pump(x, y):
    try:
        while d := x.recv(65536): y.sendall(d)
        y.shutdown(1)
    except OSError: pass
def forward():
    s = socket.create_server(("127.0.0.1", int(here)))
    while True:
        c = s.accept()[0]; o = socket.create_connection(("127.0.0.1", int(far)))
        for p in ((c, o), (o, c)): threading.Thread(target=pump, args=p, daemon=True).start()
if here: threading.Thread(target=forward, daemon=True).start()
sys.exit(subprocess.run(command, shell=True).returncode)
"""
THERE = """
import json, sys, threading, time, pathlib
from http.server import BaseHTTPRequestHandler, HTTPServer
a = sys.argv[1:]
if a == ["serve", "--list"]:
    print("some banner"); print(json.dumps({"event": "models", "pc": ["RTX 9"], "models": [{"id": "big", "ctx": 8192, "thinks": "no", "fits": True, "need_mb": 9}, {"id": "bad;name", "ctx": 1, "thinks": "no"}]})); sys.exit()
mode = pathlib.Path(__file__).with_name("mode").read_text()
if mode == "slow": sys.stdin.read(); sys.exit()
if mode == "full": print(json.dumps({"event": "error", "message": "too big"}), flush=True); sys.exit(1)
class H(BaseHTTPRequestHandler):
    def log_message(self, *a): pass
    def do_GET(self):
        b = json.dumps({"data": [{"id": "big"}]} if "models" in self.path else {"default_generation_settings": {"n_ctx": 4096}}).encode()
        ok = self.headers.get("Authorization") == "Bearer new"
        self.send_response(200 if ok else 401); self.send_header("Content-Length", str(len(b))); self.end_headers(); self.wfile.write(b)
s = HTTPServer(("127.0.0.1", int(a[a.index("--port") + 1])), H); threading.Thread(target=s.serve_forever, daemon=True).start()
print(json.dumps({"event": "ready", "key": "new"}), flush=True)
sys.stdin.read(); pathlib.Path(__file__).with_name("gone").write_text("x")
"""


@pytest.fixture
def pc(tmp_path, monkeypatch):
    if sys.platform == "win32":
        pytest.skip("scripts stand in for ssh")
    monkeypatch.setattr(plugins, "data_dir", lambda: tmp_path)
    for name, code in (("ssh", SSH), ("hokusai", THERE)):
        (tmp_path / name).write_text(f"#!{sys.executable}\n" + textwrap.dedent(code))
        (tmp_path / name).chmod(0o755)
    (tmp_path / "mode").write_text("ok")
    monkeypatch.setenv("PATH", f"{tmp_path}:{os.environ['PATH']}")
    return tmp_path


def wait(f, seconds=5):
    end = time.monotonic() + seconds
    while not f() and time.monotonic() < end:
        time.sleep(0.05)
    return f()


def test_starts_and_ends_the_model_there(pc):
    assert [m["id"] for m in plugins.switch_on("remote-model", {"address": "me@pc"})] == ["big"]  # the odd name is left out
    v = Volta(DEFAULTS, lambda *a, **k: None)
    v._models = []
    v.load(NAME)
    assert v.away and v.link.key == "new" and v.ctx == 4096
    v.close()
    assert wait((pc / "gone").exists)


def test_why_it_did_not_start(pc):
    plugins.switch_on("remote-model", {"address": "me@pc"})
    (pc / "mode").write_text("full")
    with pytest.raises(plugins.PluginError, match="too big"):
        plugins.connect(plugins.models()[0])
    with pytest.raises(plugins.PluginError, match="Hokusai fehlt"):
        plugins.switch_on("remote-model", {"address": "me@pc", "command": "/nowhere/hokusai"})


def test_a_long_start_can_be_stopped(pc):
    plugins.switch_on("remote-model", {"address": "me@pc"})
    (pc / "mode").write_text("slow")
    v = Volta(DEFAULTS, lambda *a, **k: None)
    v._models = []
    threading.Timer(0.5, v.stop.set).start()
    t = time.monotonic()
    assert v.ready(NAME) is False and time.monotonic() - t < 10 and v.link is None


# In place of dumbpipe: the "connection" is a file with the port of the server that is shared.
FAKE = """
import os, pathlib, socket, sys, threading, time
a, box = sys.argv[1:], pathlib.Path(__file__).with_name("net")
box.mkdir(exist_ok=True)
seed = os.environ.get("IROH_SECRET", ""); ticket = "endpoint" + (seed or "x").rjust(64, "0")
if a[0] == "generate-ticket": print("using secret key", seed); print(ticket); sys.exit()
if a[0] == "listen-tcp": (box / ticket).write_text(a[2].split(":")[1]); time.sleep(60)
s = socket.create_server(("127.0.0.1", int(a[2].split(":")[1])))
def pump(x, y):
    try:
        while d := x.recv(65536): y.sendall(d)
        y.shutdown(1)
    except OSError: pass
while True:
    c = s.accept()[0]
    if not (box / a[3]).exists(): c.close(); continue
    o = socket.create_connection(("127.0.0.1", int((box / a[3]).read_text())))
    for p in ((c, o), (o, c)): threading.Thread(target=pump, args=p, daemon=True).start()
"""


@pytest.fixture
def pipe(tmp_path):
    if sys.platform == "win32":
        pytest.skip("a script stands in for dumbpipe")
    f = tmp_path / "plugins" / "remote-model" / "dumbpipe"
    f.write_text(f"#!{sys.executable}\n" + textwrap.dedent(FAKE))
    f.chmod(0o755)


def test_a_code_connects_two_pcs(other, pipe, remote):
    keys = plugins.share_keys("remote-model")
    shared = plugins.share("remote-model", int(other["address"].rsplit(":", 1)[1]), {**keys, "key": "s3cret-s3cret-s3cret-s3cret"})
    try:
        assert shared.code.startswith("endpoint") and shared.code.endswith(".s3cret-s3cret-s3cret-s3cret")
        with pytest.raises(plugins.PluginError, match="Schlüssel"):  # the server of the test has another key
            plugins.switch_on("remote-model", {"code": shared.code})
        other["key"] = "s3cret-s3cret-s3cret-s3cret"
        assert [m["id"] for m in plugins.switch_on("remote-model", {"code": f" {shared.code[:50]}\n{shared.code[50:]} "})] == ["big"]  # broken over two lines in a mail
        link, now = plugins.connect(plugins.models()[0])
        assert now["ctx"] == 65536 and link.alive()
        link.stop()
        assert shared.code not in json.dumps(plugins.shown())
        assert plugins.share_keys("remote-model") == keys and plugins.share_keys("remote-model", fresh=True) != keys
    finally:
        shared.stop()


@pytest.mark.parametrize("bad", ["", "endpointabc", "--help.aaaaaaaaaaaaaaaaaaaaaaaa", "endpoint" + "a" * 60])
def test_a_wrong_code_is_refused(pipe, bad):
    with pytest.raises(plugins.PluginError):
        plugins.switch_on("remote-model", {"code": bad})


def test_nobody_shares(pipe):
    with pytest.raises(plugins.PluginError, match="Teilt er"):
        plugins.switch_on("remote-model", {"code": "endpoint" + "a" * 64 + "." + "k" * 32})


def test_changed_dumbpipe_is_refused(remote, monkeypatch, tmp_path):
    monkeypatch.setattr(remote.httpx, "get", lambda *a, **k: remote.httpx.Response(200, content=b"other", request=remote.httpx.Request("GET", "http://x")))
    with pytest.raises(plugins.PluginError, match="Prüfsumme"):
        remote.dumbpipe()
    assert not list((tmp_path / "plugins" / "remote-model").glob("dumbpipe*"))


def test_how_the_other_pc_is_doing(other, tmp_path):
    plugins.switch_on("remote-model", {"address": other["address"], "key": "s3cret"})
    now = plugins.look("remote-model")
    assert now["pc"] == ["GTX 1660 SUPER", "16 GB RAM"] and now["busy"] is True and now["ms"] >= 0
    assert now["models"] == [{"id": "big", "ctx": 65536, "gb": 13.0}]
    other["key"] = "changed"
    with pytest.raises(plugins.PluginError, match="antwortet nicht"):
        plugins.look("remote-model")
    plugins.switch_off("remote-model")
    assert plugins.look("remote-model") is None


def test_how_a_pc_over_ssh_is_doing(pc):
    plugins.switch_on("remote-model", {"address": "me@pc"})
    now = plugins.look("remote-model")
    assert now["pc"] == ["RTX 9"] and [m["id"] for m in now["models"]] == ["big"]
