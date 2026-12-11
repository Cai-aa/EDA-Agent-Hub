from __future__ import annotations

import hashlib
import json
import queue
import re
import subprocess
import threading
import time
from pathlib import Path
from ..environment import select_installation
from ..models import EdaError
from ..security import redact, safe_text, within
from ..settings import Settings


def run_bounded(exe: str, args: list[str], *, timeout: float, maximum: int) -> str:
    """Bound memory while draining both pipes; no shell, no arbitrary executable args API."""
    try:
        process = subprocess.Popen([exe, *args], shell=False, stdin=subprocess.DEVNULL,
                                   stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    except OSError as exc:
        raise EdaError("CHECK_ERROR", "Official CLI could not be started") from exc
    events: queue.Queue = queue.Queue(maxsize=32)
    stop = threading.Event()

    def reader(stream, label):
        try:
            while not stop.is_set():
                chunk = stream.read(4096)
                while not stop.is_set():
                    try:
                        events.put((label, chunk), timeout=0.1)
                        break
                    except queue.Full:
                        continue
                if not chunk:
                    break
        finally:
            stream.close()

    threads = [threading.Thread(target=reader, args=(stream, label), daemon=True)
               for stream, label in ((process.stdout, "out"), (process.stderr, "err"))]
    for thread in threads:
        thread.start()
    output = bytearray()
    size = 0
    closed = 0
    deadline = time.monotonic() + timeout
    try:
        while closed < 2:
            if time.monotonic() >= deadline:
                raise EdaError("CHECK_ERROR", "Official CLI deadline exceeded")
            try:
                label, chunk = events.get(timeout=min(0.1, max(0.001, deadline - time.monotonic())))
            except queue.Empty:
                continue
            if not chunk:
                closed += 1
            size += len(chunk)
            if size > maximum:
                raise EdaError("RESULT_TOO_LARGE", "Official CLI output exceeded limit")
            if label == "out":
                output.extend(chunk)
        process.wait(timeout=max(0.01, deadline - time.monotonic()))
        if process.returncode:
            raise EdaError("CHECK_ERROR", "Official CLI returned a nonzero exit status (stderr suppressed)")
        try:
            return redact(output.decode("utf-8"))
        except UnicodeDecodeError as exc:
            raise EdaError("CHECK_ERROR", "Official CLI output is not UTF-8") from exc
    except subprocess.TimeoutExpired as exc:
        raise EdaError("CHECK_ERROR", "Official CLI deadline exceeded") from exc
    finally:
        stop.set()
        if process.poll() is None:
            process.kill()
        process.wait()
        for thread in threads:
            thread.join(timeout=0.5)


class NativeCLI:
    def __init__(self, settings: Settings):
        self.settings = settings
        self._installation: dict | None = None
        self._help: str | None = None

    @property
    def installation(self) -> dict:
        if self._installation is None:
            self._installation = select_installation(self.settings)
        return self._installation

    def _run(self, args: list[str]) -> str:
        # Callers below are the complete command whitelist. Never expose this method as MCP.
        return run_bounded(self.installation["exe"], args, timeout=self.settings.timeout,
                           maximum=self.settings.max_result_bytes)

    def help(self) -> str:
        if self._help is None:
            build = str(self.installation.get("build", "unverified"))
            version = re.match(r"^(?:V|v)?(\d+)\.(\d+)\.(\d+)(?:\D|$)", build)
            if not version or tuple(map(int, version.groups())) < (4, 1, 70):
                raise EdaError("UNSUPPORTED_CAPABILITY", "Passive build metadata does not establish native CLI baseline V4.1.70+; no process launched")
            self._help = self._run(["--help"])
        return self._help

    def search(self, query: str) -> str:
        query = safe_text(query)
        if not re.search(r"--search(?:[=\s]+)(?:<[^>]+>|\[[^]]+\]|QUERY|query|keyword)", self.help()):
            raise EdaError("UNSUPPORTED_CAPABILITY", "Help did not verify the --search argument syntax")
        return self._run(["--search", query])

    def doc(self, symbol: str, kind: str = "api") -> str:
        symbol = safe_text(symbol)
        if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_.]{0,127}", symbol) or ".." in symbol:
            raise EdaError("INVALID_ARGUMENT", "Documentation symbols cannot be paths, options or code")
        if kind not in {"api", "format"}:
            raise EdaError("INVALID_ARGUMENT", "Documentation kind must be api or format")
        # Discover nested syntax rather than guessing commands from version numbers.
        if not re.search(r"(?m)^\s*doc/?\s", self.help()):
            raise EdaError("UNSUPPORTED_CAPABILITY", "Help does not advertise the doc command")
        doc_help = self._run(["doc", "--help"])
        if not re.search(rf"(?m)^\s*{kind}\s", doc_help):
            raise EdaError("UNSUPPORTED_CAPABILITY", "Documentation subcommand is unverified")
        leaf = self._run(["doc", kind, "--help"])
        if "--class-name <value>" in leaf:
            # Measured JLCEDA 4.1.128 contract: namespace class and optional method,
            # not the positional-symbol syntax used by the early fake profile.
            parts = symbol.removeprefix("eda.").split(".")
            if len(parts) > (2 if kind == "api" else 1):
                raise EdaError("INVALID_ARGUMENT", "Expected a class/type and optional API method")
            name = parts[0]
            if kind == "api" and name and name[0].islower():
                prefix, separator, suffix = name.partition("_")
                name = prefix.upper() + separator + suffix if separator else name[0].upper() + name[1:]
            args = ["doc", kind, "--class-name", name]
            if len(parts) == 2:
                if "--method-name <value>" not in leaf:
                    raise EdaError("UNSUPPORTED_CAPABILITY", "API method narrowing was not advertised")
                args += ["--method-name", parts[1]]
            return self._run(args)
        if re.search(rf"doc\s+{kind}\s+<(?:symbol|name|path|query)>", leaf, re.I):
            return self._run(["doc", kind, symbol])
        raise EdaError("UNSUPPORTED_CAPABILITY", "Documentation symbol syntax is unverified")

    def mcp_help(self) -> str:
        if not re.search(r"(?<!\w)--mcp\b", self.help()):
            raise EdaError("UNSUPPORTED_CAPABILITY", "CLI does not advertise native MCP")
        text = self._run(["--mcp", "--help"])
        if not re.search(r"--mcp\s+stdio\b", text):
            raise EdaError("UNSUPPORTED_CAPABILITY", "Native MCP stdio launch syntax is unverified")
        return text

    def probe(self) -> dict:
        install = dict(self.installation)
        help_text = self.help()
        version = re.search(r"\b(?:V|v)?(4\.\d+\.\d+(?:[.-][\w]+)?)\b", help_text)
        if version:
            install["build"] = version.group(1)
        stages = {"help": {"status": "available", "sha256": hashlib.sha256(help_text.encode()).hexdigest()}}
        for name, call in (("search", lambda: self.search("sch_Netlist")),
                           ("doc_api", lambda: self.doc("eda.sch_Netlist")),
                           ("doc_format", lambda: self.doc("TDocHead", "format")),
                           ("mcp_help", self.mcp_help)):
            try:
                text = call()
                stages[name] = {"status": "available", "sha256": hashlib.sha256(text.encode()).hexdigest(),
                                "excerpt": text[:1200]}
            except EdaError as exc:
                stages[name] = {"status": "unverified", "error": exc.code}
        key = hashlib.sha256(json.dumps(install, sort_keys=True).encode()).hexdigest()
        report = {**install, "status": "probed", "cache_partition": key, "stages": stages,
                  "mcp_advertised": bool(re.search(r"(?<!\w)--mcp\b", help_text)),
                  "native_netlist": "unverified", "source_async": "unverified",
                  "save_barrier": "unverified", "canvas_barrier": "unverified",
                  "fresh_reload": "unverified", "targeted_write": "unsupported",
                  "gateway": "unverified_v2", "mcp_launched": False,
                  "note": "Only help/search/doc/--mcp --help executed; no MCP server launched; documentation is not live capability"}
        if self.settings.cache_root:
            root = self.settings.cache_root
            within(root, root.parent, must_exist=False)
            root.mkdir(parents=True, exist_ok=True)
            directory = within(root / key, root, must_exist=False)
            directory.mkdir(parents=True, exist_ok=True)
            output = within(directory / "probe.json", root, must_exist=False)
            output.write_text(json.dumps(report, indent=2), encoding="utf-8")
        return report
