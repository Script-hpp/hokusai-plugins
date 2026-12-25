"""A model that runs on another PC with Hokusai.

The easy way is a code. The strong PC shares a model, this one gets the code: the name of an encrypted dumbpipe connection
and the key of the server. dumbpipe connects both PCs directly, or over a relay when a network allows only web pages. Only
the port of the model goes through it.

With SSH there is nothing to do on the other PC: one `ssh` starts `hokusai serve --attached` there and opens a
port here that ends there. When it ends, for whatever reason, the model leaves the memory of the other PC. Nothing is
open to the network, and the key of the server is made new each time.

With a key, or a web address, it uses a server that the user started there with `bench serve`.
"""

from __future__ import annotations

import hashlib
import io
import ipaddress
import json
import os
import platform
import queue
import random
import re
import socket
import subprocess
import sys
import tarfile
import tempfile
import threading
import time
import zipfile
from pathlib import Path
from typing import Any, Callable
from urllib.parse import urlsplit

import httpx

from atelier import offline
from atelier.detect.gguf import thinks
from atelier.hub import tr
from atelier.plugins import PluginError, helper

PORT = 11500  # of bench serve
WAIT = 20.0  # seconds for the tunnel
SSH = re.compile(r"(?:[A-Za-z0-9_][\w.-]*@)?[A-Za-z0-9_][\w.-]*(?::(\d{1,5}))?")  # never starts with "-", which ssh would read as an option
TAILNET = ipaddress.ip_network("100.64.0.0/10")


MODEL = re.compile(r"[\w][\w.+-]*")  # goes into a command line over there
LOAD = 300.0  # seconds a model may take to load
NOTHING = ("not found", "not recognized", "nicht gefunden", "falsch geschrieben", "No such file")


PIPE = "https://github.com/n0-computer/dumbpipe/releases/download/v0.40.4/dumbpipe-v0.40.4-"
BUILDS = {"linux-x86_64.tar.gz": "579cca9f0a52fe5ffff4e5872afa70c5d7c35f9400e271d5fdfc2f2eb0799d46",
          "linux-aarch64.tar.gz": "71da64f13fec9f429626ea42df36d91fbed3b3b8e8dedd4038f41661d0eed9d7",
          "darwin-aarch64.tar.gz": "5d445cc123d9d615ae12f0e2a8e98d256cbc0692ff43b44d7418df6abccb6a77",
          "darwin-x86_64.tar.gz": "4152777ec2a53aa625db23eaeb0315d01f8c06074c7564f0970f079a5ca60c99",
          "windows-x86_64.zip": "aee3d236629c7d6858a41880b82e840a374ad69080adc004ef94834114f5a10a"}
CODE = re.compile(r"(endpoint[a-z0-9]{40,400})\.([\w-]{20,64})")
SLOW = 40.0  # seconds for the first answer through a relay


class Link:
    code = ""  # for the other PC, when this one shares a model

    def __init__(self, base_url: str, key: str, tunnel: subprocess.Popen | None = None):
        self.base_url, self.key, self.tunnel = base_url, key, tunnel

    def alive(self) -> bool:
        return self.tunnel is None or self.tunnel.poll() is None

    def stop(self) -> None:
        if not self.tunnel or self.tunnel.poll() is not None:
            return
        if self.tunnel.stdin:  # Hokusai there sees the end, unloads the model, and ssh ends by itself
            try:
                self.tunnel.stdin.close()
                self.tunnel.wait(15)
                return
            except (OSError, subprocess.TimeoutExpired):
                pass
        self.tunnel.terminate()
        try:
            self.tunnel.wait(5)
        except subprocess.TimeoutExpired:
            self.tunnel.kill()
            self.tunnel.wait(5)


def dumbpipe() -> str:
    """The program that connects both PCs. Loaded once, into the folder of this plugin."""
    if offline.report()["active"]:  # the guard does not see what another program does
        raise PluginError(tr("Im Offline-Modus gibt es keine Verbindung zu anderen PCs.", "Offline mode allows no connection to other PCs."))
    name = "dumbpipe.exe" if sys.platform == "win32" else "dumbpipe"
    file = Path(__file__).parent / name
    if file.is_file():
        return str(file)
    os_name = {"win32": "windows", "darwin": "darwin"}.get(sys.platform, "linux")
    arch = {"amd64": "x86_64", "arm64": "aarch64"}.get(platform.machine().lower(), platform.machine().lower())
    build = next((b for b in BUILDS if b.startswith(f"{os_name}-{arch}.")), None)
    if not build:
        raise PluginError(tr("Für diesen PC gibt es dumbpipe nicht. Nimm SSH.", "There is no dumbpipe for this PC. Use SSH."))
    try:
        r = httpx.get(PIPE + build, follow_redirects=True, timeout=60)
        r.raise_for_status()
    except httpx.HTTPError:
        raise PluginError(tr("dumbpipe lässt sich gerade nicht von GitHub laden.", "dumbpipe cannot be loaded from GitHub right now.")) from None
    if hashlib.sha256(r.content).hexdigest() != BUILDS[build]:
        raise PluginError(tr("Die Prüfsumme von dumbpipe stimmt nicht.", "The checksum of dumbpipe is wrong."))
    if build.endswith(".zip"):
        with zipfile.ZipFile(io.BytesIO(r.content)) as z:
            data = z.read(next(n for n in z.namelist() if n.rsplit("/", 1)[-1] == name))
    else:
        with tarfile.open(fileobj=io.BytesIO(r.content)) as t:
            data = t.extractfile(next(m for m in t if m.isfile() and m.name.rsplit("/", 1)[-1] == name)).read()
    new = file.with_suffix(".new")
    new.write_bytes(data)
    new.chmod(0o755)
    os.replace(new, file)
    return str(file)


def quiet(command: list[str], **more: str) -> subprocess.Popen:
    """dumbpipe says its secret key on stderr, so nobody reads that."""
    return helper(command, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, env={**os.environ, **more})


def share(port: int, key: str, seed: str) -> Link:
    """Open the port of a model for whoever has the code. The seed decides the first half of the code, the key is the second."""
    pipe = dumbpipe()
    r = subprocess.run([pipe, "generate-ticket"], env={**os.environ, "IROH_SECRET": seed}, stdin=subprocess.DEVNULL, capture_output=True, text=True, errors="replace", timeout=30,
                       **({"creationflags": 0x0800_0000} if sys.platform == "win32" else {}))
    ticket = re.search(r"endpoint[a-z0-9]{40,}", r.stdout + r.stderr)
    if not ticket:
        raise PluginError(tr("dumbpipe gab keinen Code aus.", "dumbpipe gave no code."))
    link = Link(f"http://127.0.0.1:{port}", key, quiet([pipe, "listen-tcp", "--host", f"127.0.0.1:{port}"], IROH_SECRET=seed))
    link.code = f"{ticket[0]}.{key}"
    time.sleep(1)
    if not link.alive():
        raise PluginError(tr("dumbpipe hat sich gleich beendet.", "dumbpipe ended at once."))
    return link


def paired(code: str, began: Callable[[Link], None] = lambda link: None) -> Link:
    """The way to the PC that gave out this code."""
    if not (m := CODE.fullmatch("".join(code.split()))):
        raise PluginError(tr("Das ist kein vollständiger Code. Kopiere ihn auf dem anderen PC noch einmal.", "This is not a complete code. Copy it again on the other PC."))
    here = free_port()
    link = Link(f"http://127.0.0.1:{here}", m[2], quiet([dumbpipe(), "connect-tcp", "--addr", f"127.0.0.1:{here}", m[1]]))
    began(link)
    end = time.monotonic() + WAIT
    while link.alive() and time.monotonic() < end:
        with socket.socket() as s:
            s.settimeout(0.5)
            if s.connect_ex(("127.0.0.1", here)) == 0:
                return link
        time.sleep(0.1)
    link.stop()
    raise PluginError(tr("Von hier kommt keine Verbindung zustande.", "No connection is possible from here."))


def web(address: str) -> str:
    """A web address without encryption only inside the own network."""
    url = urlsplit(address)
    if url.scheme not in ("http", "https") or not url.hostname or url.username or url.password:
        raise PluginError(tr("Das ist keine gültige Adresse.", "This is not a valid address."))
    if url.scheme == "http" and url.hostname != "localhost":
        try:
            ip = ipaddress.ip_address(url.hostname)
            own = ip.is_private or ip.is_loopback or ip in TAILNET
        except ValueError:
            own = url.hostname.endswith((".local", ".ts.net"))
        if not own:
            raise PluginError(tr("Ohne Verschlüsselung nur im eigenen Netz. Nimm https:// oder SSH (name@pc).", "Without encryption only inside your own network. Use https:// or SSH (you@your-pc)."))
    return address.rstrip("/").removesuffix("/v1")


def why(text: str) -> str:
    """What ssh said, as a sentence that helps."""
    if "Host key verification failed" in text:
        return tr("SSH kennt diesen PC noch nicht oder sein Schlüssel hat sich geändert. Verbinde dich einmal im Terminal mit ssh und prüfe die Meldung.",
                  "SSH does not know this PC yet, or its key changed. Connect once with ssh in a terminal and check the message.")
    if "Permission denied" in text:
        return tr("Die Anmeldung wurde abgelehnt. SSH muss ohne Passwort gehen, mit einem SSH-Schlüssel (ssh-copy-id).", "The login was refused. SSH has to work without a password, with an SSH key (ssh-copy-id).")
    last = text.strip().splitlines()[-1][:200] if text.strip() else tr("keine Antwort", "no answer")
    return tr(f"Der PC ist über SSH nicht erreichbar: {last}", f"The PC cannot be reached over SSH: {last}")


def ssh(address: str, *options: str) -> list[str]:
    """The start of every ssh command. It never asks anything, because nobody would see the question."""
    if offline.report()["active"]:  # the guard does not see what ssh does
        raise PluginError(tr("Im Offline-Modus gibt es keine Verbindung zu anderen PCs.", "Offline mode allows no connection to other PCs."))
    if not SSH.fullmatch(address):
        raise PluginError(tr("Das ist keine gültige Adresse. Beispiel: name@pc", "This is not a valid address. Example: you@your-pc"))
    return ["ssh", "-T", "-o", "BatchMode=yes", "-o", "ConnectTimeout=10", "-o", "ServerAliveInterval=15", "-o", "ServerAliveCountMax=3", "-o", "ControlPath=none",
            *options, "--", address.split(":")[0]]


def start(cmd: list[str], **pipes: Any) -> subprocess.Popen:
    try:
        return subprocess.Popen(cmd, **pipes, **({"creationflags": 0x0800_0000} if sys.platform == "win32" else {}))
    except FileNotFoundError:
        raise PluginError(tr("ssh fehlt auf diesem PC.", "ssh is not installed on this PC.")) from None


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def tunnel(address: str, key: str) -> Link:
    """To a server that runs there already."""
    here, said = free_port(), tempfile.TemporaryFile()
    cmd = ssh(address, "-N", "-o", "ExitOnForwardFailure=yes", "-L", f"127.0.0.1:{here}:127.0.0.1:{address.partition(':')[2] or PORT}")
    p = start(cmd, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=said)
    link, end = Link(f"http://127.0.0.1:{here}", key, p), time.monotonic() + WAIT
    with said:
        while p.poll() is None and time.monotonic() < end:
            with socket.socket() as s:
                s.settimeout(0.5)
                if s.connect_ex(("127.0.0.1", here)) == 0:
                    return link
            time.sleep(0.1)
        link.stop()
        said.seek(0)
        raise PluginError(why(said.read().decode("utf-8", "replace")))


def there(settings: dict[str, str], what: str) -> str:
    return f"{settings.get('command') or 'hokusai'} serve {what}"


def missing(text: str) -> str:
    if any(n in text for n in NOTHING):
        return tr("Hokusai fehlt auf dem anderen PC, oder es ist zu alt. Installiere dort die neueste Version und öffne sie einmal.",
                  "Hokusai is missing on the other PC. Install the newest version there and open it once.")
    if "unrecognized arguments" in text:
        return tr("Hokusai auf dem anderen PC ist zu alt. Aktualisiere es dort.", "Hokusai on the other PC is too old. Update it there.")
    return why(text)


def ask(settings: dict[str, str]) -> dict[str, Any]:
    """The models on the other PC, without loading one, and what kind of PC it is."""
    p = start([*ssh(settings["address"]), there(settings, "--list")], stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    try:
        out, err = p.communicate(timeout=60)
    except subprocess.TimeoutExpired:
        p.kill()
        p.communicate()
        raise PluginError(tr("Der andere PC antwortet nicht.", "The other PC does not answer.")) from None
    for line in out.decode("utf-8", "replace").splitlines():
        try:
            if (e := json.loads(line)).get("event") == "models":
                return {**e, "models": [m for m in e["models"] if MODEL.fullmatch(m["id"])]}
        except (ValueError, KeyError, TypeError, AttributeError):
            continue
    raise PluginError(missing(err.decode("utf-8", "replace")))


def launch(settings: dict[str, str], model: str, began: Callable[[Link], None]) -> Link:
    """Start the model on the other PC. The same ssh carries the start, the tunnel, and the end."""
    if not MODEL.fullmatch(model):
        raise PluginError(tr("Dieses Modell hat einen ungültigen Namen.", "This model has a name that is not valid."))
    lang = tr("de", "en")
    for _ in range(3):  # a port there can be in use
        here, far, said = free_port(), random.randint(20000, 45000), tempfile.TemporaryFile()
        cmd = [*ssh(settings["address"], "-o", "ExitOnForwardFailure=yes", "-L", f"127.0.0.1:{here}:127.0.0.1:{far}"), there(settings, f"{model} --port {far} --attached {lang}")]
        with said:
            p = start(cmd, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=said)
            link, lines = Link(f"http://127.0.0.1:{here}", "", p), queue.Queue()

            def read(p: subprocess.Popen = p, lines: queue.Queue = lines) -> None:
                for line in p.stdout:
                    lines.put(line)
                lines.put(None)
            threading.Thread(target=read, daemon=True).start()
            began(link)
            end, again = time.monotonic() + LOAD, False
            while True:
                try:
                    line = lines.get(timeout=max(0.1, end - time.monotonic()))
                except queue.Empty:
                    link.stop()
                    raise PluginError(tr("Das Laden dauert zu lange.", "Loading takes too long.")) from None
                if line is None:
                    link.stop()
                    said.seek(0)
                    raise PluginError(missing(said.read().decode("utf-8", "replace")))
                try:
                    e = json.loads(line)
                except ValueError:
                    continue
                if e.get("event") == "ready":
                    link.key = str(e["key"])
                    return link
                if e.get("event") == "error":
                    link.stop()
                    if again := bool(e.get("again")):
                        break
                    raise PluginError(str(e.get("message")))
            if not again:
                break
    raise PluginError(tr("Auf dem anderen PC ist kein Port frei.", "No port is free on the other PC."))


def connect(settings: dict[str, str], model: str, began: Callable[[Link], None] = lambda link: None) -> tuple[Link, list[dict[str, Any]]]:
    if not settings.get("code") and "://" not in settings["address"] and not settings.get("key"):
        link = launch(settings, model, began)
        try:
            now = offered(link)[0]  # what it really got, for example less context
        except BaseException:
            link.stop()
            raise
        return link, [{**now, "id": model}]
    link = running(settings, began)
    try:
        return link, offered(link, bool(settings.get("code")))
    except BaseException:
        link.stop()
        raise


def running(settings: dict[str, str], began: Callable[[Link], None] = lambda link: None) -> Link:
    if settings.get("code"):
        return paired(settings["code"], began)
    if not settings.get("key"):
        raise PluginError(tr("Für eine Webadresse braucht es den Schlüssel.", "A web address needs the key."))
    return Link(web(settings["address"]), settings["key"]) if "://" in settings["address"] else tunnel(settings["address"], settings["key"])


def offered(link: Link, coded: bool = False) -> list[dict[str, Any]]:
    try:
        with httpx.Client(headers={"Authorization": f"Bearer {link.key}"}, timeout=SLOW if coded else 10, trust_env=False) as http:
            r = http.get(f"{link.base_url}/v1/models")
            if r.status_code in (401, 403):
                raise PluginError(tr("Der Schlüssel stimmt nicht.", "The key is wrong."))
            r.raise_for_status()
            ids = [str(m["id"]) for m in r.json()["data"]]
            props = http.get(f"{link.base_url}/props")
            props.raise_for_status()
            p = props.json()
            ctx = int(p["default_generation_settings"]["n_ctx"])
    except httpx.TransportError:
        if coded:
            raise PluginError(tr("Der andere PC antwortet nicht. Teilt er sein Modell gerade?", "The other PC does not answer. Is it sharing its model now?")) from None
        raise PluginError(tr("Dort antwortet kein Modell. Starte es dort mit: bench serve", "No model answers there. Start it on that PC with: bench serve")) from None
    except (httpx.HTTPError, ValueError, KeyError, TypeError):
        raise PluginError(tr("Dort läuft etwas anderes als bench serve.", "Something other than bench serve runs there.")) from None
    return [{"id": i, "ctx": ctx, "thinks": thinks(p.get("chat_template"))} for i in ids]


def check(settings: dict[str, str]) -> list[dict[str, Any]]:
    if not settings.get("code") and not settings.get("address"):
        raise PluginError(tr("Gib den Code oder eine Adresse ein.", "Enter the code or an address."))
    if not settings.get("code") and "://" not in settings["address"] and not settings.get("key"):
        return ask(settings)["models"]
    link = running(settings)
    try:
        return offered(link, bool(settings.get("code")))
    finally:
        link.stop()


def look(settings: dict[str, str]) -> dict[str, Any]:
    """How the other PC is doing now, for the display."""
    if not settings.get("code") and "://" not in settings["address"] and not settings.get("key"):
        t = time.monotonic()
        e = ask(settings)
        return {"pc": [str(x)[:60] for x in e.get("pc") or []][:4], "ms": round((time.monotonic() - t) * 1000), "busy": None, "models": [{"id": m["id"], "ctx": m.get("ctx"), "gb": None} for m in e["models"]]}
    link = running(settings)
    try:
        with httpx.Client(headers={"Authorization": f"Bearer {link.key}"}, timeout=SLOW, trust_env=False) as http:
            r = http.get(f"{link.base_url}/v1/models")
            r.raise_for_status()
            data = r.json()["data"]  # llama.cpp sorts the tags by name, the graphics card belongs first
            t = time.monotonic()  # the way is open now, this is what each request costs
            slots = http.get(f"{link.base_url}/slots")
            ms = round((time.monotonic() - t) * 1000)
            busy = any(s.get("is_processing") for s in slots.json()) if slots.status_code == 200 else None
        return {"pc": sorted((str(x)[:60] for x in data[0].get("tags") or []), key=lambda x: x.endswith(" RAM"))[:4], "ms": ms, "busy": busy,
                "models": [{"id": m["id"], "ctx": (m.get("meta") or {}).get("n_ctx"), "gb": round((m.get("meta") or {}).get("size", 0) / 2**30, 1) or None} for m in data]}
    except (httpx.HTTPError, ValueError, KeyError, IndexError, TypeError, AttributeError):
        raise PluginError(tr("Der andere PC antwortet nicht. Teilt er sein Modell gerade?", "The other PC does not answer. Is it sharing its model now?")) from None
    finally:
        link.stop()
