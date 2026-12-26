#!/usr/bin/env python3
# Copyright (c) David Berlioz
# This Source Code Form is subject to the terms of the Mozilla Public
# License, v. 2.0. If a copy of the MPL was not distributed with this
# file, You can obtain one at https://mozilla.org/MPL/2.0/.

"""Live smoke test — install the .oxt, run LibreOffice, exercise the server.

`make test` only covers pure-Python framework logic; it never starts
LibreOffice, so it cannot see the failures that actually happen. This does
the real thing: installs the built extension into a throwaway profile,
starts LibreOffice headless, and drives it over MCP.

The checks are not hypothetical. Each one is a bug that reached a release
and was caught by hand:

    #19  save_document_as overwrote the original file (data loss)
    #20  a copied file kept its doc_id, so id: targeted the wrong document
    #21  .xlsx cell comments read back empty after a reopen
    #22  an MCP edit switched change recording on for the whole document
    #11  50 read-only tools were silently reclassified as mutations
    CORS any web page could drive LibreOffice through the MCP endpoint
    #38  a stale session got 409, so no client ever re-initialized by itself
    #34  the call right after doc_open targeted no document, or the previous one

Where it can, it checks something other than the tool's own answer — the
bytes on disk, or the live document through the UNO socket. A tool
reporting on itself cannot catch a bug in how it reports.

    python3 scripts/smoke_test.py [--keep] [--port N] [--verbose] [--wbox]

`--wbox` runs LibreOffice with its real GUI inside a nested wbox compositor
instead of `soffice --headless`. Headless mode never starts the VCL event loop,
so it cannot see what depends on it — the cold-start dispatch behind #35/#37,
the first-document race of #34. The compositor is offscreen by default; set
WBOX_VISIBLE=1 to watch it.

Exit code 0 = every check passed.
"""

import argparse
import json
import re
import os
import shutil
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
import zipfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DEFAULT_PORT = 8769
UNO_PORT = 2003
BOOT_TIMEOUT = 90
WBOX_INSTANCE = "nelson-smoke"

# doc_create can return before the new document is the active UNO component,
# so these checks find the Writer document by enumeration rather than relying
# on getCurrentComponent(). Shared by the checks that need this lookup.
FIND_WRITER_DOC = (
    "e=desktop.getComponents().createEnumeration()\n"
    "d=None\n"
    "while e.hasMoreElements():\n"
    " x=e.nextElement()\n"
    " try:\n"
    "  if x.supportsService('com.sun.star.text.TextDocument'):\n"
    "   d=x; break\n"
    " except Exception:\n"
    "  pass\n")


def _wbox_python():
    """The interpreter wbox is installed under — it is not the system one."""
    explicit = os.environ.get("WBOX_PYTHON")
    if explicit:
        return explicit
    launcher = shutil.which("wbox-mcp")
    if launcher:
        with open(launcher, encoding="utf-8", errors="replace") as f:
            first = f.readline().strip()
        if first.startswith("#!"):
            return first[2:].split()[0]
    raise RuntimeError("wbox not found: install wbox-mcp or set WBOX_PYTHON")


# ── plumbing ─────────────────────────────────────────────────────────────

class Fail(Exception):
    """A check failed."""


class Harness:
    def __init__(self, port, uno_port, verbose=False, keep=False, wbox=False):
        self.port = port
        self.uno_port = uno_port
        self.verbose = verbose
        self.keep = keep
        self.wbox = wbox
        self.extra_config = ""
        self.vcl = os.environ.get("VCL") or "gtk3"
        self.wbox_config = None
        self._uno_python_path = None
        self.profile = tempfile.mkdtemp(prefix="nelson-smoke-")
        self.workdir = tempfile.mkdtemp(prefix="nelson-smoke-docs-")
        self.log_path = os.path.join(self.profile, "nelson.log")
        self.proc = None
        self._id = 0
        # Substrings of log errors a check provoked deliberately. Without
        # this the harness cannot test an error path at all: asserting a
        # clean log and asserting good error handling would contradict.
        self._expected_errors = []

    # -- lifecycle --------------------------------------------------

    def _profile_url(self):
        if os.name == "nt":
            return "file:///" + self.profile.replace("\\", "/")
        return "file://%s" % self.profile

    def _uno_python(self):
        """Choose an interpreter that can import pyuno when one is available."""
        if self._uno_python_path:
            return self._uno_python_path

        candidates = []
        chosen = os.environ.get("SOFFICE")
        if chosen:
            program_dir = os.path.dirname(chosen)
            candidates.extend([
                os.path.join(program_dir, "python.exe"),
                os.path.join(program_dir, "python"),
            ])
        candidates.append(sys.executable)
        candidates.extend([
            shutil.which("python3"),
            "/usr/bin/python3",
        ])

        seen = set()
        for candidate in candidates:
            if not candidate or candidate in seen or not os.path.isfile(candidate):
                continue
            seen.add(candidate)
            try:
                result = subprocess.run(
                    [candidate, "-c", "import uno"],
                    capture_output=True, timeout=10)
            except Exception:
                continue
            if result.returncode == 0:
                self._uno_python_path = candidate
                return candidate
        return sys.executable

    def oxt(self):
        for name in ("nelson.oxt",):
            p = os.path.join(ROOT, "build", name)
            if os.path.exists(p):
                return p
        raise Fail("no build/nelson.oxt — run `make build` first")

    def install(self):
        oxt = self.oxt()
        # The Windows payload is the one packaging mistake that survives a
        # green build, so check it here too rather than only at release.
        with zipfile.ZipFile(oxt) as z:
            if not any(n.startswith("plugin/lib/pysqlite3/") for n in z.namelist()):
                raise Fail("%s has no bundled pysqlite3 — it would fail on "
                           "Windows (run scripts/fetch_sqlite3.py)" % oxt)
        if self.wbox:
            # A GUI LibreOffice on a fresh profile opens the first-run wizard
            # and blocks. Seed before unopkg touches the profile, while the
            # registry file does not exist yet and nothing can be lost.
            self._run([sys.executable,
                       os.path.join(ROOT, "dev", "lo-wbox", "scripts",
                                    "seed_registry.py"), self.profile])
        unopkg = self._find("unopkg")
        self._run([unopkg, "add", "-f", oxt,
                   "-env:UserInstallation=%s" % self._profile_url()])

    def launch(self):
        soffice = self._find("soffice")
        if self.wbox:
            # VCL=kf6 runs LibreOffice's KDE interface instead of GTK3: window
            # activation completes later there, which is the only setup where
            # /health went stale after doc_open (GitHub #41).
            plugin = os.path.join(os.path.dirname(os.path.realpath(soffice)),
                                  "libvclplug_%slo.so" % self.vcl)
            if not os.path.exists(plugin):
                raise Fail("VCL=%s: %s is not installed" % (self.vcl, plugin))
            print("  interface: %s" % self.vcl)
        try:
            version = subprocess.run([soffice, "--version"], capture_output=True,
                                     text=True, timeout=60).stdout.strip()
        except Exception:
            version = "?"
        print("  %s (%s)" % (version or "LibreOffice: unknown version", soffice))
        env = dict(os.environ)
        env["NELSON_LOG_PATH"] = self.log_path
        # The config API lets checks tune behaviour settings live on this
        # throwaway instance. Settings that protect Nelson (the token first)
        # cannot go through it: check_auth_token restarts with them instead.
        env["NELSON_SET_CONFIG"] = (
            "core.log_level=DEBUG,http.port=%d,http.enable_config_api=true"
            % self.port) + self.extra_config
        cmd = [
            soffice, "--nologo", "--norestore", "--nolockcheck",
            "-env:UserInstallation=%s" % self._profile_url(),
            "--accept=socket,host=localhost,port=%d;urp;" % self.uno_port,
        ]
        if self.wbox:
            self._wbox_up(cmd, env)
        else:
            cmd.insert(1, "--headless")
            self.proc = subprocess.Popen(
                cmd, env=env, stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL)
        self._wait_healthy()

    def _wbox(self, action):
        ctl = os.path.join(ROOT, "scripts", "wbox_ctl.py")
        r = subprocess.run([_wbox_python(), ctl, action, self.wbox_config],
                           capture_output=True, text=True, timeout=120)
        if self.verbose or r.returncode != 0:
            print("    wbox %s: %s%s" % (action, r.stdout.strip(),
                                       r.stderr.strip()))
        return r

    def _wbox_up(self, cmd, env):
        # JSON is valid YAML, and it sidesteps quoting the ';' and ':' in the
        # soffice arguments. Only the variables Nelson reads are passed: wbox
        # builds the rest of the environment for the nested session itself.
        config = {
            "name": WBOX_INSTANCE,
            "compositor": "labwc",
            "screen": "1280x800",
            "input_backend": "hybrid",
            "app": {
                "command": cmd,
                "env": dict({k: env[k] for k in
                             ("NELSON_LOG_PATH", "NELSON_SET_CONFIG")},
                            SAL_USE_VCLPLUGIN=self.vcl),
            },
        }
        self.wbox_config = os.path.join(self.profile, "wbox.yaml")
        with open(self.wbox_config, "w", encoding="utf-8") as f:
            json.dump(config, f, indent=2)
        self._wbox("down")               # a previous run may have crashed
        if self._wbox("up").returncode != 0:
            raise Fail("wbox could not start the compositor")

    def _wait_healthy(self):
        deadline = time.time() + BOOT_TIMEOUT
        last = None
        while time.time() < deadline:
            try:
                with urllib.request.urlopen(
                        "http://localhost:%d/health" % self.port, timeout=3):
                    return
            except urllib.error.HTTPError as e:
                if e.code == 401:        # up, with an access token set
                    return
                last = e
                time.sleep(1)
            except Exception as e:                       # not up yet
                last = e
                time.sleep(1)
        raise Fail("server never answered /health on port %d within %ds (%s)"
                   % (self.port, BOOT_TIMEOUT, last))

    def relaunch(self, extra_config):
        """Restart LibreOffice on the same profile with more settings, as a
        user who changed them in Options and restarted would."""
        self._stop_process()
        self.extra_config = "," + extra_config
        self.launch()

    def _stop_process(self):
        if self.wbox and self.wbox_config:
            self._wbox("down")
            # A hung soffice.bin outlives the compositor that launched it.
            subprocess.run(["pkill", "-9", "-f",
                            "UserInstallation=file://%s" % self.profile],
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        if self.proc and self.proc.poll() is None:
            self.proc.terminate()
            try:
                self.proc.wait(timeout=20)
            except subprocess.TimeoutExpired:
                self.proc.kill()

    def stop(self):
        self._stop_process()
        if self.keep:
            print("\nkept: profile=%s docs=%s" % (self.profile, self.workdir))
            return
        for d in (self.profile, self.workdir):
            shutil.rmtree(d, ignore_errors=True)

    # -- talking to it ----------------------------------------------

    def rpc_at(self, path, method, params=None):
        self._id += 1
        body = json.dumps({"jsonrpc": "2.0", "id": self._id,
                           "method": method, "params": params or {}})
        req = urllib.request.Request(
            "http://localhost:%d%s" % (self.port, path),
            data=body.encode("utf-8"),
            headers={"Content-Type": "application/json",
                     "Accept": "application/json, text/event-stream"})
        with urllib.request.urlopen(req, timeout=60) as r:
            payload = json.loads(r.read().decode("utf-8"))
        if "error" in payload:
            raise Fail("%s -> %s" % (method, payload["error"]))
        return payload["result"]

    def rpc(self, method, params=None):
        return self.rpc_at("/mcp", method, params)

    def call(self, tool, _path="/mcp", **args):
        """Call a tool and return its parsed result."""
        res = self.rpc_at(_path, "tools/call", {"name": tool,
                                               "arguments": args})
        content = res.get("content") or []
        if not content:
            raise Fail("%s returned no content" % tool)
        return json.loads(content[0]["text"])

    def expect_error(self, substring):
        """Tolerate log errors containing *substring* for this run."""
        self._expected_errors.append(substring)

    def reset(self):
        """Close every open document.

        Checks must not inherit each other's documents: `doc_create` returns
        before the new document is necessarily the active one, so a leftover
        document from an earlier check can absorb the next call and make the
        run non-deterministic. A flaky check is worse than no check.
        """
        for _ in range(25):
            try:
                docs = self.call("doc_list_open").get("documents") or []
            except Fail:
                return
            if not docs:
                return
            try:
                self.call("doc_close", save=False)
            except Fail:
                return

    def tool_names(self):
        return {t["name"] for t in self.rpc("tools/list")["tools"]}

    def tool_names_at(self, path):
        return {t["name"] for t in self.rpc_at(path, "tools/list")["tools"]}

    def uno_record_changes(self):
        """Read RecordChanges per document straight from LibreOffice.

        Out-of-band on purpose: Nelson exposes no tool for this on Calc, and
        a tool answering about itself proves less than an outside look.
        Returns None when the uno module is unavailable.
        """
        script = (
            "import uno\n"
            "l=uno.getComponentContext()\n"
            "c=l.ServiceManager.createInstanceWithContext("
            "'com.sun.star.bridge.UnoUrlResolver',l).resolve("
            "'uno:socket,host=localhost,port=%d;urp;StarOffice.ComponentContext')\n"
            "d=c.ServiceManager.createInstanceWithContext("
            "'com.sun.star.frame.Desktop',c)\n"
            "e=d.getComponents().createEnumeration()\n"
            "out=[]\n"
            "while e.hasMoreElements():\n"
            "    doc=e.nextElement()\n"
            "    try: out.append([doc.getURL(), bool(doc.getPropertyValue('RecordChanges'))])\n"
            "    except Exception: pass\n"
            "import json; print(json.dumps(out))\n" % self.uno_port)
        try:
            r = subprocess.run([self._uno_python(), "-c", script],
                               capture_output=True, text=True, timeout=60)
        except Exception:
            return None
        if r.returncode != 0:
            return None
        try:
            return json.loads(r.stdout.strip().splitlines()[-1])
        except Exception:
            return None

    def uno_append_heading(self, url_suffix, text):
        """Append a Heading 1 to an open document, from outside Nelson.

        Stands in for the user typing in the GUI: Nelson's caches must see
        a change no tool made. Returns False when uno is unavailable.
        """
        script = (
            "import uno, sys\n"
            "l=uno.getComponentContext()\n"
            "c=l.ServiceManager.createInstanceWithContext("
            "'com.sun.star.bridge.UnoUrlResolver',l).resolve("
            "'uno:socket,host=localhost,port=%d;urp;StarOffice.ComponentContext')\n"
            "d=c.ServiceManager.createInstanceWithContext("
            "'com.sun.star.frame.Desktop',c)\n"
            "e=d.getComponents().createEnumeration()\n"
            "while e.hasMoreElements():\n"
            "    doc=e.nextElement()\n"
            "    if doc.getURL().endswith(%r):\n"
            "        t=doc.getText(); cur=t.createTextCursor(); cur.gotoEnd(False)\n"
            "        t.insertControlCharacter(cur, 0, False)\n"
            "        cur.setPropertyValue('ParaStyleName', 'Heading 1')\n"
            "        t.insertString(cur, %r, False)\n"
            "        print('ok'); sys.exit(0)\n"
            "print('missing'); sys.exit(2)\n" % (self.uno_port, url_suffix, text))
        try:
            r = subprocess.run([self._uno_python(), "-c", script],
                               capture_output=True, text=True, timeout=60)
        except Exception:
            return False
        return r.returncode == 0

    def uno_run(self, body):
        """Run *body* in a Python connected to LibreOffice over UNO.

        *body* sees ``desktop`` and prints one JSON line. Returns the parsed
        value, or None when uno is unavailable or the script failed.
        """
        script = (
            "import uno, json\n"
            "from com.sun.star.beans import PropertyValue\n"
            "l=uno.getComponentContext()\n"
            "c=l.ServiceManager.createInstanceWithContext("
            "'com.sun.star.bridge.UnoUrlResolver',l).resolve("
            "'uno:socket,host=localhost,port=%d;urp;StarOffice.ComponentContext')\n"
            "desktop=c.ServiceManager.createInstanceWithContext("
            "'com.sun.star.frame.Desktop',c)\n" % self.uno_port) + body
        self.uno_last_error = None
        try:
            r = subprocess.run([self._uno_python(), "-c", script],
                               capture_output=True, text=True, timeout=60)
            if r.returncode != 0:
                self.uno_last_error = (r.stderr.strip().splitlines() or ["?"])[-1]
                return None
            return json.loads(r.stdout.strip().splitlines()[-1])
        except Exception as e:
            self.uno_last_error = str(e)
            return None

    def set_config(self, key, value):
        """Change a setting live through /api/config (smoke enables it)."""
        req = urllib.request.Request(
            "http://localhost:%d/api/config" % self.port, method="POST",
            data=json.dumps({key: value}).encode())
        req.add_header("Content-Type", "application/json")
        with urllib.request.urlopen(req, timeout=30) as r:
            if r.status != 200:
                raise Fail("setting %s returned %s" % (key, r.status))

    def log_errors(self):
        if not os.path.exists(self.log_path):
            return ["no log written at %s" % self.log_path]
        with open(self.log_path, encoding="utf-8", errors="replace") as f:
            # UNO touched from a Nelson thread is a deadlock waiting to happen
            # (GitHub #35/#37, #2625): as fatal here as an error.
            errors = [l.rstrip() for l in f
                      if "[ERROR]" in l or "UNO off the main thread" in l]
        return [e for e in errors
                if not any(x in e for x in self._expected_errors)]

    def doc(self, name):
        return os.path.join(self.workdir, name)

    # -- helpers ----------------------------------------------------

    def _find(self, binary):
        # SOFFICE=/opt/libreoffice26.8/program/soffice tests another
        # LibreOffice installed next to the system one: its unopkg sits in
        # the same directory.
        chosen = os.environ.get("SOFFICE")
        if chosen:
            base = os.path.join(os.path.dirname(chosen), binary)
            candidates = [base]
            if os.name == "nt":
                candidates += [base + ext for ext in (".exe", ".com", ".bat")]
            for cand in candidates:
                if os.path.exists(cand):
                    return cand
            raise Fail("%s not found next to SOFFICE=%s" % (binary, chosen))
        found = shutil.which(binary)
        if found:
            return found
        for p in ("/usr/lib64/libreoffice/program/", "/usr/lib/libreoffice/program/",
                  "/opt/libreoffice/program/"):
            cand = os.path.join(p, binary)
            if os.path.exists(cand):
                return cand
        raise Fail("%s not found on PATH" % binary)

    def _run(self, cmd):
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=300)
        if r.returncode != 0:
            raise Fail("%s failed: %s" % (cmd[0], (r.stderr or r.stdout)[:400]))
        return r.stdout


# ── the checks ───────────────────────────────────────────────────────────

def check_handshake(h):
    """initialize advertises what clients rely on."""
    res = h.rpc("initialize", {"protocolVersion": "2024-11-05",
                               "capabilities": {},
                               "clientInfo": {"name": "smoke", "version": "0"}})
    caps = res.get("capabilities", {})
    if not caps.get("tools", {}).get("listChanged"):
        raise Fail("tools.listChanged is not advertised (#24) — clients will "
                   "cache the tool list and miss the Writer/Calc switch")
    version = res.get("serverInfo", {}).get("version")
    expected = _declared_version()
    if version != expected:
        raise Fail("server reports %r, plugin/version.py says %r"
                   % (version, expected))
    return "version %s, listChanged advertised" % version


def check_tools_listed(h):
    names = h.tool_names()
    if len(names) < 20:
        raise Fail("only %d tools advertised — discovery likely broke" % len(names))
    return "%d tools with no document open" % len(names)


def check_no_document_is_no_document(h):
    """#43: with nothing open, nothing is the active document.

    In the GUI the desktop's current component is then the Start Center
    (sfx2 BackingComp), which is not a document: /health advertised it as
    one, with a doc_id no tool could use, and the next call resolved to it
    and failed inside getURL. Headless has no Start Center, so the state
    only exists in the wbox run — LibreOffice is asked which component is
    current, so a pass here always says whether it was reached.
    """
    h.reset()
    current = h.uno_run(
        "c=desktop.getCurrentComponent()\n"
        "print(json.dumps([None, False] if c is None else "
        "[c.getImplementationName(), "
        "bool(c.supportsService('com.sun.star.document.OfficeDocument'))]))\n")
    h.tool_names()                 # tools/list refreshes /health's snapshot
    with urllib.request.urlopen(
            "http://localhost:%d/health" % h.port, timeout=5) as r:
        health = json.loads(r.read()).get("document") or {}
    if health.get("available") or health.get("doc_id"):
        raise Fail("/health advertises a document with nothing open: %s "
                   "(current component: %s)" % (health, current))
    info = h.call("doc_info")
    if info.get("code") != "no_document":
        raise Fail("doc_info with nothing open answers %s, not no_document"
                   % {k: info.get(k) for k in ("status", "code", "message")})
    docs = h.call("doc_list_open")
    if docs.get("count"):
        raise Fail("doc_list_open contradicts it: %s" % docs)
    if current is None:                    # uno unavailable, not an answer
        return ("/health and doc_info agree on nothing open; could not ask "
                "LibreOffice which component is current (%s)"
                % h.uno_last_error)
    name, is_document = current
    if is_document:
        raise Fail("a document is still current after reset: %s" % name)
    if name is None:
        return "nothing current (headless), /health and doc_info agree"
    return "%s is current, and is not a document" % name


def check_doc_type_filtering(h):
    """The tool list narrows to the active document."""
    h.reset()
    h.call("doc_create", doc_type="writer")
    writer = h.tool_names()
    h.call("doc_create", doc_type="calc")
    calc = h.tool_names()
    if "text_read" not in writer:
        raise Fail("Writer session does not advertise text_read")
    if "text_read" in calc:
        raise Fail("Calc session advertises the Writer-only text_read")
    if "calc_sheet" not in calc:
        raise Fail("Calc session does not advertise calc_sheet")
    return "writer=%d calc=%d, correctly filtered" % (len(writer), len(calc))


def check_open_documents_endpoint(h):
    """A custom endpoint can list the tools of every open document type.

    Its tool lines still narrow it, and edits to the endpoint list apply
    without a restart. With nothing open it must not fall back to all tools.
    """
    h.reset()
    path = "/mcp/smoke-both"
    h.set_config("mcp.custom_endpoints", json.dumps([{
        "name": "both", "path": path, "enabled": True,
        "open_documents": True,
        "tools": "doc_list_open\ntext_read\ncalc_*"}]))
    writer = h.call("doc_create", doc_type="writer")
    h.call("text_apply_range", target="full", content="Writer body")
    h.call("doc_create", doc_type="calc")
    problems = []
    names = h.tool_names_at(path)
    if "text_read" not in names or "calc_sheet" not in names:
        problems.append("both types not listed: %s" % sorted(names))
    if "text_set" in names:
        problems.append("the tool lines did not narrow it: text_set listed")
    if "text_read" in h.tool_names():
        problems.append("/mcp lists Writer tools while Calc is in front")
    doc_id = (writer.get("_resolved") or {}).get("doc_id") \
        or writer.get("doc_id")
    if doc_id:
        read = h.call("text_read", _path=path, _document="id:%s" % doc_id)
        if read.get("status") != "ok" or "Writer body" not in json.dumps(read):
            problems.append("text_read with _document answered %s" % read)
    # Reconfigure the same path live. Existing paths must be replaced without
    # an unregister gap, and the endpoint must advertise its new filter.
    h.set_config("mcp.custom_endpoints", json.dumps([{
        "name": "both", "path": path, "enabled": True,
        "open_documents": True, "tools": "doc_list_open"}]))
    refreshed = h.tool_names_at(path)
    if refreshed != {"doc_list_open"}:
        problems.append("same-path refresh kept stale tools: %s"
                        % sorted(refreshed))
    if h.call("doc_list_open", _path=path).get("status") != "ok":
        problems.append("same-path refreshed endpoint did not execute")
    h.set_config("mcp.custom_endpoints", "[]")
    try:
        h.rpc_at(path, "tools/list")
        problems.append("the endpoint outlived its removal")
    except Exception:
        pass
    if problems:
        raise Fail("; ".join(problems))
    return ("Writer and Calc tools listed together, narrowed by the tool "
            "lines; _document targets Writer; same-path filter refresh applies live")


def check_unknown_tool_error(h):
    """Unknown names return a structured tool error before doc resolution."""
    h.reset()
    result = h.call("nelson_tool_that_does_not_exist")
    if (result.get("status") != "error"
            or result.get("code") != "unknown_tool"
            or "nelson_tool_that_does_not_exist" not in result.get("message", "")):
        raise Fail("unknown tool returned %s" % result)
    h.call("doc_create", doc_type="writer")
    with_doc = h.call("nelson_tool_that_does_not_exist")
    if with_doc.get("code") != "unknown_tool":
        raise Fail("unknown tool with document returned %s" % with_doc)
    return "unknown name returns structured unknown_tool with and without a document"


def check_alias_still_resolves(h):
    """Renamed tools keep their former names callable but unadvertised (#11)."""
    h.reset()
    h.call("doc_create", doc_type="writer")
    names = h.tool_names()
    if "read_paragraphs" in names:
        raise Fail("the deprecated name read_paragraphs is being advertised")
    if "text_read" not in names:
        raise Fail("text_read is missing")
    h.call("text_insert", paragraph_index=0, text="alias check")
    old = h.call("read_paragraphs", start_index=0, count=1)
    if old.get("status") != "ok":
        raise Fail("deprecated alias read_paragraphs no longer works: %s" % old)
    return "old name callable, not advertised"


def check_mutation_classification(h):
    """Reads must not be treated as writes (#11).

    A misclassified read opens an undo context, burns an action id and — on
    older builds — switched change recording on. It is invisible unless you
    look for the action id, which is how it survived a release.
    """
    h.reset()
    h.call("doc_create", doc_type="writer")
    h.call("text_insert", paragraph_index=0, text="mutation check")
    offenders = []
    for tool, args in (("text_read", {"start_index": 0, "count": 1}),
                       ("nav_outline", {}),
                       ("doc_info", {}),
                       ("image_list", {}),
                       ("table_list", {})):
        if "_action_id" in h.call(tool, **args):
            offenders.append(tool)
    if offenders:
        raise Fail("read-only tools classified as mutations: %s"
                   % ", ".join(offenders))
    if "_action_id" not in h.call("text_insert", paragraph_index=0, text="x"):
        raise Fail("text_insert is not classified as a mutation")
    return "5 reads clean, write still tracked"


def check_round_trip(h):
    """Write, save, reopen, read back — checked against the file itself."""
    path = h.doc("round_trip.odt")
    h.reset()
    h.call("doc_create", doc_type="writer")
    h.call("text_insert", paragraph_index=0, text="ROUND TRIP MARKER")
    h.call("doc_save", path=path)
    if not os.path.exists(path):
        raise Fail("doc_save reported success but %s does not exist" % path)
    with zipfile.ZipFile(path) as z:                     # ground truth
        content = z.read("content.xml").decode("utf-8", "replace")
    if "ROUND TRIP MARKER" not in content:
        raise Fail("text is not in content.xml — saved file lost it")
    h.call("doc_close", save=False)
    h.call("doc_open", file_path=path)
    back = h.call("text_read", start_index=0, count=1)
    text = (back.get("paragraphs") or [{}])[0].get("text", "")
    if "ROUND TRIP MARKER" not in text:
        raise Fail("text did not survive the reopen: %r" % text)
    return "content.xml and reopen both carry the text"


def check_open_is_active(h):
    """#34: the document doc_open returns is the one the next call targets.

    Opened as the first document, so the Start Center is the current
    component when doc_open starts — the case that raced. The very next call
    names no document, exactly as braklo's failing sequence did.
    """
    path = h.doc("open_active.odt")
    h.reset()
    h.call("doc_create", doc_type="writer", path=path)
    h.reset()
    opened = h.call("doc_open", file_path=path)
    if opened.get("status") != "ok":
        raise Fail("doc_open failed: %s" % opened)
    # GitHub #41: /health answered from a snapshot that only tools/list
    # refreshed, so right after doc_open it named no document, or the
    # previous one. Ask it first, before any other call can repair it.
    with urllib.request.urlopen(
            "http://localhost:%d/health" % h.port, timeout=5) as r:
        health = json.loads(r.read()).get("document") or {}
    if health.get("doc_id") != opened.get("doc_id") or \
            health.get("doc_type") != "writer":
        raise Fail("/health after doc_open names %s, not the document just "
                   "opened (%s)" % ({k: health.get(k) for k in
                                     ("available", "doc_type", "doc_id")},
                                    opened.get("doc_id")))
    info = h.call("doc_info")
    if info.get("status") != "ok":
        raise Fail("call right after doc_open failed: %s" % info)
    want = opened.get("file_url")
    if info.get("file_url") != want:
        raise Fail("call right after doc_open targeted %r, not the document "
                   "just opened (%r)" % (info.get("file_url"), want))
    if "warning" in opened:
        raise Fail("doc_open says the document is not active: %s"
                   % opened["warning"])
    # One document per answer: _resolved used to name whatever was active
    # before the call, next to the new document's doc_id (#2626).
    resolved = (opened.get("_resolved") or {}).get("doc_id")
    if resolved is not None and resolved != opened.get("doc_id"):
        raise Fail("doc_open names two documents: doc_id %s, _resolved %s"
                   % (opened.get("doc_id"), resolved))
    closed = h.call("doc_close")
    if (closed.get("_resolved") or {}).get("doc_id") != info.get(
            "_resolved", {}).get("doc_id"):
        raise Fail("doc_close's _resolved is not the document it closed: %s"
                   % closed.get("_resolved"))
    return ("first opened document is the active one, /health names it; "
            "one document per answer")


def check_save_as_keeps_original(h):
    """save_document_as must not write through to the source file (#19)."""
    a, b = h.doc("original.odt"), h.doc("saved_as.odt")
    h.reset()
    h.call("doc_create", doc_type="writer")
    h.call("text_insert", paragraph_index=0, text="ORIGINAL")
    h.call("doc_save", path=a)
    before = _digest(a)
    h.call("doc_save_as", target_path=b)
    h.call("text_insert", paragraph_index=0, text="EDITED AFTER SAVE AS")
    h.call("doc_save")
    if _digest(a) != before:
        raise Fail("the original file changed after save_as + save — #19 is back")
    if not os.path.exists(b):
        raise Fail("save_as target %s was not written" % b)
    with zipfile.ZipFile(b) as z:
        if "EDITED AFTER SAVE AS" not in z.read("content.xml").decode("utf-8", "replace"):
            raise Fail("the edit did not land in the save_as target")
    return "original untouched, edit landed in the new file"


def check_doc_ids_distinct(h):
    """A copied file must not keep the original's doc_id (#20)."""
    a, b = h.doc("id_a.odt"), h.doc("id_b.odt")
    h.reset()
    h.call("doc_create", doc_type="writer")
    h.call("text_insert", paragraph_index=0, text="id test")
    h.call("doc_save", path=a)
    h.call("doc_close", save=False)
    shutil.copyfile(a, b)                                # byte-identical copy
    h.call("doc_open", file_path=a)
    h.call("doc_open", file_path=b)
    docs = h.call("doc_list_open").get("documents", [])
    ids = [d.get("doc_id") for d in docs if d.get("url")]
    if len(ids) != len(set(ids)):
        raise Fail("two open documents share a doc_id — #20 is back: %s" % ids)
    return "%d open documents, all ids distinct" % len(ids)


def check_recording_not_forced(h):
    """An MCP edit must not switch change recording on (#22)."""
    h.reset()
    h.call("doc_create", doc_type="calc")
    h.call("calc_write_range", start_cell="A1", values=[["recording check"]])
    state = h.uno_record_changes()
    if state is None:
        return "SKIPPED — uno module unavailable for the out-of-band check"
    on = [url or "(unsaved)" for url, rec in state if rec]
    if on:
        raise Fail("change recording was switched on by an MCP edit (#22): %s"
                   % ", ".join(on))
    return "checked %d documents via UNO, none forced into recording" % len(state)


def check_search_backends_agree(h):
    """Both search backends must see the same document (#28).

    The index used to cover body paragraphs only, so a caption inside a
    text frame was found by the direct scan and missed entirely by the
    index-backed search — which answered "nothing found" rather than
    "not covered".
    """
    h.reset()
    h.call("doc_create", doc_type="writer")
    h.call("text_insert", paragraph_index=0, text="body mentions Kilimanjaro")
    h.call("table_create", rows=2, cols=2, paragraph_index=0)
    tables = h.call("table_list").get("tables") or []
    if tables:
        h.call("table_write_cell", table_name=tables[0]["name"],
               cell="B2", value="Zanzibar")

    direct = h.call("text_search", pattern="Kilimanjaro", backend="direct")
    if not direct.get("count"):
        raise Fail("the direct backend cannot find body text")

    idx = h.call("text_search_fulltext", query="Kilimanjaro")
    if not idx.get("total_found"):
        raise Fail("the index backend missed body text the direct one found")

    if tables:
        cell = h.call("text_search_fulltext", query="Zanzibar")
        if not cell.get("total_found"):
            raise Fail("table cell text is not indexed (#28)")

    coverage = (idx.get("index") or {}).get("searched")
    if not coverage:
        raise Fail("the index no longer reports what it searched — an empty "
                   "result must be distinguishable from 'not covered'")
    return "both backends agree; index covers %s" % ", ".join(coverage)


def check_sheet_qualified_refs(h):
    """Cross-sheet references must resolve, and land on the named sheet (#30).

    The parser had no room for a sheet prefix, so every qualified reference
    was rejected and nothing but the active sheet could be addressed. The
    part worth guarding is not that it parses but that a qualified write
    goes to the named sheet and not the active one.
    """
    h.reset()
    h.call("doc_create", doc_type="calc")
    h.call("calc_sheet", action="create", sheet_name="Summary")
    h.call("calc_sheet", action="create", sheet_name="Data Sheet")

    h.call("calc_write_range", start_cell="Summary.B2", values=[["MARKER"]])

    for ref in ("Summary.B2", "Summary.B2:B2", "'Summary'.B2", "Summary!B2"):
        got = h.call("calc_read_range", range_name=ref)
        if got.get("status") != "ok":
            raise Fail("%s was rejected: %s" % (ref, got.get("error")))
        cell = got["result"][0][0]
        if cell.get("value") != "MARKER":
            raise Fail("%s read %r, expected MARKER — it resolved the wrong "
                       "sheet" % (ref, cell.get("value")))

    # The write must not have touched the active sheet.
    active = h.call("calc_read_range", range_name="B2")["result"][0][0]
    if active.get("value"):
        raise Fail("a sheet-qualified write also landed on the active sheet: "
                   "%r" % active.get("value"))

    # A quoted name with a space, and a chart over data on another sheet.
    h.call("calc_write_range", start_cell="'Data Sheet'.A1",
           values=[["a", 1], ["b", 2]])
    chart = h.call("calc_chart", action="create",
                   data_range="'Data Sheet'.A1:B2", chart_type="bar")
    if chart.get("status") != "ok":
        raise Fail("a chart over another sheet's data failed: %s" % chart)

    h.expect_error("No sheet named 'Nope'")
    bad = h.call("calc_read_range", range_name="Nope.A1")
    if bad.get("status") == "ok":
        raise Fail("an unknown sheet was accepted")
    return "4 syntaxes resolve, write stays on its sheet, cross-sheet chart ok"


def check_origin_rejected(h):
    """A browser page must not be able to drive LibreOffice.

    The server binds to localhost, which protects nothing by itself: a page
    the user happens to be visiting can POST to the MCP endpoint. What stops
    it is Origin validation plus never answering `Allow-Origin: *`, which the
    MCP Streamable HTTP spec requires. A unit test cannot see this — it is a
    property of the real HTTP response.
    """
    url = "http://localhost:%d/mcp" % h.port
    evil = "https://evil.example"
    body = json.dumps({"jsonrpc": "2.0", "id": 9001,
                       "method": "tools/list", "params": {}}).encode("utf-8")

    def send(method, origin):
        req = urllib.request.Request(url, method=method)
        if method == "POST":
            req.data = body
            req.add_header("Content-Type", "application/json")
            req.add_header("Accept", "application/json, text/event-stream")
        if origin:
            req.add_header("Origin", origin)
        try:
            with urllib.request.urlopen(req, timeout=30) as r:
                return r.status, r.headers
        except urllib.error.HTTPError as e:
            return e.code, e.headers

    status, headers = send("POST", evil)
    if status != 403:
        raise Fail("POST from %s returned %s, expected 403" % (evil, status))
    if headers.get("Access-Control-Allow-Origin"):
        raise Fail("refused origin still got Allow-Origin: %s"
                   % headers.get("Access-Control-Allow-Origin"))

    pre_status, pre_headers = send("OPTIONS", evil)
    if pre_status != 403:
        raise Fail("preflight from %s returned %s, expected 403"
                   % (evil, pre_status))
    if pre_headers.get("Access-Control-Allow-Origin"):
        raise Fail("refused preflight still got Allow-Origin")

    # The contrast that matters: an MCP client sends no Origin and is fine.
    ok_status, ok_headers = send("POST", None)
    if ok_status != 200:
        raise Fail("POST without Origin returned %s, expected 200" % ok_status)
    if ok_headers.get("Access-Control-Allow-Origin") == "*":
        raise Fail("server still answers Allow-Origin: *")

    h.expect_error("Rejected")
    return "browser origin refused (403), MCP client unaffected"


def check_session_semantics(h):
    """#38: a restarted server must tell clients to re-initialize.

    A session id from before a LibreOffice restart used to get 409, which no
    client acts on — so every client stayed silently dead. The Streamable HTTP
    spec makes 404 the signal a client MUST answer with a fresh initialize.
    """
    url = "http://localhost:%d/mcp" % h.port
    stale = "00000000-dead-beef-0000-000000000000"

    def send(method, session, rpc_method=None):
        req = urllib.request.Request(url, method=method)
        if rpc_method:
            req.data = json.dumps({"jsonrpc": "2.0", "id": 9002,
                                   "method": rpc_method,
                                   "params": {}}).encode("utf-8")
            req.add_header("Content-Type", "application/json")
            req.add_header("Accept", "application/json, text/event-stream")
        if session:
            req.add_header("Mcp-Session-Id", session)
        try:
            with urllib.request.urlopen(req, timeout=30) as r:
                return r.status
        except urllib.error.HTTPError as e:
            return e.code

    status = send("POST", stale, "tools/list")
    if status != 404:
        raise Fail("stale session on tools/list returned %s, expected 404 "
                   "(clients only re-initialize on 404)" % status)

    # The recovery the 404 asks for has to actually work on the same URL.
    status = send("POST", stale, "initialize")
    if status != 200:
        raise Fail("initialize carrying a stale session returned %s, "
                   "expected 200" % status)

    # One session id serves every client: DELETE must not pretend to end it.
    status = send("DELETE", stale)
    if status != 405:
        raise Fail("DELETE /mcp returned %s, expected 405" % status)

    return "stale session 404, re-initialize 200, DELETE 405"


def check_auth_token(h):
    """The access token cannot be changed through the config API, and once
    set it keeps out whoever does not carry it.

    Settings that protect Nelson are reserved to Options, so the token is
    set the way a user does: in the configuration, then LibreOffice restarts.
    Runs last (before the log check) and leaves the token set.
    """
    base = "http://localhost:%d" % h.port
    token = "smoke-%s" % os.urandom(8).hex()
    body = json.dumps({"jsonrpc": "2.0", "id": 9003, "method": "tools/list",
                       "params": {}}).encode("utf-8")

    def send(path, authorization=None, method="POST", data=body):
        req = urllib.request.Request(base + path, method=method)
        if data is not None:
            req.data = data
            req.add_header("Content-Type", "application/json")
            req.add_header("Accept", "application/json, text/event-stream")
        if authorization:
            req.add_header("Authorization", authorization)
        try:
            with urllib.request.urlopen(req, timeout=30) as r:
                return r.status, json.loads(r.read() or b"{}")
        except urllib.error.HTTPError as e:
            return e.code, json.loads(e.read() or b"{}")

    status, answer = send("/api/config", data=json.dumps(
        {"writer.max_content_chars": 60000, "http.auth_token": token,
         "launcher.terminal": "sh"}).encode())
    if status != 403 or answer.get("refused") != ["http.auth_token",
                                                  "launcher.terminal"]:
        raise Fail("the config API should refuse reserved settings with 403: "
                   "%s %s" % (status, answer))
    status, answer = send("/api/config?key=writer.max_content_chars",
                          method="GET", data=None)
    if answer.get("value") == 60000:
        raise Fail("a refused batch still wrote its allowed settings")
    if send("/mcp")[0] != 200:
        raise Fail("default configuration should need no token")

    h.relaunch("http.auth_token=%s" % token)
    bearer = "Bearer %s" % token
    results = {
        "no token": send("/mcp")[0],
        "wrong token": send("/mcp", "Bearer wrong")[0],
        "bearer": send("/mcp", bearer)[0],
        "query token": send("/mcp?token=%s" % token)[0],
        "health, no token": send("/health", method="GET", data=None)[0],
    }
    expected = {"no token": 401, "wrong token": 401, "bearer": 200,
                "query token": 200, "health, no token": 401}
    wrong = {k: v for k, v in results.items() if v != expected[k]}
    if wrong:
        raise Fail("with a token set: %s (expected %s)"
                   % (wrong, {k: expected[k] for k in wrong}))
    status, answer = send("/api/config?key=http.auth_token", bearer,
                          method="GET", data=None)
    if status != 200 or answer.get("value") != "***":
        raise Fail("the config API showed the token instead of masking it: "
                   "%s %s" % (status, answer))
    h.expect_error("Rejected unauthenticated")
    h.expect_error("Config API refused reserved settings")
    return "reserved settings refused (403, nothing written); token: 401 " \
           "without it, 200 with header or ?token=, masked when read"


def check_heading_bookmarks(h):
    """#2644: navigation's _mcp_ bookmarks obey writer.nav.heading_bookmarks.

    For each value, navigate a saved document, then save it again and look
    inside the file. Navigation must never mark the document modified, and
    only `keep` may leave _mcp_ bookmarks in content.xml.
    """
    base = "http://localhost:%d" % h.port
    html = "<h1>One</h1><p>a</p><h2>Two</h2><p>b</p><h1>Three</h1><p>c</p>"

    def set_mode(value):
        req = urllib.request.Request(
            base + "/api/config", method="POST",
            data=json.dumps({"writer.nav.heading_bookmarks": value}).encode())
        req.add_header("Content-Type", "application/json")
        with urllib.request.urlopen(req, timeout=30) as r:
            if r.status != 200:
                raise Fail("setting heading_bookmarks returned %s" % r.status)

    def bookmarks(tree):
        return [c.get("bookmark") for c in tree.get("children", [])]

    seen = {}
    try:
        for mode in ("strip_on_save", "keep", "off"):
            set_mode(mode)
            path = h.doc("bookmarks_%s.odt" % mode)
            h.reset()
            h.call("doc_create", doc_type="writer", path=path)
            h.call("text_apply_range", target="full", content=html)
            h.call("doc_save")
            if h.call("doc_info").get("is_modified"):
                raise Fail("%s: document still modified right after saving"
                           % mode)
            first = bookmarks(h.call("nav_tree"))
            if h.call("doc_info").get("is_modified"):
                raise Fail("%s: navigating marked the document modified"
                           % mode)
            if mode == "off":
                if any(first):
                    raise Fail("off: nav_tree created bookmarks %s" % first)
            elif not all(first):
                raise Fail("%s: headings got no bookmark: %s" % (mode, first))
            h.call("text_insert", paragraph_index=1, text="edit")
            h.call("doc_save")
            with zipfile.ZipFile(path) as z:
                in_file = z.read("content.xml").decode("utf-8", "replace") \
                    .count('text:name="_mcp_')
            after = bookmarks(h.call("nav_tree"))
            if h.call("doc_info").get("is_modified"):
                raise Fail("%s: document modified after save + navigation"
                           % mode)
            if mode != "off" and after != first:
                raise Fail("%s: bookmark names changed across a save: %s -> %s"
                           % (mode, first, after))
            h.call("doc_close", save=False)
            want_in_file = 3 if mode == "keep" else 0
            if in_file != want_in_file:
                raise Fail("%s: %d _mcp_ bookmark(s) in the saved file, "
                           "expected %d" % (mode, in_file, want_in_file))
            seen[mode] = in_file
    finally:
        set_mode("strip_on_save")
    return "in file: %s; never modified, names stable across saves" % seen


def check_calc_sheet_targets(h):
    """Writes and charts go where the caller said (#31, #32, #33).

    #33: a prefix that disagrees with sheet_name is refused on the write
    paths too, an unknown sheet lists the real ones, and a single-cell read
    echoes a clean address. #31: a chart lands on the active sheet (or
    sheet_name), whatever sheet its data is on. #32: charts on two sheets get
    distinct names instead of an empty error.
    """
    h.reset()
    h.call("doc_create", doc_type="calc")
    h.call("calc_sheet", action="create", sheet_name="Summary")
    h.call("calc_sheet", action="create", sheet_name="Data Sheet")
    h.call("calc_write_range", start_cell="'Data Sheet'.A1",
           values=[["a", 1], ["b", 2], ["c", 3]])

    clash = h.call("calc_write_range", start_cell="Summary.B4",
                   values=[["CONFLICT"]], sheet_name="Data Sheet")
    if clash.get("status") == "ok":
        raise Fail("#33: calc_write_range accepted a prefix that disagrees "
                   "with sheet_name")
    for sheet in ("Summary", "Data Sheet"):
        got = h.call("calc_read_range", range_name="'%s'.B4" % sheet)
        if got["result"][0][0].get("value"):
            raise Fail("#33: the refused write still landed on %s" % sheet)
    note = h.call("calc_comment", action="add", cell="Summary.C2",
                  text="conflict", sheet_name="Data Sheet")
    if note.get("status") == "ok":
        raise Fail("#33: calc_comment accepted a prefix that disagrees with "
                   "sheet_name")
    if not note.get("message"):
        raise Fail("#33: calc_comment's error has no message (only error): "
                   "%s" % note)
    missing = h.call("calc_write_range", start_cell="Nope.A1", values=[["x"]])
    if "Available" not in json.dumps(missing):
        raise Fail("#33: an unknown sheet on write does not list the sheets: "
                   "%s" % missing)
    addr = h.call("calc_read_range", range_name="'Data Sheet'.B2")
    if addr["result"][0][0].get("address") != "B2":
        raise Fail("#33: single-cell read echoes %r, expected 'B2'"
                   % addr["result"][0][0].get("address"))

    h.call("calc_sheet", action="switch", sheet_name="Summary")
    first = h.call("calc_chart", action="create", chart_type="bar",
                   data_range="'Data Sheet'.A1:B3", position="D1")
    if first.get("status") != "ok":
        raise Fail("#31: cross-sheet chart failed: %s" % first)

    def names(sheet):
        listed = h.call("calc_chart", action="list", sheet_name=sheet)
        return [c["name"] for c in listed.get("charts", [])]

    if names("Summary") != [first.get("chart_name")] or names("Data Sheet"):
        raise Fail("#31: chart over 'Data Sheet' data should be on the active "
                   "sheet Summary only; got Summary=%s, Data Sheet=%s"
                   % (names("Summary"), names("Data Sheet")))

    second = h.call("calc_chart", action="create", chart_type="line",
                    data_range="A1:B3", sheet_name="Data Sheet")
    if second.get("status") != "ok":
        raise Fail("#32: a chart on a second sheet failed: %s" % second)
    if second.get("chart_name") == first.get("chart_name"):
        raise Fail("#32: both charts are named %s" % first.get("chart_name"))
    if names("Data Sheet") != [second.get("chart_name")]:
        raise Fail("#31: sheet_name did not place the chart: Data Sheet=%s"
                   % names("Data Sheet"))
    # A freed name is used again (GitHub #32 follow-up): the lowest free
    # number, not one past the count.
    h.call("calc_chart", action="delete", chart_name=first.get("chart_name"),
           sheet_name="Summary")
    third = h.call("calc_chart", action="create", chart_type="bar",
                   data_range="'Data Sheet'.A1:B3", sheet_name="Summary")
    if third.get("chart_name") != first.get("chart_name"):
        raise Fail("#32: the freed name %s was not reused (got %s)"
                   % (first.get("chart_name"), third.get("chart_name")))
    h.expect_error("No sheet named 'Nope'")
    return ("conflicts refused with a message, sheets listed, clean "
            "address; charts on the sheet asked for, names %s/%s, freed "
            "name reused"
            % (first.get("chart_name"), second.get("chart_name")))


def check_close_reports_truth(h):
    """doc_close closes the document it is aimed at, and says which (#36).

    Aimed at a document that is not the active one, it must close that one
    and leave the active one open; and it must never report ok for a
    document it did not close.
    """
    a, b = h.doc("close_a.odt"), h.doc("close_b.odt")
    h.reset()
    h.call("doc_create", doc_type="writer", path=a)
    h.call("doc_create", doc_type="writer", path=b)
    h.call("doc_open", file_path=a)                  # A active, B behind

    closed = h.call("doc_close", _document="path:%s" % b)
    if closed.get("status") != "ok":
        raise Fail("closing B failed: %s" % closed)
    closed_url = (closed.get("closed") or {}).get("url") or ""
    if not closed_url.endswith("close_b.odt"):
        raise Fail("doc_close does not say it closed B: %s" % closed)
    urls = [d.get("url") or "" for d in
            h.call("doc_list_open").get("documents", [])]
    if any(u.endswith("close_b.odt") for u in urls):
        raise Fail("B is still open after doc_close reported closing it")
    if not any(u.endswith("close_a.odt") for u in urls):
        raise Fail("doc_close aimed at B closed A instead: open=%s" % urls)

    again = h.call("doc_close", _document="path:%s" % b)
    if again.get("status") == "ok":
        raise Fail("closing an already closed document reported ok: %s"
                   % again)
    return "closed the document aimed at, said so, refused a second close"


def check_heading_content_duplicates(h):
    """nav_heading_content reads the heading asked for, not its namesake.

    It used to walk to the heading by path and then look its title up again,
    so the second "Notes" section returned the first one's text (#2626).
    """
    h.reset()
    h.call("doc_create", doc_type="writer")
    h.call("text_apply_range", target="full", content=(
        "<h1>Chapter 1</h1><h2>Notes</h2><p>first notes</p>"
        "<h1>Chapter 2</h1><h2>Notes</h2><p>second notes</p>"))
    out = h.call("nav_outline").get("outline", [])
    try:
        second = out[1]["children"][0]
    except (IndexError, KeyError):
        raise Fail("unexpected outline: %s" % out)
    if second.get("path") != "2.1" or second.get("para_index") is None:
        raise Fail("nav_outline gives no usable path/para_index: %s" % second)
    got = h.call("nav_heading_content", heading_path=second["path"])
    text = " ".join(got.get("paragraphs", []))
    if "second notes" not in text or "first notes" in text:
        raise Fail("path %s returned %r — the other 'Notes' section"
                   % (second["path"], text))
    amb = h.call("nav_heading_content", heading_path="Notes")
    if amb.get("status") == "ok" or "2.1" not in json.dumps(amb):
        raise Fail("an ambiguous title should list the paths: %s" % amb)
    return "path 2.1 reads the second 'Notes'; ambiguous title lists paths"


def check_caches_follow_the_document(h):
    """Caches serve the right document and see edits made outside Nelson.

    The paragraph cache was keyed by the id() of pyuno proxies, which
    Python reuses, and no change ever reached the heading-tree and
    search-index caches (#2642). Churn through documents, then check a
    fresh one is read correctly, and that an edit made over UNO — as the
    user would in the GUI — shows up in nav_tree and the full-text index.
    """
    h.reset()
    for i in range(30):
        h.call("doc_create", doc_type="writer")
        h.call("text_insert", paragraph_index=0, text="churn %d decoy" % i)
        h.call("text_search", pattern="decoy")
        h.call("doc_close")
    h.call("doc_create", doc_type="writer")
    h.call("text_apply_range", target="full",
           content="<p>needle one</p><p>hay</p><p>needle two</p>")
    found = h.call("text_search", pattern="needle").get("count")
    if found != 2:
        raise Fail("after 30 open/close cycles, text_search counts %r "
                   "'needle', expected 2" % found)
    if h.call("text_search", pattern="decoy").get("count"):
        raise Fail("text_search found a closed document's text")

    path = h.doc("outside_edit.odt")
    h.call("doc_create", doc_type="writer", path=path)
    h.call("text_apply_range", target="full",
           content="<h1>Inside</h1><p>written by a tool</p>")
    h.call("doc_save")
    before = [c.get("text") for c in h.call("nav_tree").get("children", [])]
    h.call("text_search_fulltext", query="written")         # build the index
    if not h.uno_append_heading("outside_edit.odt", "Outsider Zebra"):
        return "SKIPPED — uno module unavailable for the out-of-band edit"
    after = [c.get("text") for c in h.call("nav_tree").get("children", [])]
    if "Outsider Zebra" not in [(t or "").strip() for t in after]:
        raise Fail("nav_tree still serves the tree from before an outside "
                   "edit: before %s, after %s" % (before, after))
    hits = h.call("text_search_fulltext", query="zebra").get("total_found")
    if not hits:
        raise Fail("the full-text index missed an edit made outside Nelson")
    return "30 doc churn: counts right; outside edit seen by nav_tree and index"


def check_search_reports_styles(h):
    """Search and read say which style a paragraph has, and filter on it.

    A table of contents repeats every chapter title in body text: without
    the style an agent cannot tell the entry from the heading, and restyles
    both (#2642).
    """
    h.reset()
    h.call("doc_create", doc_type="writer")
    h.call("text_apply_range", target="full", content=(
        "<p>CHAPTER 1. Loomings.</p><p>CHAPTER 2. The Carpet-Bag.</p>"
        "<h1>CHAPTER 1. Loomings.</h1><p>Call me Ishmael.</p>"
        "<h1>CHAPTER 2. The Carpet-Bag.</h1><p>I stuffed a shirt.</p>"))
    hits = h.call("text_search", pattern="CHAPTER [0-9]+\\.", regex=True,
                  max_results=10).get("matches", [])
    styles = sorted({m.get("style") or "" for m in hits})
    if len(hits) != 4 or len(styles) != 2 or not all(styles):
        raise Fail("expected 4 matches in 2 named styles, got %s"
                   % [(m.get("paragraph_index"), m.get("style")) for m in hits])
    heading = next(st for st in styles if "1" in st)
    toc = next(st for st in styles if st != heading)
    only = h.call("text_search", pattern="CHAPTER", style=heading.lower())
    if only.get("count") != 2 or any(m.get("style") != heading
                                     for m in only.get("matches", [])):
        raise Fail("style=%r did not keep just the headings: %s"
                   % (heading, only))
    skip = h.call("text_search", pattern="CHAPTER", exclude_style=toc)
    if skip.get("count") != 2:
        raise Fail("exclude_style=%r left %s matches" % (toc, skip.get("count")))
    read = h.call("text_read", start_index=2, count=1).get("paragraphs", [])
    if not read or read[0].get("style") != heading:
        raise Fail("text_read does not report the style: %s" % read)
    return "styles %s told apart; style and exclude_style filter" % styles


def check_style_set(h):
    """style_set changes a style, reports before/after, and it is saved (#2647).

    "Change the font of the body text" had no tool at all: styles were
    read-only.
    """
    path = h.doc("styled.odt")
    h.reset()
    h.call("doc_create", doc_type="writer", path=path)
    h.call("text_apply_range", target="full",
           content="<h1>Title</h1><p>Body text to restyle.</p>")
    body = h.call("text_read", start_index=1, count=1)["paragraphs"][0]
    style = body.get("style")
    changed = h.call("style_set", style_name=style, properties={
        "font_name": "Liberation Serif", "font_size": 13, "bold": True,
        "align": "justify", "space_after": 3})
    if changed.get("status") != "ok":
        raise Fail("style_set on %r failed: %s" % (style, changed))
    after = changed.get("after", {})
    want = {"font_name": "Liberation Serif", "font_size": 13.0, "bold": True,
            "align": "justify", "space_after": 3.0}
    if after != want:
        raise Fail("style_set after=%s, expected %s" % (after, want))
    info = h.call("style_info", style_name=style, family="ParagraphStyles")
    if info.get("CharFontName") != "Liberation Serif":
        raise Fail("style_info does not see the new font: %s" % info)
    h.call("doc_save")
    with zipfile.ZipFile(path) as z:
        styles_xml = z.read("styles.xml").decode("utf-8", "replace")
    if 'style:font-name="Liberation Serif"' not in styles_xml:
        raise Fail("the saved styles.xml does not carry the new font")

    bad = h.call("style_set", style_name=style, properties={"align": "middle"})
    if bad.get("status") == "ok" or "left" not in json.dumps(bad):
        raise Fail("an invalid value was not refused with the choices: %s"
                   % bad)
    missing = h.call("style_set", style_name="Text bodyy",
                     properties={"bold": True})
    if missing.get("code") != "style_not_found" or not missing.get("similar"):
        raise Fail("a misspelt style gave no suggestion: %s" % missing)
    odd = h.call("style_set", style_name=style,
                 properties={"font_name": "No Such Font Nelson"})
    if odd.get("status") != "ok":
        raise Fail("an unknown font was refused instead of warned: %s" % odd)
    warned = "warning" in odd
    return "%r restyled and saved; bad value and misspelt name refused; " \
           "unknown font %s" % (style, "warned" if warned
                                else "not warned (font list unavailable)")


def check_style_set_extras(h):
    """style_set handles style-level indents and CellStyles borders/padding."""
    h.reset()
    h.call("doc_create", doc_type="writer")
    h.call("text_apply_range", target="full", content=(
        "<p>Body.</p><table><tr><td>A1</td><td>B1</td></tr></table>"))

    changed = h.call("style_set", style_name="Text body", properties={
        "indent_before_text": 7.51, "indent_first_line": -7.51,
        "same_style_no_space": True, "activate_page": True})
    if changed.get("status") != "ok":
        raise Fail("style_set indent on Text body failed: %s" % changed)
    want = {"indent_before_text": 7.51, "indent_first_line": -7.51,
            "same_style_no_space": True, "activate_page": True}
    if changed.get("after") != want:
        raise Fail("style_set indent after=%s, expected %s"
                   % (changed.get("after"), want))

    para_read = h.uno_run(
        FIND_WRITER_DOC +
        "s=d.getStyleFamilies().getByName('ParagraphStyles').getByName("
        "'Text body')\n"
        "print(json.dumps([s.getPropertyValue('ParaLeftMargin'),"
        "s.getPropertyValue('ParaFirstLineIndent'),"
        "s.getPropertyValue('ParaContextMargin'),"
        "s.getPropertyValue('ParaRegisterModeActive')]))\n")
    if para_read is None:
        return "SKIPPED — out-of-band UNO failed: %s" % h.uno_last_error
    # UNO margins are in 1/100 mm: 7.51 mm reads back as 751. The last two
    # values are booleans, not 0/1 ints, hence the identity comparisons below.
    if (abs(para_read[0] - 751) > 5 or abs(para_read[1] + 751) > 5
            or para_read[2] is not True or para_read[3] is not True):
        raise Fail("style-level indents in the live style: %s" % para_read)

    listed_styles = h.call("style_list", family="CellStyles")
    if not isinstance(listed_styles, dict):
        raise Fail("style_list returned %r" % (listed_styles,))
    names = listed_styles.get("styles") or []
    if not names:
        raise Fail("no CellStyles available: %s" % names)
    cell_name = names[0]["name"]
    cell = h.call("style_set", style_name=cell_name, family="CellStyles",
                  properties={
                      "border": {"top": {"width_mm": 0.5,
                                         "color": "#ff0000",
                                         "line_style": "dashed"}},
                      "padding": {"top": 2},
                      "cell_background": "#12AB34"})
    if cell.get("status") != "ok":
        raise Fail("style_set on CellStyle %r failed: %s" % (cell_name, cell))
    after = cell.get("after") or {}
    # Writer rounds mm through twips: 0.5 mm can read back as 0.49 mm.
    border_top = (after.get("border") or {}).get("top") or {}
    if (border_top.get("color") != "#FF0000"
            or border_top.get("line_style") != "dashed"
            or abs(border_top.get("width_mm", -1) - 0.5) > 0.05):
        raise Fail("cell border read back as %s" % after.get("border"))
    padding = after.get("padding") or {}
    if abs(padding.get("top", -1) - 2.0) > 0.05 or set(padding) != {"top"}:
        raise Fail("cell padding read back as %s" % after.get("padding"))
    if after.get("cell_background") != "#12AB34":
        raise Fail("cell background read back as %s"
                   % after.get("cell_background"))

    # Read the live CellStyle over UNO, not the tool's own answer.
    cell_read = h.uno_run(
        FIND_WRITER_DOC +
        "s=d.getStyleFamilies().getByName('CellStyles').getByName(%r)\n"
        "b=s.getPropertyValue('TopBorder')\n"
        "print(json.dumps([b.LineWidth, b.Color, b.LineStyle,"
        "s.getPropertyValue('TopBorderDistance'),"
        "s.getPropertyValue('BackColor')]))\n" % cell_name)
    if cell_read is None:
        return "SKIPPED — out-of-band UNO failed: %s" % h.uno_last_error
    # UNO distances are in 1/100 mm (50 = 0.5 mm border, 200 = 2 mm padding);
    # LineStyle 2 is DASHED and BackColor is an integer RGB value.
    if (abs(cell_read[0] - 50) > 5 or cell_read[1] != 0xFF0000
            or cell_read[2] != 2 or abs(cell_read[3] - 200) > 5
            or cell_read[4] != 0x12AB34):
        raise Fail("live CellStyle border/padding/background: %s" % cell_read)

    bad = h.call("style_set", style_name="Text body",
                 properties={"border": {"top": {"width_mm": 1}}})
    if bad.get("status") == "ok" or "not settable" not in json.dumps(bad):
        raise Fail("border on a paragraph style was not refused: %s" % bad)
    bad = h.call("style_set", style_name=cell_name, family="CellStyles",
                 properties={"border": {"top": {"line_style": "wavy"}}})
    if bad.get("status") == "ok" or "line_style" not in json.dumps(bad):
        raise Fail("an invalid line style was not refused: %s" % bad)
    return "style indents and CellStyle border/padding/background verified by UNO"


def check_tab_stops(h):
    """text_tab_stops writes real ParaTabStops, readable outside Nelson."""
    h.reset()
    h.call("doc_create", doc_type="writer")
    h.call("text_apply_range", target="full",
           content="<p>Alpha.</p><p>Beta.</p>")
    def summary(stops):
        # Writer rounds mm through twips: 60 mm reads back as 60.01 mm.
        return [(round(x["position_mm"], 1), x["align"], x["fill_char"])
                for x in stops]

    set_result = h.call(
        "text_tab_stops", paragraph_index=0, action="set",
        tabs=[{"position_mm": 60, "align": "right", "fill_char": "."},
              {"position_mm": 20, "align": "left"}])
    if set_result.get("status") != "ok":
        raise Fail("text_tab_stops set failed: %s" % set_result)
    if summary(set_result.get("after", [])) != [
            (20.0, "left", " "), (60.0, "right", ".")]:
        raise Fail("text_tab_stops set gave %s" % set_result)

    # Read the live document through UNO, not through the tool's own answer.
    read = h.uno_run(
        "e=desktop.getCurrentComponent().getText().createEnumeration()\n"
        "p=e.nextElement()\n"
        "raw=p.getPropertyValue('ParaTabStops')\n"
        "out=[[t.Position, getattr(t.Alignment,'value',str(t.Alignment)),"
        "getattr(t.FillChar,'value',t.FillChar)] for t in raw]\n"
        "print(json.dumps(out))\n")
    if read is None:
        return "SKIPPED — uno module unavailable for the out-of-band check"
    # UNO tab positions are in 1/100 mm (2000 = 20 mm); Alignment reads as an
    # enum name, not the lowercase string the tool accepts.
    if (len(read) != 2 or abs(read[0][0] - 2000) > 5
            or read[0][1] != "LEFT" or abs(read[1][0] - 6000) > 5
            or read[1][1] != "RIGHT" or read[1][2] != "."):
        raise Fail("ParaTabStops in the live document are %s" % read)

    added = h.call("text_tab_stops", paragraph_index=0, action="add",
                   tabs=[{"position_mm": 100, "align": "center"}])
    if summary(added.get("after", [])) != [
            (20.0, "left", " "), (60.0, "right", "."),
            (100.0, "center", " ")]:
        raise Fail("add did not append a sorted stop: %s" % added)
    removed = h.call("text_tab_stops", paragraph_index=0, action="remove",
                     index=1)
    if summary(removed.get("after", [])) != [
            (20.0, "left", " "), (100.0, "center", " ")]:
        raise Fail("remove used the wrong 0-based index: %s" % removed)

    before = h.uno_record_changes()
    got = h.call("text_tab_stops", paragraph_index=0, action="get")
    after = h.uno_record_changes()
    if summary(got.get("after", [])) != [
            (20.0, "left", " "), (100.0, "center", " ")]:
        raise Fail("get did not report the remaining stops: %s" % got)
    if before is not None and after is not None and any(v for _, v in after):
        raise Fail("a read turned on change recording: %s" % after)
    bad = h.call("text_tab_stops", paragraph_index=0, action="remove",
                 index=9)
    if bad.get("status") == "ok" or "out of range" not in json.dumps(bad):
        raise Fail("an out-of-range index was not refused: %s" % bad)
    return "set/add/remove/get round-trip; UNO saw the same ParaTabStops"


def check_numbering_position(h):
    """text_numbering_position edits a style's rules, seen from outside."""
    h.reset()
    h.call("doc_create", doc_type="writer")
    h.call("text_apply_range", target="full",
           content="<p>One.</p><p>Two.</p>")
    h.call("text_numbering", paragraph_index=0, action="apply",
           style="Numbering 123", level=0)
    applied = h.call(
        "text_numbering_position", style="Numbering 123", level=0,
        action="apply", position={
            "aligned_at_mm": 6.4, "alignment": "end",
            "followed_by": "space", "tab_stop_at_mm": 25.4,
            "indent_at_mm": 12.7})
    if applied.get("status") != "ok":
        raise Fail("text_numbering_position apply failed: %s" % applied)
    after = applied.get("after") or {}
    if after.get("alignment") != "end" or after.get("followed_by") != "space":
        raise Fail("apply reported the wrong enums: %s" % after)
    for key, want in (("aligned_at_mm", 6.4), ("tab_stop_at_mm", 25.4),
                      ("indent_at_mm", 12.7)):
        if abs(after.get(key, -1) - want) > 0.1:
            raise Fail("apply reported %s=%s, expected %s"
                       % (key, after.get(key), want))

    # Read the style's rules straight from LibreOffice, not from the tool.
    read = h.uno_run(
        "s=desktop.getCurrentComponent().getStyleFamilies().getByName("
        "'NumberingStyles').getByName('Numbering 123')\n"
        "p={x.Name:x.Value for x in s.getPropertyValue("
        "'NumberingRules').getByIndex(0)}\n"
        "print(json.dumps([p.get('PositionAndSpaceMode'),p.get('Adjust'),"
        "p.get('LabelFollowedBy'),p.get('ListtabStopPosition'),"
        "p.get('FirstLineIndent'),p.get('IndentAt')]))\n")
    if read is None:
        return "SKIPPED — uno module unavailable for the out-of-band check"
    # UNO rules use 1/100 mm and enum ints: mode 1 = LABEL_ALIGNMENT,
    # adjust 1 = RIGHT, followed 1 = SPACE. The first-line indent is negative
    # relative to the list label.
    mode, adjust, followed, tab, first, indent = read
    if (mode != 1 or adjust != 1 or followed != 1
            or abs(tab - 2540) > 10 or abs(indent - 1270) > 10
            or abs(first + 630) > 10):
        raise Fail("NumberingRules level 0 in the live document: %s" % read)

    got = h.call("text_numbering_position", style="Numbering 123", level=0,
                 action="get")
    if (got.get("position") or {}).get("alignment") != "end":
        raise Fail("get did not report the changed alignment: %s" % got)
    bad = h.call("text_numbering_position", style="Numbering 123", level=0,
                 position={"alignment": "middle"})
    if bad.get("status") == "ok" or "alignment" not in json.dumps(bad):
        raise Fail("an invalid alignment was not refused: %s" % bad)
    return "get/apply round-trip; UNO saw the same NumberingRules level"


def check_numbering_convert(h):
    """text_numbering_convert strips typed numbers and applies real numbering."""
    h.reset()
    h.call("doc_create", doc_type="writer")
    h.call("text_apply_range", target="full", content=(
        "<p>1. Alpha.</p><p>2. Beta.</p><p>Catatan.</p>"))

    read_state = (
        "e=desktop.getCurrentComponent().getText().createEnumeration()\n"
        "out=[]\n"
        "for i in range(3):\n"
        " p=e.nextElement()\n"
        " out.append([p.getString(), p.getPropertyValue("
        "'NumberingStyleName'), p.getPropertyValue('NumberingLevel'),"
        " p.getPropertyValue('NumberingStartValue'),"
        " bool(p.getPropertyValue('ParaIsNumberingRestart'))])\n"
        "print(json.dumps(out))\n")

    result = h.call("text_numbering_convert", paragraph_indices=[0, 1],
                    style="Numbering 123", level=0, start=1)
    if result.get("status") != "ok" or result.get("count") != 2:
        raise Fail("text_numbering_convert failed: %s" % result)
    if [x["prefix_removed"] for x in result.get("converted") or []] != [
            "1. ", "2. "]:
        raise Fail("wrong prefixes removed: %s" % result)

    # Read the live document over UNO, not the tool's own answer.
    state = h.uno_run(read_state)
    if state is None:
        return "SKIPPED — uno module unavailable for the out-of-band check"
    if [row[0] for row in state] != ["Alpha.", "Beta.", "Catatan."]:
        raise Fail("typed numbers were not stripped: %s" % state)
    if (state[0][1] != "Numbering 123" or state[1][1] != "Numbering 123"
            or state[0][2] != 0 or state[0][3] != 1
            or state[0][4] is not True or state[1][4] is not False):
        raise Fail("numbering properties in the live document: %s" % state)
    if state[2][1] == "Numbering 123":
        raise Fail("the untargeted paragraph was numbered: %s" % state)

    skipped = h.call("text_numbering_convert", paragraph_index=2)
    if (skipped.get("status") != "ok" or skipped.get("count") != 0
            or not skipped.get("skipped") or "warning" not in skipped):
        raise Fail("a non-matching paragraph was not reported: %s" % skipped)
    bad = h.call("text_numbering_convert", paragraph_index=0,
                 pattern="[0-9]+\\. ")
    if bad.get("status") == "ok" or "^" not in json.dumps(bad):
        raise Fail("an unanchored pattern was not refused: %s" % bad)

    # One Ctrl+Z must restore both the deleted numbers and the numbering.
    undo = h.call("doc_undo")
    if undo.get("undone") != 1:
        raise Fail("doc_undo did not undo the conversion: %s" % undo)
    restored = h.uno_run(read_state)
    if restored is None:
        return "SKIPPED — uno module unavailable for the out-of-band check"
    if (restored[0][0] != "1. Alpha." or restored[1][0] != "2. Beta."
            or restored[0][1] == "Numbering 123"
            or restored[1][1] == "Numbering 123"):
        raise Fail("one undo did not restore text and numbering: %s" % restored)
    return "typed numbers stripped; UNO saw real numbering; one undo restored both"


def check_char_format(h):
    """Direct character formatting seen from outside Nelson, not from its reply."""
    h.reset()
    h.call("doc_create", doc_type="writer")
    h.call("text_apply_range", target="full",
           content="Alpha beta.\nGamma delta.")

    def uno_props(start, length):
        # Offsets are plain character positions: no tables or anchored objects
        # in this scratch document, so goRight() does not drift.
        body = (
            "d=desktop.getCurrentComponent()\n"
            "t=d.getText()\n"
            "c=t.createTextCursorByRange(t.getStart())\n"
            "c.goRight(%d,False)\n"
            "c.goRight(%d,True)\n"
            "print(json.dumps([c.getPropertyValue('CharUnderline'),"
            "c.getPropertyValue('CharStrikeout'),"
            "c.getPropertyValue('CharEscapement'),"
            "c.getPropertyValue('CharHighlight'),"
            "c.getString()]))\n" % (start, length))
        return h.uno_run(body)

    applied = h.call(
        "text_char_format", start=0, end=5, action="apply",
        properties={"underline": "single", "strike": "single",
                    "script": "super", "highlight": "#FFFF00"})
    if applied.get("status") != "ok":
        raise Fail("text_char_format apply failed: %s" % applied)
    after = applied["targets"][0]["after"]
    if (after["underline"], after["strike"], after["script"],
            after["highlight"]) != (
            "single", "single", "super", "#FFFF00"):
        raise Fail("text_char_format reported %s" % after)

    live = uno_props(0, 5)
    if live is None:
        return "SKIPPED — uno module unavailable for the out-of-band check"
    if live != [1, 1, 33, 0xFFFF00, "Alpha"]:
        raise Fail("live UNO character properties are %s" % live)
    untouched = uno_props(6, 4)
    if untouched is None or untouched[:4] != [0, 0, 0, -1]:
        raise Fail("formatting leaked outside the target range: %s" % untouched)

    before = h.uno_record_changes()
    got = h.call("text_char_format", start=0, end=5, action="get")
    after_record = h.uno_record_changes()
    if got.get("status") != "ok":
        raise Fail("text_char_format get failed: %s" % got)
    if before is not None and after_record is not None and any(
            v for _, v in after_record):
        raise Fail("a character-format read turned on change recording")

    cloned = h.call("text_clone_format", source={"start": 0, "end": 5},
                    targets=[{"start": 6, "end": 10}])
    if cloned.get("status") != "ok" or not cloned.get("copied"):
        raise Fail("text_clone_format failed: %s" % cloned)
    live_clone = uno_props(6, 4)
    if live_clone is None or live_clone[:4] != [1, 1, 33, 0xFFFF00]:
        raise Fail("clone did not reach the live document: %s" % live_clone)

    cleared = h.call("text_clear_format", start=0, end=5)
    if cleared.get("status") != "ok":
        raise Fail("text_clear_format failed: %s" % cleared)
    live_cleared = uno_props(0, 5)
    if live_cleared is None or live_cleared[:4] != [0, 0, 0, -1]:
        raise Fail("clear did not restore style defaults: %s" % live_cleared)
    # Clearing the source must not clear a range that merely inherited it.
    live_clone = uno_props(6, 4)
    if live_clone is None or live_clone[:4] != [1, 1, 33, 0xFFFF00]:
        raise Fail("clear removed formatting from the cloned range: %s"
                   % live_clone)
    return "underline/strike/script/highlight, clone and clear verified via UNO"


def _texts(h):
    read = h.call("text_read", start_index=0, count=20)
    return [p.get("text", "") for p in read.get("paragraphs") or []]


def check_insert_makes_paragraphs(h):
    """#46: text_insert before/after creates a paragraph, not a line break."""
    h.reset()
    h.call("doc_create", doc_type="writer")
    h.call("text_apply_range", target="full",
           content="<p>Alpha.</p><p>Beta.</p><p>Gamma.</p>")
    h.call("text_insert", paragraph_index=1, text="Before.",
           position="before")
    h.call("text_insert", paragraph_index=2, text="After.",
           position="after", style="Heading 2")
    got = _texts(h)
    want = ["Alpha.", "Before.", "Beta.", "After.", "Gamma."]
    if got[:5] != want:
        raise Fail("paragraphs are %r, expected %r" % (got, want))
    styled = h.call("text_read", start_index=3, count=1)["paragraphs"][0]
    if "Heading 2" not in (styled.get("style") or ""):
        raise Fail("style went to the wrong paragraph: %r" % styled)
    return "before and after each made a paragraph; style on the new one"


def check_undo_after_edits(h):
    """#47: doc_undo undoes one Nelson call, doc_redo brings it back."""
    h.reset()
    h.call("doc_create", doc_type="writer")
    h.call("text_apply_range", target="full",
           content="<p>Alpha.</p><p>Beta.</p><p>Gamma.</p>")
    before = _texts(h)
    h.call("text_insert", paragraph_index=1, text="NEW.", position="before")
    if _texts(h) == before:
        raise Fail("text_insert changed nothing")
    undo = h.call("doc_undo")
    if undo.get("undone") != 1:
        raise Fail("doc_undo undid nothing: %s" % undo)
    if _texts(h) != before:
        raise Fail("after doc_undo the text is %r, expected %r"
                   % (_texts(h), before))
    redo = h.call("doc_redo")
    if redo.get("redone") != 1 or "NEW." not in _texts(h):
        raise Fail("doc_redo did not bring the edit back: %s" % redo)
    h.call("doc_undo")
    h.call("text_replace", search="Beta", replace="Delta",
           case_sensitive=True, replace_all=False)
    h.call("doc_undo")
    if _texts(h) != before:
        raise Fail("text_replace was not undone: %r" % _texts(h))
    return "insert undone and redone, replace undone, one step per call"


def check_read_with_tracked_changes(h):
    """#48: text_read does not run deleted and inserted text together."""
    h.reset()
    h.call("doc_create", doc_type="writer")
    h.call("text_apply_range", target="full",
           content="<p>Alpha paragraph.</p><p>Beta paragraph.</p>")
    h.call("change_set", enabled=True)
    h.call("text_replace", search="Beta", replace="Delta",
           case_sensitive=True, replace_all=False)
    seen = {}
    try:
        for view in ("accepted", "original", "marked"):
            h.set_config("writer.tracked_changes_view", view)
            read = h.call("text_read", start_index=0, count=2)
            para = read["paragraphs"][1]
            if not para.get("tracked_changes") \
                    or read.get("tracked_changes_view") != view:
                raise Fail("%s: change not flagged: %s" % (view, read))
            seen[view] = para["text"]
    finally:
        h.set_config("writer.tracked_changes_view", "accepted")
        h.call("change_set", enabled=False)
    want = {"accepted": "Delta paragraph.", "original": "Beta paragraph.",
            "marked": "<ins>Delta</ins><del>Beta</del> paragraph."}
    if seen != want:
        raise Fail("text_read gave %s, expected %s" % (seen, want))
    return "accepted, original and marked each read right"


def check_irregular_table(h):
    """#45: a merged first row does not hide the other columns."""
    h.reset()
    h.call("doc_create", doc_type="writer")
    h.call("text_apply_range", target="full", format="html", content=(
        "<table><tr><td colspan='2'>Header</td></tr>"
        "<tr><td>Q1</td><td>A1</td></tr>"
        "<tr><td>Q2</td><td>A2</td></tr></table>"))
    listed = h.call("table_list")
    if not listed.get("tables"):
        raise Fail("no table was created: %s" % listed)
    name = listed["tables"][0]["name"]
    read = h.call("table_list", table_name=name)
    if read.get("data") != [["Header"], ["Q1", "A1"], ["Q2", "A2"]]:
        raise Fail("table read as %s" % read)
    if not read.get("irregular") or read.get("cols") != 2:
        raise Fail("irregular table not flagged as such: %s" % read)
    wrote = h.call("table_write_row", table_name=name, row=2,
                   values=["Q2", "changed"])
    again = h.call("table_list", table_name=name)["data"]
    if wrote.get("cells_written") != 2 or again[2] != ["Q2", "changed"]:
        raise Fail("table_write_row missed the second cell: %s, %s"
                   % (wrote, again))
    return "merged header row, both columns read and written, flagged"


def check_formulas_are_read(h):
    """#49: an equation-only paragraph is not read as empty."""
    path = h.doc("formulas.odt")
    h.reset()
    h.call("doc_create", doc_type="writer", path=path)
    h.call("text_apply_range", target="full",
           content="<p>Before.</p><p>After.</p>")
    h.call("doc_save")
    added = h.uno_run(
        "e=desktop.getComponents().createEnumeration()\n"
        "while e.hasMoreElements():\n"
        "    doc=e.nextElement()\n"
        "    if not doc.getURL().endswith('formulas.odt'): continue\n"
        "    t=doc.getText(); p=t.createEnumeration().nextElement()\n"
        "    cur=t.createTextCursorByRange(p.getEnd())\n"
        "    t.insertControlCharacter(cur, 0, False)\n"
        "    o=doc.createInstance('com.sun.star.text.TextEmbeddedObject')\n"
        "    o.setPropertyValue('CLSID', "
        "'078B7ABA-54FC-457F-8551-6147e776a997')\n"
        "    o.setPropertyValue('AnchorType', uno.Enum("
        "'com.sun.star.text.TextContentAnchorType', 'AS_CHARACTER'))\n"
        "    t.insertTextContent(cur, o, False)\n"
        "    o.getEmbeddedObject().setPropertyValue('Formula', "
        "'{a} over {b}')\n"
        "    print(json.dumps(o.getName())); break\n")
    if not added:
        raise Fail("could not insert a formula over UNO: %s"
                   % h.uno_last_error)
    read = h.call("text_read", start_index=0, count=3)["paragraphs"]
    texts = [p.get("text") for p in read]
    if texts != ["Before.", "[equation: {a} over {b}]", "After."]:
        raise Fail("text_read gave %r" % texts)
    if read[1].get("equations") != [{"name": added,
                                     "formula": "{a} over {b}"}]:
        raise Fail("equation not listed: %s" % read[1])
    return "equation-only paragraph reads as its StarMath source, listed"


def check_equation_tools(h):
    """#49: equations listed, changed, inserted, deleted, kept safe."""
    path = h.doc("equations.docx")
    h.reset()
    h.call("doc_create", doc_type="writer")
    h.call("text_apply_range", target="full",
           content="<p>Alpha.</p><p>Beta x is</p><p>Gamma.</p>")
    block = h.call("equation_insert", formula="{a} over {b}",
                   paragraph_index=0, display="block", position="after")
    inline = h.call("equation_insert", formula="x^2", paragraph_index=2,
                    display="inline")
    h.call("table_create", rows=1, cols=2, paragraph_index=3,
           position="after")
    table = h.call("table_list")["tables"][0]["name"]
    cell = h.call("equation_insert", formula="sqrt{2}", table_name=table,
                  cell="B1")
    for r in (block, inline, cell):
        if r.get("status") != "ok":
            raise Fail("equation_insert failed: %s" % r)
    listed = h.call("equation_list")
    where = {e["name"]: e for e in listed.get("equations", [])}
    if listed.get("count") != 3:
        raise Fail("equation_list: %s" % listed)
    b, i, c = where[block["name"]], where[inline["name"]], where[cell["name"]]
    if (b.get("paragraph_index"), b.get("inline")) != (1, False) \
            or (i.get("paragraph_index"), i.get("inline")) != (2, True) \
            or (c.get("table"), c.get("cell")) != (table, "B1"):
        raise Fail("locations wrong: %s" % listed)
    text = [p["text"] for p in
            h.call("text_read", start_index=0, count=3)["paragraphs"]]
    if text[1:] != ["[equation: {a} over {b}]", "Beta x is[equation: x^2]"]:
        raise Fail("text_read: %r" % text)

    refused = h.call("text_set", paragraph_index=1, text=text[1])
    if refused.get("code") != "paragraph_has_equations":
        raise Fail("text_set over an equation was not refused: %s" % refused)

    changed = h.call("equation_set", name=block["name"],
                     formula="{c} over {d}")
    if changed.get("status") != "ok" or changed.get("mode") != "replace":
        raise Fail("equation_set: %s" % changed)
    now = {e["name"]: e["formula"] for e in
           h.call("equation_list")["equations"]}
    if now.get(block["name"]) != "{c} over {d}" or len(now) != 3:
        raise Fail("after equation_set the name or source is off: %s" % now)
    h.call("doc_undo")
    now = {e["name"]: e["formula"] for e in
           h.call("equation_list")["equations"]}
    if now.get(block["name"]) != "{a} over {b}" or len(now) != 3:
        raise Fail("doc_undo did not bring the old equation back: %s" % now)

    bad = h.call("equation_set", name=block["name"], formula="{a over")
    if "syntax" not in (bad.get("warning") or ""):
        raise Fail("a broken formula gave no warning: %s" % bad)
    h.call("doc_undo")

    gone = h.call("text_delete", paragraph_index=2)
    if gone.get("equations_removed") != [inline["name"]]:
        raise Fail("text_delete did not report the equation: %s" % gone)
    h.call("doc_undo")

    deleted = h.call("equation_delete", name=block["name"])
    if not deleted.get("removed_paragraph"):
        raise Fail("equation_delete left its empty paragraph: %s" % deleted)
    if h.call("equation_list")["count"] != 2:
        raise Fail("equation_delete did not delete")

    h.set_config("writer.equation_update", "in_place")
    try:
        quick = h.call("equation_set", name=inline["name"], formula="y^3")
        if quick.get("undo") is not False or "doc_undo" not in \
                (quick.get("warning") or ""):
            raise Fail("in_place mode not reported: %s" % quick)
    finally:
        h.set_config("writer.equation_update", "replace")

    h.call("doc_save", path=path)
    h.call("doc_close", save=False)
    h.call("doc_open", file_path=path)
    # LibreOffice normalizes the source on DOCX export (y^3 -> {y}^{3}).
    back = {re.sub(r"[{}\s]", "", e["formula"]) for e in
            h.call("equation_list")["equations"]}
    if back != {"y^3", "sqrt2"}:
        raise Fail("after a DOCX round trip: %s" % back)
    return ("insert (block, inline, cell), list with locations, set undone "
            "in one step, syntax warned, rewrite refused, removal reported, "
            "delete, in_place, DOCX round trip")


def check_reads_agree(h):
    """Every read shows tracked changes and equations as text_read does."""
    h.reset()
    h.call("doc_create", doc_type="writer")
    h.call("text_apply_range", target="full", format="html", content=(
        "<h1>Intro Beta</h1><p>Beta paragraph.</p><p>Gamma.</p>"
        "<h1>Second</h1><p>where x is</p>"))
    h.call("equation_insert", formula="{a} over {b}", paragraph_index=2,
           display="block", position="after")
    h.call("equation_insert", formula="x^2", paragraph_index=5,
           display="inline")
    h.call("change_set", enabled=True)
    h.call("text_replace", search="Beta", replace="Delta",
           case_sensitive=True, replace_all=True)
    h.call("change_set", enabled=False)
    problems = []

    titles = [n["title"] for n in h.call("nav_outline")["outline"]]
    if titles != ["Intro Delta", "Second"]:
        problems.append("nav_outline titles %r" % titles)
    content = h.call("nav_heading_content", heading_path="1")
    if content.get("heading_title") != "Intro Delta" \
            or content.get("paragraphs", [])[:3] != [
                "Delta paragraph.", "Gamma.", "[equation: {a} over {b}]"]:
        problems.append("nav_heading_content %s" % content)
    tree = h.call("nav_tree", content_strategy="full")["children"]
    bodies = [n.get("body_text", "") for n in tree]
    if "BetaDelta" in "".join(bodies) or "[equation: x^2]" not in bodies[-1]:
        problems.append("nav_tree bodies %r" % bodies)

    if h.call("text_search", pattern="Beta", backend="direct",
              case_sensitive=True).get("count") != 0:
        problems.append("text_search finds deleted text")
    found = h.call("text_find", search="Beta")["ranges"]
    if len(found) != 2 or not all(r.get("in_deletion") for r in found):
        problems.append("text_find Beta not flagged: %s" % found)
    if any(r.get("in_deletion") for r in
           h.call("text_find", search="Delta")["ranges"]):
        problems.append("text_find flags inserted text")

    for fmt in ("markdown", "html"):
        text = h.call("text_get_range", scope="full", format=fmt)["content"]
        if "data:image" in text or "[equation: {a} over {b}]" not in text \
                or "[equation: x^2]" not in text:
            problems.append("text_get_range %s: %r" % (fmt, text[:300]))
    if problems:
        raise Fail("; ".join(problems))
    return ("outline, heading content, tree, search, find and get_range "
            "agree with text_read")


def check_ranges_follow_text_find(h):
    """Range reads and writes land where text_find says (known-issues.md).

    Offsets count table text and tracked deletions but not equations, and
    goRight counted equations: every range after one drifted. The range
    export also rebuilt plain text and lost equations and changes.
    """
    h.reset()
    h.call("doc_create", doc_type="writer")
    h.call("text_apply_range", target="full", format="html", content=(
        "<p>Intro text.</p>"
        "<table><tr><td>T1</td><td>T2</td></tr></table>"
        "<p>where x is</p><h2>Summary</h2><p>Beta closes it.</p>"))
    h.call("equation_insert", formula="x^2", paragraph_index=2,
           display="inline")
    h.call("change_set", enabled=True)
    h.call("text_replace", search="Beta", replace="Delta",
           case_sensitive=True, replace_all=False)
    h.call("change_set", enabled=False)
    problems = []

    found = h.call("text_find", search="Summary")["ranges"][0]
    part = h.call("text_get_range", scope="range", format="markdown",
                  start=found["start"], end=found["end"])["content"]
    if "Summary" not in part or "where" in part:
        problems.append("range after an equation read %r" % part)

    start = h.call("text_find", search="where")["ranges"][0]["start"]
    end = h.call("text_find", search="closes")["ranges"][0]["end"]
    part = h.call("text_get_range", scope="range", format="markdown",
                  start=start, end=end)["content"]
    for want in ("[equation: x^2]", "<del", "<ins"):
        if want not in part:
            problems.append("range lost %r: %r" % (want, part[:300]))
    if not re.search(r"^## .*Summary", part, re.M):
        problems.append("range lost the heading: %r" % part[:300])
    if "Intro" in part or "data:image" in part:
        problems.append("range read too much: %r" % part[:300])

    hit = h.call("text_find", search="closes")["ranges"][0]
    h.call("text_apply_range", target="range", start=hit["start"],
           end=hit["end"], content="ends")
    text = [p["text"] for p in
            h.call("text_read", start_index=0, count=8)["paragraphs"]]
    if not any(t.endswith("ends it.") for t in text) \
            or any("closes" in t for t in text):
        problems.append("range write missed its target: %r" % text)
    if h.call("equation_list")["count"] != 1:
        problems.append("range write removed the equation")
    if problems:
        raise Fail("; ".join(problems))
    return ("range read and write land on text_find offsets past a table, "
            "an equation and a tracked change; range keeps equations and "
            "changes")


def check_range_offsets_plain(h):
    """Plain multi-paragraph ranges land on text_find offsets.

    cursor.getString() counts a paragraph break as two characters, but
    body_offsets() used to add one, so every range after a break drifted.
    The check above covers tables, equations and tracked changes; this one
    isolates the plain case and the `start=` argument of text_find.
    """
    h.reset()
    h.call("doc_create", doc_type="writer")
    h.call("text_apply_range", target="full", format="html", content=(
        "<p>Alpha beta.</p><p>Summary closes it.</p>"))

    found = h.call("text_find", search="Summary")["ranges"][0]
    part = h.call("text_get_range", scope="range", format="markdown",
                  start=found["start"], end=found["end"])["content"]
    if "Summary" not in part:
        raise Fail("find offset did not land on the heading: %r" % part)

    from_start = h.call("text_find", search="Summary",
                        start=found["start"])["ranges"]
    if not from_start or from_start[0]["start"] != found["start"]:
        raise Fail("text_find(start=%s) missed the match: %s"
                   % (found["start"], from_start))

    hit = h.call("text_find", search="closes")["ranges"][0]
    h.call("text_apply_range", target="range", start=hit["start"],
           end=hit["end"], content="ends")
    text = [p["text"] for p in
            h.call("text_read", start_index=0, count=5)["paragraphs"]]
    if not any(t == "Summary ends it." for t in text) \
            or any("closes" in t for t in text):
        raise Fail("range write missed its target: %r" % text)

    # Control: with no paragraph break there is nothing to drift.
    h.call("text_apply_range", target="full", format="html", content=(
        "<p>Alpha beta. Summary closes it.</p>"))
    one = h.call("text_find", search="Summary")["ranges"][0]
    part = h.call("text_get_range", scope="range", format="markdown",
                  start=one["start"], end=one["end"])["content"]
    if "Summary" not in part:
        raise Fail("single-paragraph control broke: %r" % part)
    return "multi-paragraph offsets land, start= finds, write clean; control ok"


def check_full_replace_preserving_over_table(h):
    """Plain full replace over a table must not garble a character.

    replace_preserving_format steps character by character, but the
    cursor string counts a paragraph/cell break as two characters
    ("\\r\\n") while goRight steps over it in one, so the pass drifts
    behind old_text's indexes. Where the new and old text happen to
    share a character at the drifted position, the equality shortcut
    kept the wrong character (CELLTWO's "t" survived a replace with
    "FULLREPLACED"). Ranges containing a break now take the plain
    replacement. The shorter cell write is what makes the drift and
    the coincidence line up; UNO outside Nelson reads the result.
    """
    h.reset()
    h.call("doc_create", doc_type="writer")
    h.call("text_apply_range", target="full", format="html", content=(
        "<p>before</p>"
        "<table><tr><td>CELLONE</td><td>CELLTWO</td></tr></table>"
        "<p>after</p>"))
    hit = h.call("text_find", search="CELLONE")["ranges"][0]
    h.call("text_apply_range", target="range", start=hit["start"],
           end=hit["end"], content="OMEGA")
    h.call("text_apply_range", target="full", content="FULLREPLACED")
    text = h.uno_run(
        FIND_WRITER_DOC +
        "print(json.dumps(d.getText().getString()))\n")
    if text is None:
        return "SKIPPED — out-of-band UNO failed: %s" % h.uno_last_error
    if text.strip() != "FULLREPLACED":
        raise Fail("full replace over a table garbled the text: %r" % text)
    return "plain full replace over a table keeps every character"


def check_batch_cache_between_steps(h):
    """Later batch steps see the layout earlier steps left behind.

    Cache invalidation used to be deferred to the end of the batch, so
    a text_set after an insert in the same batch resolved its index
    through the pre-batch ranges and edited the wrong paragraph while
    reporting ok. UNO outside Nelson reads the final order.
    """
    h.reset()
    h.call("doc_create", doc_type="writer")
    h.call("text_apply_range", target="full", format="html", content=(
        "<p>BEFOREeX</p><p>after</p><p>INTRO</p><p>Alpha</p><p>Beta</p>"))
    result = h.call("batch_execute", operations=[
        {"tool": "text_insert",
         "args": {"paragraph_index": 0, "position": "after",
                  "text": "INSERTED"}},
        {"tool": "text_set",
         "args": {"paragraph_index": 2, "text": "HACKED"}},
    ])
    if result.get("status") != "ok":
        raise Fail("batch did not succeed: %s" % result)
    text = h.uno_run(
        FIND_WRITER_DOC +
        "print(json.dumps(d.getText().getString()))\n")
    if text is None:
        return "SKIPPED — out-of-band UNO failed: %s" % h.uno_last_error
    # After the insert, index 2 is "after": that paragraph is the one
    # that must now read HACKED, ahead of the untouched INTRO.
    if not ("INSERTED" in text and "HACKED" in text and "INTRO" in text
            and text.index("INSERTED") < text.index("HACKED")
            < text.index("INTRO") and "after" not in text):
        raise Fail("second step edited through the pre-batch cache: %r" % text)

    h.reset()
    h.call("doc_create", doc_type="writer")
    h.call("text_apply_range", target="full", format="html", content=(
        "<h1>Cache heading</h1><p>Body</p>"))
    primed = h.call("nav_outline")
    if (primed.get("status") != "ok" or not primed.get("outline")
            or primed["outline"][0].get("para_index") != 0):
        raise Fail("could not prime heading cache: %s" % primed)
    inserted = h.call("batch_execute", operations=[
        {"tool": "text_insert",
         "args": {"paragraph_index": 0, "position": "before",
                  "text": "Inserted before heading",
                  "style": "Text Body"}},
        {"tool": "get_document_outline"},
    ])
    if inserted.get("status") != "ok":
        raise Fail("insert + nav batch failed: %s" % inserted)
    outline = inserted["results"][1]["result"].get("outline", [])
    if not outline or outline[0].get("para_index") != 1:
        raise Fail("nav_outline read stale paragraph indexes after insert: %s"
                   % outline)

    deleted = h.call("batch_execute", operations=[
        {"tool": "text_delete", "args": {"paragraph_index": 0}},
        {"tool": "nav_outline"},
    ])
    if deleted.get("status") != "ok":
        raise Fail("delete + nav batch failed: %s" % deleted)
    outline = deleted["results"][1]["result"].get("outline", [])
    if not outline or outline[0].get("para_index") != 0:
        raise Fail("nav_outline read stale paragraph indexes after delete: %s"
                   % outline)
    return ("later mutation steps and nav aliases see current paragraph "
            "indexes after inserts and deletes")


def check_replace_all_snapshot(h):
    """Replace-all processes only matches present before the edit."""
    h.reset()
    h.call("doc_create", doc_type="writer")
    h.call("text_apply_range", target="full", content="X X")

    result = h.call("text_apply_range", target="search", search="X",
                    content="XX", all_matches=True)
    if "Replaced 2 occurrence(s)." not in result.get("message", ""):
        raise Fail("replace-all count included newly inserted matches: %s"
                   % result)
    found = h.call("text_find", search="X")["ranges"]
    if len(found) != 4:
        raise Fail("expected two original matches to become four Xs: %s"
                   % found)

    h.call("text_apply_range", target="full", content="X X")
    result = h.call("text_apply_range", target="search", search="X",
                    content="X", all_matches=True)
    if "Replaced 2 occurrence(s)." not in result.get("message", ""):
        raise Fail("identical replacement count was not stable: %s" % result)
    if len(h.call("text_find", search="X")["ranges"]) != 2:
        raise Fail("identical replacement changed the original text")

    h.call("text_apply_range", target="full", content="X X")
    result = h.call("text_apply_range", target="search", search="X",
                    content="<strong>XX</strong>", format="html",
                    all_matches=True)
    if "Replaced 2 occurrence(s)." not in result.get("message", ""):
        raise Fail("markup replace-all reprocessed inserted text: %s" % result)
    if len(h.call("text_find", search="X")["ranges"]) != 4:
        raise Fail("markup replacement did not affect both original matches")

    h.call("text_apply_range", target="full", content=" ".join(["X"] * 202))
    actual_count = h.uno_run(
        "e=desktop.getComponents().createEnumeration()\n"
        "doc=e.nextElement()\n"
        "print(json.dumps(doc.getText().getString().count('X')))\n")
    if not isinstance(actual_count, int) or actual_count <= 200:
        raise Fail("independent UNO read found %r Xs, expected more than 200"
                   % actual_count)
    initial = h.call("text_find", search="X", limit=actual_count)["ranges"]
    if len(initial) != actual_count:
        raise Fail("text_find returned %d of %d independent matches"
                   % (len(initial), actual_count))
    result = h.call("text_apply_range", target="search", search="X",
                    content="Y", all_matches=True)
    if not result.get("truncated") or result.get("limit") != 200:
        raise Fail("replacement cap was not reported: %s" % result)
    remaining = actual_count - 200
    remaining_count = h.uno_run(
        "e=desktop.getComponents().createEnumeration()\n"
        "doc=e.nextElement()\n"
        "print(json.dumps(doc.getText().getString().count('X')))\n")
    if remaining_count != remaining:
        raise Fail("replace-all cap left %r matches, expected %d"
                   % (remaining_count, remaining))
    if len(h.call("text_find", search="X")["ranges"]) != remaining:
        raise Fail("text_find did not return every remaining source match")
    return "replace-all is bounded to the initial matches"


def check_stale_range_expect(h):
    """An expected-text mismatch refuses a stale-offset mutation."""
    h.reset()
    h.call("doc_create", doc_type="writer")
    h.call("text_apply_range", target="full", content="alpha target omega")
    hit = h.call("text_find", search="target")["ranges"][0]
    h.call("text_apply_range", target="range", start=hit["start"],
           end=hit["end"], content="altered")
    before = h.call("text_get_range", scope="full")["content"]

    result = h.call("text_apply_range", target="range", start=hit["start"],
                    end=hit["end"], content="BAD", expect="target")
    after = h.call("text_get_range", scope="full")["content"]
    if result.get("code") != "range_mismatch":
        raise Fail("stale range was not rejected: %s" % result)
    if after != before or "altered" not in after:
        raise Fail("stale range rejection changed the document: %r" % after)
    return "stale range rejected without mutation"


def check_table_only_range_offsets(h):
    """Find, read and replace a match when the document contains only a table."""
    h.reset()
    h.call("doc_create", doc_type="writer")
    h.call("text_apply_range", target="full", format="html", content=(
        "<table><tr><td>lonecell</td></tr></table>"))
    tables = h.call("table_list")["tables"]
    if len(tables) != 1:
        raise Fail("expected one table-only fixture: %s" % tables)

    found = h.call("text_find", search="lonecell")["ranges"]
    if len(found) != 1 or not found[0].get("in_table"):
        raise Fail("text_find missed table-only text: %s" % found)
    hit = found[0]
    part = h.call("text_get_range", scope="range", format="html",
                  start=hit["start"], end=hit["end"])["content"]
    if "lonecell" not in part:
        raise Fail("table-only range read missed its cell: %r" % part[:300])

    h.call("text_apply_range", target="range", start=hit["start"],
           end=hit["end"], content="omega")
    cells = h.uno_run(
        FIND_WRITER_DOC +
        "t=d.getTextTables().getByName(%r)\n"
        "print(json.dumps({n:t.getCellByName(n).getString()"
        " for n in t.getCellNames()}))\n" % tables[0]["name"])
    if cells is None:
        return "SKIPPED — out-of-band UNO failed: %s" % h.uno_last_error
    if cells.get("A1") != "omega":
        raise Fail("table-only range write hit the wrong cell: %s" % cells)
    return "table-only find/range read/write address the same cell"


def check_tracked_replace_all_redlines(h):
    """Replace-all retains both deleted source text and inserted replacements."""
    h.reset()
    h.call("doc_create", doc_type="writer")
    h.call("text_apply_range", target="full", content="X X X X")
    h.call("change_set", enabled=True)
    try:
        result = h.call("text_apply_range", target="search", search="X",
                        content="Y-long", all_matches=True)
    finally:
        h.call("change_set", enabled=False)

    if "Replaced 4 occurrence(s)." not in result.get("message", ""):
        raise Fail("tracked replace-all count was wrong: %s" % result)
    deleted = h.call("text_find", search="X")["ranges"]
    inserted = h.call("text_find", search="Y-long")["ranges"]
    if len(deleted) != 4 or any(not hit.get("in_deletion") for hit in deleted):
        raise Fail("source text was not retained as tracked deletions: %s"
                   % deleted)
    if len(inserted) != 4 or any(hit.get("in_deletion") for hit in inserted):
        raise Fail("replacement text is not present as insertions: %s"
                   % inserted)
    changes = h.call("change_list", limit=100)
    by_type = changes.get("summary", {}).get("by_type", {})
    if not by_type.get("Delete") or not by_type.get("Insert"):
        raise Fail("expected Delete and Insert redlines: %s" % changes)
    return "tracked replace-all records source deletions and new insertions"


def check_replace_all_skips_tracked_deletions(h):
    """Replace-all leaves source text that is already a tracked deletion.

    A tracked deletion still holds its text in getString(), so a search
    finds it. Replacing it resurrected the deleted word as a new insertion
    ("A X B X C" -> "A Y B Y C"). Only the live match may be rewritten.
    """
    h.reset()
    h.call("doc_create", doc_type="writer")
    h.call("text_apply_range", target="full", content="A X B X C")
    problems = []

    first = h.call("text_find", search="X")["ranges"][0]
    h.call("change_set", enabled=True)
    try:
        h.call("text_apply_range", target="range", start=first["start"],
               end=first["end"], content="")
        found = h.call("text_find", search="X")["ranges"]
        if len(found) != 2 or not found[0].get("in_deletion") \
                or found[1].get("in_deletion"):
            problems.append("fixture: deleted and live X not distinct: %s"
                            % found)
        result = h.call("text_apply_range", target="search", search="X",
                        content="Y", all_matches=True)
    finally:
        h.call("change_set", enabled=False)

    if "Replaced 1 occurrence(s)." not in result.get("message", ""):
        problems.append("replace-all counted the deleted match: %s" % result)
    inserted = h.call("text_find", search="Y")["ranges"]
    if len(inserted) != 1 or inserted[0].get("in_deletion"):
        problems.append("wrong Y insertion: %s" % inserted)
    changes = h.call("change_list", limit=100).get("summary", {})
    by_type = changes.get("by_type", {})
    if by_type.get("Delete") != 2 or by_type.get("Insert") != 1:
        problems.append("expected 2 Delete + 1 Insert redlines: %s"
                        % changes)
    h.call("change_accept_all")
    text = [p["text"] for p in
            h.call("text_read", start_index=0, count=4)["paragraphs"]]
    # Only the X was deleted, so the space before and after it both stay.
    if not text or text[0] != "A  B Y C":
        problems.append("accepted text was %r" % text)

    # When every match is a tracked deletion, say so instead of claiming
    # that nothing was found.
    h.reset()
    h.call("doc_create", doc_type="writer")
    h.call("text_apply_range", target="full", content="X X")
    h.call("change_set", enabled=True)
    try:
        h.call("text_apply_range", target="search", search="X",
               content="", all_matches=True)
        none = h.call("text_apply_range", target="search", search="X",
                      content="Y", all_matches=True)
    finally:
        h.call("change_set", enabled=False)
    if "tracked deletions" not in none.get("message", ""):
        problems.append("all-deleted search gave a misleading message: %s"
                        % none)

    if problems:
        raise Fail("; ".join(problems))
    return ("replace-all edits only the live match, leaves tracked deletions,"
            " and reports an all-deleted search honestly")


def check_negative_paragraph_index(h):
    """A negative paragraph index must not count from the end."""
    h.reset()
    h.call("doc_create", doc_type="writer")
    h.call("text_apply_range", target="full",
           content="<p>one</p><p>two</p>")
    result = h.call("text_set", paragraph_index=-1, text="HACK")
    if result.get("status") != "error":
        raise Fail("text_set(-1) was accepted: %s" % result)
    text = [p["text"] for p in
            h.call("text_read", start_index=0, count=5)["paragraphs"]]
    if text[:2] != ["one", "two"] or "HACK" in text:
        raise Fail("a negative index changed the document: %r" % text)
    return "negative paragraph indexes are refused without editing"


def check_table_slot_is_not_a_paragraph(h):
    """Paragraph tools reject a table body slot with a structured error."""
    h.reset()
    h.call("doc_create", doc_type="writer")
    h.call("text_apply_range", target="full", format="html", content=(
        "<p>before</p><table><tr><td>cellA</td></tr></table><p>after</p>"))
    problems = []
    for tool, kwargs in (
            ("text_set", {"text": "HACK"}),
            ("text_set_style", {"style": "Heading 1"}),
            ("text_insert", {"text": "HACK"}),
            ("text_delete", {}),
            ("text_duplicate", {}),
    ):
        result = h.call(tool, paragraph_index=1, **kwargs)
        if result.get("code") != "not_a_paragraph" \
                or result.get("status") != "error":
            problems.append("%s on table slot: %s" % (tool, result))
    text = [p["text"] for p in
            h.call("text_read", start_index=0, count=6)["paragraphs"]]
    if "HACK" in text:
        problems.append("a table slot was edited: %r" % text)
    if problems:
        raise Fail("; ".join(problems))
    return "table slots return not_a_paragraph instead of a UNO traceback"


def check_selection_in_table_cell(h):
    """A selection inside a table cell reads and writes in that cell.

    The view selection is placed from outside Nelson (over UNO): a
    body cursor cannot gotoRange() into a cell, so measuring the
    selection through the body used to collapse it to (0, 0), and
    applying at the selection deleted the cell text but inserted
    the new content at the document end instead.
    """
    h.reset()
    h.call("doc_create", doc_type="writer")
    h.call("text_apply_range", target="full", format="html", content=(
        "<p>before</p>"
        "<table><tr><td>SELECTME</td><td>OTHER</td></tr></table>"
        "<p>after</p>"))
    listed = h.call("table_list")
    if not listed.get("tables"):
        raise Fail("no table was created: %s" % listed)
    name = listed["tables"][0]["name"]
    selected = h.uno_run(
        FIND_WRITER_DOC +
        "t=d.getTextTables().getByName(%r)\n"
        "x=t.getCellByName('A1').getText()\n"
        "c=x.createTextCursor(); c.gotoStart(False); c.goRight(8, True)\n"
        "d.getCurrentController().select(c)\n"
        "print(json.dumps(c.getString()))\n" % name)
    if selected is None:
        return "SKIPPED — out-of-band UNO failed: %s" % h.uno_last_error
    if selected != "SELECTME":
        raise Fail("harness could not select the cell text: %r" % selected)

    part = h.call("text_get_range", scope="selection", format="markdown")
    if "SELECTME" not in part.get("content", ""):
        raise Fail("selection read missed the cell text: %s" % part)
    if "OTHER" in part.get("content", ""):
        raise Fail("selection read included the neighbour cell: %s" % part)

    h.call("text_apply_range", target="selection", content="SELMOD")
    cells = h.uno_run(
        FIND_WRITER_DOC +
        "t=d.getTextTables().getByName(%r)\n"
        "print(json.dumps({n:t.getCellByName(n).getString()"
        " for n in t.getCellNames()}))\n" % name)
    if cells is None:
        return "SKIPPED — out-of-band UNO failed: %s" % h.uno_last_error
    # insertDocumentFromURL leaves a trailing paragraph break, as it
    # always has for selection inserts; the cell text is SELMOD.
    if cells.get("A1", "").strip() != "SELMOD" or cells.get("B1") != "OTHER":
        raise Fail("selection write landed wrong: %s" % cells)
    text = [p["text"] for p in
            h.call("text_read", start_index=0, count=6)["paragraphs"]]
    if text[-1] == "SELMOD" or "SELMOD" in text:
        raise Fail("selection write fell back to a body paragraph: %r" % text)
    return "cell selection reads and writes in its own cell"


def check_clone_atomicity_and_heading_table(h):
    """Clone formatting is atomic; heading clone refuses a table block.

    text_clone_format used to apply targets sequentially, so an
    invalid later target left earlier ones already formatted when the
    call failed. nav_heading_clone failed mid-loop on a table inside
    the block, leaving a partial clone behind. Both now refuse before
    applying anything; UNO outside Nelson reads the result.
    """
    h.reset()
    h.call("doc_create", doc_type="writer")
    h.call("text_apply_range", target="full", format="html", content=(
        "<p>source text</p><p>target text</p>"))
    h.call("text_char_format", paragraph_index=0, action="apply",
           properties={"underline": "single"})
    result = h.call("text_clone_format",
                    source={"paragraph_index": 0},
                    targets=[{"paragraph_index": 1},
                             {"paragraph_index": 9999}])
    if result.get("status") != "error":
        raise Fail("clone with a bad target did not fail: %s" % result)
    underline = h.uno_run(
        FIND_WRITER_DOC +
        "e=d.getText().createEnumeration()\n"
        "ps=[]\n"
        "while e.hasMoreElements(): ps.append(e.nextElement())\n"
        "pe=ps[1].createEnumeration()\n"
        "vals=[]\n"
        "while pe.hasMoreElements():\n"
        " q=pe.nextElement()\n"
        " if q.getString(): vals.append(int(q.getPropertyValue('CharUnderline')))\n"
        "print(json.dumps(vals))\n")
    if underline is None:
        return "SKIPPED — out-of-band UNO failed: %s" % h.uno_last_error
    if any(v != 0 for v in underline):
        raise Fail("failed clone still formatted the valid target: %s"
                   % underline)
    mixed = h.call("text_char_format", paragraph_index=1, start=0, end=3,
                   action="apply", properties={"underline": "single"})
    if mixed.get("status") != "error" \
            or "cannot be combined" not in mixed.get("message", ""):
        raise Fail("mixed offset/paragraph target not refused: %s" % mixed)

    h.call("doc_create", doc_type="writer")
    h.call("text_apply_range", target="full", format="html", content=(
        "<h1>Head</h1><p>body one</p>"
        "<table><tr><td>CELLONE</td></tr></table>"
        "<p>body two</p><h1>Next</h1><p>tail</p>"))
    before = h.call("text_read", start_index=0, count=12)["total"]
    refused = h.call("nav_heading_clone", paragraph_index=0)
    if refused.get("code") != "not_a_paragraph":
        raise Fail("heading clone over a table not refused cleanly: %s"
                   % refused)
    after = h.call("text_read", start_index=0, count=16)["total"]
    if after != before:
        raise Fail("refused heading clone still inserted paragraphs "
                   "(%s -> %s)" % (before, after))
    return "clone formatting atomic; heading clone refuses tables whole"


def check_listing_leaves_documents_alone(h):
    """Nelson reads a document without marking it modified or writing to it.

    get_doc_id stored a NelsonDocId property in every document it touched —
    doc_list_open, _resolved, id: addressing — which set the modified flag on
    documents the agent had only listed and left the id in the saved file
    (#2627). The document is opened and checked from outside Nelson.
    """
    path = h.doc("untouched.odt")
    h.reset()
    h.call("doc_create", doc_type="writer", path=path)
    h.call("text_insert", paragraph_index=0, text="leave me alone")
    h.call("doc_save")
    h.call("doc_close")

    opened = h.uno_run(
        "p=PropertyValue(); p.Name='Hidden'; p.Value=False\n"
        "d=desktop.loadComponentFromURL(%r,'_blank',0,(p,))\n"
        "print(json.dumps(bool(d.isModified())))\n"
        % ("file://" + path))
    if opened is None:
        return "SKIPPED — uno module unavailable for the out-of-band check"

    listed = h.call("doc_list_open").get("documents", [])
    mine = [d for d in listed if (d.get("url") or "").endswith("untouched.odt")]
    if not mine or not mine[0].get("doc_id"):
        raise Fail("doc_list_open does not list the document: %s" % listed)
    doc_id = mine[0]["doc_id"]
    h.call("doc_info", _document="id:%s" % doc_id)
    again = h.call("doc_list_open").get("documents", [])
    if doc_id not in [d.get("doc_id") for d in again]:
        raise Fail("doc_id changed between two doc_list_open calls")

    modified = h.uno_run(
        "e=desktop.getComponents().createEnumeration()\n"
        "out=None\n"
        "while e.hasMoreElements():\n"
        "    d=e.nextElement()\n"
        "    try:\n"
        "        url=d.getURL()\n"
        "    except Exception:\n"
        "        continue\n"                    # Start Center and the like
        "    if url.endswith('untouched.odt'):\n"
        "        out=[bool(d.isModified()), "
        "d.getDocumentProperties().getUserDefinedProperties()"
        ".getPropertySetInfo().hasPropertyByName('NelsonDocId')]\n"
        "print(json.dumps(out))\n")
    if modified is None:
        raise Fail("could not read the document back over UNO: %s"
                   % h.uno_last_error)
    if modified[0]:
        raise Fail("listing and addressing the document marked it modified")
    if modified[1]:
        raise Fail("a NelsonDocId property was written into the document")

    h.call("doc_save", _document="id:%s" % doc_id)
    with zipfile.ZipFile(path) as z:
        meta = z.read("meta.xml").decode("utf-8", "replace")
    if "NelsonDocId" in meta:
        raise Fail("the saved file carries NelsonDocId")
    return "listed, addressed by id and saved: never modified, no NelsonDocId"


def check_reads_are_capped(h):
    """Large reads are capped by the settings and say so (#2628, GH #39).

    writer.max_content_chars and calc.max_rows_display were shown in Options
    and never read: a 60 000-character document came back whole, and a
    spreadsheet read had no limit at all.
    """
    h.reset()
    h.call("doc_create", doc_type="writer")
    para = "<p>%s</p>" % ("lorem ipsum dolor sit amet " * 4)
    h.call("text_apply_range", target="full", content=para * 600)
    full = h.call("text_get_range", scope="full")
    if not full.get("truncated") or full["length"] > 50000 + 40:
        raise Fail("a ~65 000-character document was not capped at 50 000: "
                   "length %s, truncated %s"
                   % (full.get("length"), full.get("truncated")))
    if full["content"].rstrip().endswith("<p") or not full.get("hint"):
        raise Fail("capped content is cut badly or gives no hint")
    whole = h.call("text_get_range", scope="full", max_chars=200000)
    if whole.get("truncated") or whole["length"] != full.get(
            "content_total_length"):
        raise Fail("max_chars=200000 did not return the whole content: %s"
                   % {k: whole.get(k) for k in ("length", "truncated")})
    h.set_config("writer.max_content_chars", 20000)
    try:
        small = h.call("text_get_range", scope="full")
        if small.get("length", 0) > 20000 + 40:
            raise Fail("changing Max Content Size had no effect: length %s"
                       % small.get("length"))
    finally:
        h.set_config("writer.max_content_chars", 50000)

    h.reset()
    h.call("doc_create", doc_type="calc")
    rows = [["r%d" % i, i] for i in range(1, 1501)]
    h.call("calc_write_range", start_cell="A1", values=rows)
    first = h.call("calc_read_range", range_name="A1:B1500")
    if not first.get("truncated") or len(first["result"]) != 1000:
        raise Fail("1500 rows were not capped at 1000: %s rows, truncated %s"
                   % (len(first.get("result", [])), first.get("truncated")))
    if first.get("next_range") != "A1001:B1500":
        raise Fail("next_range is %r, expected A1001:B1500"
                   % first.get("next_range"))
    rest = h.call("calc_read_range", range_name=first["next_range"])
    got = [[c["value"] for c in row] for row in first["result"] + rest["result"]]
    if rest.get("truncated") or got != [[r[0], float(r[1])] for r in rows]:
        raise Fail("reading next_range did not complete the data exactly")
    h.set_config("calc.max_rows_display", 200)
    try:
        few = h.call("calc_read_range", range_name="A1:B1500")
        if len(few.get("result", [])) != 200:
            raise Fail("changing Max Rows Display had no effect: %s rows"
                       % len(few.get("result", [])))
    finally:
        h.set_config("calc.max_rows_display", 1000)
    return ("Writer capped at 50 000 with hint, max_chars and the setting "
            "apply; Calc 1000 + next_range = all 1500 rows, setting applies")


def check_markdown_exchange(h):
    """Markdown in, Markdown out, and the setting chooses the default (#2650).

    Markdown given to text_apply_range went through the HTML filter and
    landed as literal '#' and '**' (#2635); and the format setting was read
    but never declared, so reads were always HTML.
    """
    h.reset()
    h.call("doc_create", doc_type="writer")
    md = ("# Quarterly Report\n\nSales reached **4.2 million**.\n\n"
          "## Regions\n\n- North\n- South\n\n"
          "| Region | Sales |\n|---|---|\n| North | 3 |\n| South | 1 |\n")
    applied = h.call("text_apply_range", target="full", content=md)
    if applied.get("status") != "ok":
        raise Fail("text_apply_range refused Markdown: %s" % applied)
    outline = [n.get("title") for n in _flatten_outline(
        h.call("nav_outline").get("outline", []))]
    if outline[:2] != ["Quarterly Report", "Regions"]:
        raise Fail("Markdown headings did not become headings: %s" % outline)
    text = " ".join(p.get("text", "") for p in
                    h.call("text_read", count=20).get("paragraphs", []))
    if "**" in text or "# " in text:
        raise Fail("Markdown syntax landed literally: %r" % text[:200])
    bold = h.uno_run(
        "d=desktop.getCurrentComponent()\n"
        "import json\n"
        "out=None\n"
        "e=d.getText().createEnumeration()\n"
        "while e.hasMoreElements():\n"
        "    p=e.nextElement()\n"
        "    if not p.supportsService('com.sun.star.text.Paragraph'): continue\n"
        "    for r in p.createEnumeration():\n"
        "        if '4.2 million' in r.getString():\n"
        "            out=r.getPropertyValue('CharWeight')\n"
        "print(json.dumps(out))\n")
    if bold is not None and bold < 150:
        raise Fail("**4.2 million** is not bold (CharWeight %s)" % bold)
    tables = h.call("table_list").get("tables") or []

    as_md = h.call("text_get_range", scope="full", format="markdown")
    as_html = h.call("text_get_range", scope="full", format="html")
    if as_md.get("format") != "markdown" or "# Quarterly Report" not in \
            as_md.get("content", ""):
        raise Fail("format=markdown did not return Markdown: %s"
                   % as_md.get("content", "")[:120])
    if as_html.get("format") != "html" or "<h1" not in as_html.get(
            "content", "").lower():
        raise Fail("format=html did not return HTML")

    default = h.call("text_get_range", scope="full")
    if default.get("format") != "markdown":
        raise Fail("the default format is not Markdown (#2650): %s"
                   % default.get("format"))
    h.set_config("core.document_format", "html")
    try:
        setting = h.call("text_get_range", scope="full")
        if setting.get("format") != "html":
            raise Fail("the Document format setting did not change the "
                       "default: %s" % setting.get("format"))
    finally:
        h.set_config("core.document_format", "markdown")

    # Round trip: read as Markdown, write it back, same structure.
    h.call("text_apply_range", target="full", content=as_md["content"],
           format="markdown")
    again = [n.get("title") for n in _flatten_outline(
        h.call("nav_outline").get("outline", []))]
    tables_again = h.call("table_list").get("tables") or []
    if again != outline or len(tables_again) != len(tables):
        raise Fail("Markdown round trip changed the structure: headings "
                   "%s -> %s, tables %d -> %d"
                   % (outline, again, len(tables), len(tables_again)))
    return ("Markdown imported as headings%s%s; Markdown by default, html "
            "per call and by setting; round trip keeps %d headings, "
            "%d table(s)"
            % ("" if bold is None else ", bold",
               ", table" if tables else " (no table: filter)",
               len(again), len(tables_again)))


def _flatten_outline(nodes):
    for n in nodes:
        yield n
        yield from _flatten_outline(n.get("children", []))


def check_report_building_blocks(h):
    """Page numbers, a table of contents and a page break (#2634).

    "Page <page>" in a footer used to stay literal text, and nothing could
    insert a table of contents or a page break. Saved as .docx and read in
    the XML, so the fields are real ones Word understands.
    """
    path = h.doc("report.docx")
    h.reset()
    h.call("doc_create", doc_type="writer")
    h.call("text_apply_range", target="full", content=(
        "<h1>Quarterly Report</h1><p>Intro.</p>"
        "<h2>Sales</h2><p>Up.</p><h2>Costs</h2><p>Down.</p>"))
    foot = h.call("header_footer_set", region="footer",
                  text="Page {page} of {pages}")
    if foot.get("status") != "ok" or foot.get("fields") != ["page", "pages"]:
        raise Fail("footer fields not inserted: %s" % foot)
    bad = h.call("header_footer_set", region="header", text="{chapter}")
    if bad.get("status") == "ok" or "{page}" not in json.dumps(bad):
        raise Fail("an unknown field was not refused with the known ones")

    toc = h.call("doc_insert_toc", position="after_heading")
    if toc.get("status") != "ok" or toc.get("entries", 0) < 3:
        raise Fail("table of contents not inserted or empty: %s" % toc)
    again = h.call("doc_insert_toc")
    if again.get("code") != "toc_exists":
        raise Fail("a second table of contents was not refused: %s" % again)

    paras = h.call("text_read", count=40).get("paragraphs", [])
    costs = next((p["index"] for p in paras if p.get("text") == "Costs"), None)
    if costs is None:
        raise Fail("cannot find the Costs heading: %s" % paras)
    brk = h.call("text_insert_break", paragraph_index=costs, type="page")
    if brk.get("status") != "ok":
        raise Fail("text_insert_break failed: %s" % brk)

    saved = h.call("doc_save_as", target_path=path)
    if saved.get("status") != "ok":
        raise Fail("saving as .docx failed: %s" % saved)
    with zipfile.ZipFile(path) as z:
        names = z.namelist()
        footers = "".join(z.read(n).decode("utf-8", "replace")
                          for n in names if n.startswith("word/footer"))
        body = z.read("word/document.xml").decode("utf-8", "replace")
    missing = [w for w, where in (("PAGE", footers), ("NUMPAGES", footers))
               if w not in where]
    # Word stores a table of contents as a TOC field built from outline
    # levels ("TOC \\o", possibly with other switches between).
    if not re.search(r"TOC\s[^<]*\\o", body):
        missing.append("TOC field")
    if "Page {page}" in footers or "<page>" in footers:
        missing.append("literal token left in the footer")
    if 'w:type="page"' not in body and "w:pageBreakBefore" not in body:
        missing.append("page break")
    if missing:
        at = body.find("TOC")
        raise Fail("the saved .docx lacks: %s (TOC context: %r)"
                   % (", ".join(missing), body[max(0, at - 80):at + 120]))
    return ("footer PAGE/NUMPAGES fields, TOC with %d entries, page break — "
            "all in the .docx" % toc["entries"])


def check_close_after_rewrite(h):
    """Closing a rewritten document does not abort LibreOffice (#2651).

    doc_close ran inside the undo context Nelson opens around every
    mutation, so the document was destroyed with a list action still open;
    after full rewrites involving a table, ~SfxUndoArray aborted the whole
    office. Three rewrite-and-close rounds, then LibreOffice must answer.
    """
    md = ("# Report\n\nSome **bold** text.\n\n"
          "| Region | Sales |\n|---|---|\n| North | 3 |\n| South | 1 |\n")
    for round_ in range(3):
        h.reset()
        h.call("doc_create", doc_type="writer")
        h.call("text_apply_range", target="full", content=md)
        h.call("text_apply_range", target="full", content=md + "\nMore.\n")
        closed = h.call("doc_close")
        if closed.get("status") != "ok":
            raise Fail("round %d: doc_close failed: %s" % (round_ + 1, closed))
        listed = h.call("doc_list_open")
        if listed.get("status") != "ok":
            raise Fail("round %d: LibreOffice stopped answering after "
                       "doc_close: %s" % (round_ + 1, listed))
    return "3 rewrite-and-close rounds, LibreOffice still answering"


def check_array_formulas(h):
    """FILTER/SORT results come back whole, or not at all (#2631).

    LibreOffice does not spill: written to one cell, =SORT(FILTER(...))
    showed one value and dropped the rest, with status ok.
    """
    h.reset()
    h.call("doc_create", doc_type="calc")
    rows = [["country", "year", "co2"]]
    data = [["A", 2021, 5], ["B", 2022, 30], ["C", 2022, 10], ["D", 2020, 7],
            ["E", 2022, 20], ["F", 2021, 1], ["G", 2022, 40]]
    rows += data
    h.call("calc_write_range", start_cell="A1", values=rows)
    expected = sorted([r for r in data if r[1] == 2022], key=lambda r: -r[2])

    res = h.call("calc_write_formula", range_name="E1",
                 formula_or_values="=SORT(FILTER(A2:C8;B2:B8=2022);3;-1)")
    if res.get("status") != "ok" or res.get("rows") != len(expected) \
            or res.get("columns") != 3:
        raise Fail("array formula not entered over its result: %s" % res)
    got = h.call("calc_read_range", range_name="E1:G%d" % len(expected))
    values = [[c["value"] for c in row] for row in got["result"]]
    want = [[r[0], float(r[1]), float(r[2])] for r in expected]
    if values != want:
        raise Fail("array result %s, expected %s" % (values, want))
    last = got["result"][-1][-1]
    if last.get("array_range") != "E1:G%d" % len(expected):
        raise Fail("calc_read_range does not report the array range: %s"
                   % last)

    none = h.call("calc_write_formula", range_name="J1",
                  formula_or_values="=FILTER(A2:C8;B2:B8=1999)")
    if none.get("code") != "formula_error":
        raise Fail("a FILTER with no match was not reported: %s" % none)

    h.call("calc_write_range", start_cell="M2", values=[["keep me"]])
    blocked = h.call("calc_write_formula", range_name="L1",
                     formula_or_values="=SORT(FILTER(A2:C8;B2:B8=2022);3;-1)")
    kept = h.call("calc_read_range", range_name="L1")["result"][0][0]
    if blocked.get("code") != "target_not_empty" or kept.get("value"):
        raise Fail("an occupied target was overwritten or not refused: %s"
                   % blocked)

    scalar = h.call("calc_write_formula", range_name="I1",
                    formula_or_values="=SUM(FILTER(C2:C8;B2:B8=2022))")
    total = h.call("calc_read_range", range_name="I1")["result"][0][0]
    if scalar.get("array") or total.get("value") != 100.0 \
            or total.get("array_range"):
        raise Fail("=SUM(FILTER()) should stay a single cell worth 100: %s %s"
                   % (scalar, total))

    small = h.call("calc_write_formula", range_name="E20:G21",
                   formula_or_values="=SORT(FILTER(A2:C8;B2:B8=2022);3;-1)")
    if "cut" not in (small.get("warning") or ""):
        raise Fail("a too-small explicit range gave no warning: %s" % small)
    return ("SORT(FILTER) over E1:G%d with the right values; no-match error, "
            "occupied target refused, SUM(FILTER) scalar, cut range warned"
            % len(expected))


def check_sheet_analysis(h):
    """Read compactly, profile a sheet, and query it without changing it (#2630).

    Answering "top emitters of 2022" meant reading megabytes cell by cell,
    sorting the user's table in place, or knowing AGGREGATE.
    """
    h.reset()
    h.call("doc_create", doc_type="calc")
    table = [["country", "year", "iso_code", "co2"],
             ["China", 2022, "CHN", 11711.808], ["World", 2022, "", 37149.8],
             ["United States", 2022, "USA", 5055.403],
             ["India", 2022, "IND", 2831.132], ["China", 2021, "CHN", 11472],
             ["Japan", 2022, "JPN", 1029.645], ["Russia", 2022, "RUS", "=1675+0.461"]]
    h.call("calc_write_range", start_cell="A1", values=table)

    cells = h.call("calc_read_range", range_name="A1:D8")["result"]
    rows = h.call("calc_read_range", range_name="A1:D8", format="rows")
    compact = rows.get("result", {})
    if [[c["value"] for c in r] for r in cells] != compact.get("rows"):
        raise Fail("format=rows values differ from format=cells: %s"
                   % compact)
    if compact.get("formulas", {}).get("D8") != "=1675+0.461":
        raise Fail("format=rows does not list the formula: %s" % compact)

    overview = h.call("calc_sheet_overview")
    headers = [c.get("header") for c in overview.get("columns", [])]
    types = [c.get("type") for c in overview.get("columns", [])]
    if headers != ["country", "year", "iso_code", "co2"] \
            or types[1] != "number" or len(overview.get("sample_rows", [])) != 5:
        raise Fail("calc_sheet_overview lacks headers/types/sample: %s"
                   % {k: overview.get(k) for k in ("columns", "sample_rows")})

    top = h.call("calc_query",
                 where=[{"column": "year", "op": "=", "value": 2022},
                        {"column": "iso_code", "op": "not_empty"}],
                 select=["country", "co2"], order_by="co2 desc", limit=3)
    if top.get("rows") != [["China", 11711.808], ["United States", 5055.403],
                           ["India", 2831.132]] or top.get("matched") != 5:
        raise Fail("calc_query top 3 wrong: %s" % top)
    grouped = h.call("calc_query", group_by=["country"],
                     aggregate=[{"column": "co2", "fn": "sum", "as": "total"}],
                     order_by="total desc", limit=2)
    if grouped.get("rows") != [["World", 37149.8], ["China", 23183.808]]:
        raise Fail("calc_query group_by wrong: %s" % grouped)
    bad = h.call("calc_query", where=[{"column": "nope", "op": "="}])
    if bad.get("code") != "invalid_query" or "Headers" not in bad.get(
            "message", ""):
        raise Fail("an unknown column did not list the headers: %s" % bad)
    after = h.call("calc_read_range", range_name="A2:A3", format="rows")
    if after["result"]["rows"] != [["China"], ["World"]]:
        raise Fail("calc_query changed the sheet")
    return "rows format = cells, overview with headers, query top-N and " \
           "group_by right, sheet untouched"


def check_planning_sheet(h):
    """ISO dates become dates; columns can be sized and panes frozen (#2632).

    "2026-10-01" was stored as text, and nothing could widen a column or
    freeze a header row.
    """
    h.reset()
    h.call("doc_create", doc_type="calc")
    h.call("calc_set_style", range_name="C3", number_format="DD/MM/YYYY")
    wrote = h.call("calc_write_range", start_cell="A1", values=[
        ["Task", "Owner", "Start", "Days", "End", "Code"],
        ["Kick-off meeting with every stakeholder", "Ana", "2026-10-01", 3,
         "=C2+D2-1", "00123"],
        ["Design", "Ben", "2026-10-06", 5, "=C3+D3-1", "'2026-10-06"],
        ["Review", "Cy", "2026-02-30", 1, "", "1-2"],
    ])
    if wrote.get("dates") != 2:
        raise Fail("expected 2 ISO dates converted, got %s" % wrote)
    cells = h.call("calc_read_range", range_name="A2:F4")["result"]
    start, end, code = cells[0][2], cells[0][4], cells[0][5]
    if start.get("type") != "value" or start.get("value") != 46296.0:
        raise Fail("2026-10-01 is not the date 46296: %s" % start)
    if end.get("value") != 46298.0:
        raise Fail("C2+D2-1 did not compute on a date: %s" % end)
    # Numeric strings were already written as numbers, as typing them in
    # Calc does: "00123" is 123. Only ISO dates are new.
    if code.get("value") != 123.0:
        raise Fail("00123 is not written as it was before (123): %s" % code)
    if cells[1][5].get("value") != "2026-10-06" or cells[1][5].get(
            "type") != "text":
        raise Fail("an apostrophe did not keep text: %s" % cells[1][5])
    if cells[2][2].get("type") != "text" or cells[2][5].get("value") != "1-2":
        raise Fail("invalid date or 1-2 was converted: %s" % cells[2])
    # Compare what Calc displays: format codes are shown in the profile's
    # language (AAAA-MM-JJ in French), the rendered dates are not.
    shown = h.uno_run(
        "d=desktop.getCurrentComponent(); s=d.getSheets().getByIndex(0)\n"
        "print(json.dumps([s.getCellRangeByName(n).getCellByPosition(0,0)"
        ".getString() for n in ('C2','C3')]))\n")
    if shown is not None and shown != ["2026-10-01", "06/10/2026"]:
        raise Fail("dates display as %s: expected 2026-10-01 (ISO format "
                   "set) and 06/10/2026 (the agent's DD/MM/YYYY kept)" % shown)

    fit = h.call("calc_columns", action="autofit", columns="A")
    if fit.get("status") != "ok" or fit["after_mm"]["A"] <= fit["before_mm"]["A"]:
        raise Fail("autofit did not widen column A: %s" % fit)
    width = h.call("calc_columns", action="width", columns="B:C", width_mm=30)
    if width.get("after_mm") != {"B": 30.0, "C": 30.0}:
        raise Fail("width not applied: %s" % width)
    frozen = h.call("calc_columns", action="freeze", cell="B2")
    if not frozen.get("frozen"):
        raise Fail("panes not frozen: %s" % frozen)
    bad = h.call("calc_columns", action="width", columns="A1:C3", width_mm=20)
    if bad.get("code") != "invalid_params":
        raise Fail("a cell range was accepted as columns: %s" % bad)
    return ("2 ISO dates as dates (agent format kept), text left alone; "
            "autofit, width and freeze applied")


def check_chart_legend_and_params(h):
    """Legends by default for several series; foreign parameters refused (#2641).

    has_legend was accepted by calc_chart create and silently dropped: it
    belongs to edit, and merged tools passed any action's parameter along.
    """
    h.reset()
    h.call("doc_create", doc_type="calc")
    h.call("calc_write_range", start_cell="A1", values=[
        ["Year", "China", "USA", "India", "Russia", "Japan"],
        [2020, 10.9, 4.7, 2.4, 1.6, 1.0], [2021, 11.5, 5.0, 2.7, 1.7, 1.0],
        [2022, 11.7, 5.1, 2.8, 1.7, 1.0]])

    def legend(name):
        return h.call("calc_chart", action="info",
                      chart_name=name).get("has_legend")

    five = h.call("calc_chart", action="create", chart_type="line",
                  data_range="A1:F4", position="H2")
    if five.get("series") != 5 or not five.get("has_legend") \
            or legend(five.get("chart_name")) is not True:
        raise Fail("5 series should get a legend by default: %s" % five)
    off = h.call("calc_chart", action="create", chart_type="line",
                 data_range="A1:F4", position="H20", has_legend=False)
    if legend(off.get("chart_name")) is not False:
        raise Fail("has_legend=false was not applied: %s" % off)
    one = h.call("calc_chart", action="create", chart_type="bar",
                 data_range="A1:B4", position="H40")
    if one.get("series") != 1 or legend(one.get("chart_name")) is not False:
        raise Fail("a single series should have no legend: %s" % one)
    foreign = h.call("calc_chart", action="create", chart_type="bar",
                     data_range="A1:B4", chart_name="Chart_0")
    if foreign.get("code") != "invalid_params" \
            or "chart_name" not in foreign.get("message", ""):
        raise Fail("a parameter of another action was not refused: %s"
                   % foreign)
    return "legend on 5 series, off on request and for 1 series; " \
           "another action's parameter refused by name"


def check_table_text(h):
    """Text in table cells is searchable and commentable (#2637).

    text_search skipped table cells, and comment_add failed on text found in
    one ("End of content node...") with retryable: true.
    """
    h.reset()
    h.call("doc_create", doc_type="writer")
    h.call("text_apply_range", target="full", content=(
        "<p>Article 17: the right to be forgotten.</p>"
        "<table><tr><td>right to be forgotten</td><td>other</td></tr>"
        "<tr><td>none</td><td>the right to be forgotten applies</td></tr>"
        "</table><p>End.</p>"))
    found = h.call("text_search", pattern="right to be forgotten",
                   backend="direct", max_results=10)
    cells = sorted((m.get("table"), m.get("cell")) for m in
                   found.get("matches", []) if m.get("source") == "table_cell")
    if found.get("count") != 3 or found.get("table_count") != 2 \
            or [c for _, c in cells] != ["A1", "B2"]:
        raise Fail("expected 1 body + 2 cell matches (A1, B2): %s"
                   % {k: found.get(k) for k in
                      ("count", "body_count", "table_count")})
    first = h.call("comment_add", search_text="right to be forgotten",
                   content="body note", author="smoke")
    second = h.call("comment_add", search_text="right to be forgotten",
                    occurrence=2, content="cell note", author="smoke")
    if first.get("status") != "ok" or second.get("status") != "ok":
        raise Fail("comments not added: %s / %s" % (first, second))
    if (second.get("anchor") or {}).get("in") != "table_cell":
        raise Fail("the second occurrence is in a cell: %s" % second)
    listed = h.call("comment_list").get("comments", [])
    if len([c for c in listed if c.get("author") == "smoke"]) != 2:
        raise Fail("comment_list does not show both comments: %s" % listed)
    import datetime
    today = datetime.date.today().isoformat()
    if any(not (c.get("date") or "").startswith(today)
           for c in listed if c.get("author") == "smoke"):
        raise Fail("new comments are not dated today (LibreOffice shows "
                   "'(no date)'): %s" % [c.get("date") for c in listed])
    missing = h.call("comment_add", search_text="not in this document",
                     content="x")
    if missing.get("code") != "text_not_found" or missing.get("retryable"):
        raise Fail("absent text should be text_not_found, not retryable: %s"
                   % missing)
    return "3 matches incl. cells A1 and B2; dated comments in body and " \
           "cell; absent text not retryable"


def check_paragraph_cell(h):
    """text_paragraph can target a paragraph inside a table cell."""
    h.reset()
    h.call("doc_create", doc_type="writer")
    h.call("text_apply_range", target="full", content=(
        "<p>Body.</p><table><tr><td>A1</td><td>B1 first</td></tr></table>"))
    listed = h.call("table_list")
    if not listed.get("tables"):
        raise Fail("no table was created: %s" % listed)
    name = listed["tables"][0]["name"]

    # Add a second paragraph to A2 from outside Nelson.
    added = h.uno_run(
        FIND_WRITER_DOC +
        "t=d.getTextTables().getByName(%r).getCellByName('B1')\n"
        "x=t.getText(); c=x.createTextCursor(); c.gotoEnd(False)\n"
        "x.insertControlCharacter(c, 0, False)\n"
        "x.insertString(c, 'B1 second', False)\n"
        "e=t.createEnumeration(); out=[]\n"
        "while e.hasMoreElements(): out.append(e.nextElement().getString())\n"
        "print(json.dumps(out))\n" % name)
    if added is None:
        return "SKIPPED — out-of-band UNO failed: %s" % h.uno_last_error
    if added != ["B1 first", "B1 second"]:
        raise Fail("could not make two cell paragraphs: %s" % added)

    result = h.call("text_paragraph", table=name, cell="B1",
                    cell_paragraph=1,
                    indent={"before_text": 7.51, "first_line": -7.51},
                    spacing={"above": 4.9})
    if result.get("status") != "ok" or result.get("count") != 1:
        raise Fail("text_paragraph cell apply failed: %s" % result)
    item = (result.get("paragraphs") or [{}])[0]
    if (item.get("table") != name or item.get("cell") != "B1"
            or item.get("cell_paragraph") != 1):
        raise Fail("cell target was not reported: %s" % item)

    # Read the live cell paragraphs over UNO, not the tool's own answer.
    state = h.uno_run(
        FIND_WRITER_DOC +
        "t=d.getTextTables().getByName(%r).getCellByName('B1')\n"
        "e=t.createEnumeration(); out=[]\n"
        "while e.hasMoreElements():\n"
        " p=e.nextElement()\n"
        " out.append([p.getString(), p.getPropertyValue('ParaLeftMargin'),"
        " p.getPropertyValue('ParaFirstLineIndent'),"
        " p.getPropertyValue('ParaTopMargin')])\n"
        "print(json.dumps(out))\n" % name)
    if state is None:
        return "SKIPPED — uno module unavailable for the out-of-band check"
    if len(state) != 2 or state[0][0] != "B1 first" or state[1][0] != "B1 second":
        raise Fail("cell paragraphs changed unexpectedly: %s" % state)
    if any(state[0][1:]):
        raise Fail("the wrong cell paragraph was edited: %s" % state)
    # UNO margins are in 1/100 mm: 7.51 mm -> 751, -7.51 -> -751, 4.9 -> 490.
    for got, want in zip(state[1][1:], (751, -751, 490)):
        if abs(got - want) > 5:
            raise Fail("Para properties in the live cell: %s" % state)

    via_locator = h.call("text_paragraph",
                         locator="table_cell:%s.B1" % name, action="get")
    reported = (via_locator.get("paragraphs") or [{}])[0]
    if (reported.get("cell") != "B1"
            or reported.get("before") != reported.get("after")):
        raise Fail("table_cell locator did not read the cell: %s" % via_locator)
    for bad, word in (
            ({"table": name, "cell": "Z9"}, "Cell"),
            ({"table": name, "cell": "B1", "cell_paragraph": 9}, "out of range"),
            ({"table": name, "cell": "B1", "paragraph_index": 0},
             "cannot be combined"),
            ({"paragraph_index": 0, "indent": {"befor_text": 5}},
             "unknown field"),
            ({"paragraph_index": 0, "indent": {"automatic": "false"}},
             "boolean")):
        refused = h.call("text_paragraph", **bad)
        if refused.get("status") == "ok" or word not in json.dumps(refused):
            raise Fail("a bad cell target was not refused: %s" % refused)
    return "cell paragraph edited; UNO saw the indents; locator and validation work"


def check_table_get_vertical(h):
    """table_set writes cell VertOrient; table_get reads the table back."""
    h.reset()
    h.call("doc_create", doc_type="writer")
    h.call("text_apply_range", target="full", content=(
        "<p>Body.</p><table><tr><td>A1</td><td>B1</td></tr>"
        "<tr><td>A2</td><td>B2</td></tr></table>"))
    listed = h.call("table_list")
    if not listed.get("tables"):
        raise Fail("no table was created: %s" % listed)
    name = listed["tables"][0]["name"]

    before = h.call("table_get", table_name=name)
    if (before.get("status") != "ok" or before.get("rows") != 2
            or before.get("cols") != 2):
        raise Fail("table_get did not read the shape: %s" % before)

    applied = h.call("table_set", table_name=name, vertical="center",
                     alignment="center", bg_color="#FFFF00",
                     repeat_header=True)
    if (applied.get("status") != "ok" or "vertical" not in applied.get(
            "updated", []) or applied.get("vertical_cells") != 4):
        raise Fail("table_set vertical failed: %s" % applied)

    got = h.call("table_get", table_name=name, include_cells=True)
    if got.get("status") != "ok":
        raise Fail("table_get failed: %s" % got)
    layout = got.get("layout") or {}
    if (layout.get("alignment") != "center"
            or layout.get("bg_color") != "#FFFF00"
            or layout.get("repeat_header") is not True
            or layout.get("width_mm", 0) <= 0):
        raise Fail("table_get layout is wrong: %s" % layout)
    if (got.get("vertical") != "center" or got.get("vertical_cells") != 4
            or len(got.get("cells", [])) != 4
            or any(c.get("vertical") != "center" for c in got["cells"])):
        raise Fail("table_get did not read back vertical alignment: %s" % got)

    # Read the live cells from outside Nelson, not from the tool's answer.
    query = (
        FIND_WRITER_DOC +
        "t=d.getTextTables().getByName(%r)\n"
        "out=[t.getCellByName(n).getPropertyValue('VertOrient') "
        "for n in t.getCellNames()]\n"
        "print(json.dumps(out))\n" % name)
    live = h.uno_run(query)
    if live is None:
        return "SKIPPED — out-of-band UNO failed: %s" % h.uno_last_error
    # UNO VertOrient enum: 2 = CENTER, 3 = BOTTOM (the tool names are strings).
    if sorted(live) != [2, 2, 2, 2]:
        raise Fail("UNO saw VertOrient %s, expected all 2 (CENTER)" % live)

    bad = h.call("table_set", table_name=name, vertical="middle")
    if bad.get("status") == "ok" or "vertical" not in json.dumps(bad):
        raise Fail("an invalid vertical alignment was not refused: %s" % bad)

    # Invalid table_set fields are refused before anything is applied:
    # width/backcolor read back over UNO must be exactly as before.
    layout_before = h.uno_run(
        FIND_WRITER_DOC +
        "t=d.getTextTables().getByName(%r)\n"
        "print(json.dumps([t.getPropertyValue('Width'),"
        " t.getPropertyValue('BackColor')]))\n" % name)
    if layout_before is None:
        return "SKIPPED — out-of-band UNO failed: %s" % h.uno_last_error
    for invalid in ({"width_mm": 150, "bg_color": "rebeccapurple"},
                    {"column_widths": [-1, 2]},
                    {"column_widths": [0, 0]},
                    {"equal_columns": True, "column_widths": [1, 1]},
                    {"header_rows": -1},
                    {"width_mm": -5}):
        refused = h.call("table_set", table_name=name, **invalid)
        if (refused.get("status") != "error"
                or refused.get("code") != "invalid_params"
                or refused.get("retryable") is not False):
            raise Fail("invalid table_set %s was not refused: %s"
                       % (invalid, refused))
    layout_after = h.uno_run(
        FIND_WRITER_DOC +
        "t=d.getTextTables().getByName(%r)\n"
        "print(json.dumps([t.getPropertyValue('Width'),"
        " t.getPropertyValue('BackColor')]))\n" % name)
    if layout_after != layout_before:
        raise Fail("a refused table_set still mutated the table: %s -> %s"
                   % (layout_before, layout_after))

    h.call("table_set", table_name=name, vertical="bottom")
    again = h.uno_run(query)
    if again is None or sorted(again) != [3, 3, 3, 3]:
        raise Fail("UNO saw VertOrient %s after bottom" % again)
    if h.call("table_get", table_name=name).get("vertical") != "bottom":
        raise Fail("table_get did not report bottom")
    return "shape/layout read back; VertOrient 2 then 3 seen by UNO; bad value refused"


def check_table_get_content(h):
    """table_get(include_content) returns cell strings together with layout."""
    h.reset()
    h.call("doc_create", doc_type="writer")
    h.call("text_apply_range", target="full", content=(
        "<p>Body.</p><table><tr><td>A1</td><td>B1</td></tr>"
        "<tr><td>A2</td><td>B2</td></tr></table>"))
    listed = h.call("table_list")
    if not listed.get("tables"):
        raise Fail("no table was created: %s" % listed)
    name = listed["tables"][0]["name"]

    plain = h.call("table_get", table_name=name)
    if "data" in plain:
        raise Fail("table_get returned contents without include_content")

    got = h.call("table_get", table_name=name, include_content=True)
    if got.get("status") != "ok" or got.get("data") != [
            ["A1", "B1"], ["A2", "B2"]]:
        raise Fail("table_get did not read cell contents: %s" % got)
    if not got.get("layout") or got.get("vertical_cells") != 4:
        raise Fail("include_content dropped the layout: %s" % got)

    # Read the live cells from outside Nelson, not from the tool's answer.
    # Sorting both sides avoids depending on getCellNames() row order.
    query = (
        FIND_WRITER_DOC +
        "t=d.getTextTables().getByName(%r)\n"
        "out=[t.getCellByName(n).getString() "
        "for n in t.getCellNames()]\n"
        "print(json.dumps(out))\n" % name)
    live = h.uno_run(query)
    if live is None:
        return "SKIPPED — out-of-band UNO failed: %s" % h.uno_last_error
    returned = [cell for row in got["data"] for cell in row]
    if sorted(returned) != sorted(live):
        raise Fail("UNO saw cell strings %s, table_get returned %s"
                   % (live, got["data"]))
    return "cell strings read by table_get match the live UNO document"


def check_table_structure_position(h):
    """table_structure inserts above/below/before/after and by cell name."""
    h.reset()
    h.call("doc_create", doc_type="writer")
    h.call("text_apply_range", target="full", content=(
        "<p>Body.</p><table><tr><td>A1</td><td>B1</td></tr>"
        "<tr><td>A2</td><td>B2</td></tr></table>"))
    listed = h.call("table_list")
    if not listed.get("tables"):
        raise Fail("no table was created: %s" % listed)
    name = listed["tables"][0]["name"]

    def contents():
        return h.call("table_list", table_name=name).get("data")

    if contents() != [["A1", "B1"], ["A2", "B2"]]:
        raise Fail("the starting table is not 2x2: %s" % contents())

    below = h.call("table_structure", table_name=name, action="add",
                   axis="rows", at_index=0, position="below")
    if (below.get("status") != "ok" or below.get("effective_index") != 1):
        raise Fail("row below index 0 was not inserted: %s" % below)
    if contents() != [["A1", "B1"], ["", ""], ["A2", "B2"]]:
        raise Fail("the new row is in the wrong place: %s" % contents())

    after = h.call("table_structure", table_name=name, action="add",
                   axis="columns", cell="A1", position="after")
    if (after.get("status") != "ok" or after.get("effective_index") != 1):
        raise Fail("column after cell A1 was not inserted: %s" % after)
    if contents() != [["A1", "", "B1"], ["", "", ""],
                      ["A2", "", "B2"]]:
        raise Fail("the new column is in the wrong place: %s" % contents())

    counts = h.uno_run(
        FIND_WRITER_DOC +
        "t=d.getTextTables().getByName(%r)\n"
        "print(json.dumps([t.getRows().getCount(), "
        "t.getColumns().getCount()]))\n" % name)
    if counts is None:
        return "SKIPPED — out-of-band UNO failed: %s" % h.uno_last_error
    if counts != [3, 3]:
        raise Fail("UNO saw %s rows/columns, expected [3, 3]" % counts)

    for bad in (
            {"action": "add", "axis": "rows", "at_index": 0,
             "position": "before"},
            {"action": "add", "axis": "rows", "position": "above"},
            {"action": "delete", "axis": "rows", "at_index": 0,
             "position": "below"},
            {"action": "add", "axis": "rows", "count": 0},
            {"action": "add", "axis": "rows", "count": -1},
            {"action": "add", "axis": "rows", "at_index": -1,
             "position": "below"}):
        refused = h.call("table_structure", table_name=name, **bad)
        if (refused.get("status") == "ok"
                or refused.get("retryable") is not False):
            raise Fail("an invalid position was accepted: %s" % refused)
    counts = h.uno_run(
        FIND_WRITER_DOC +
        "t=d.getTextTables().getByName(%r)\n"
        "print(json.dumps([t.getRows().getCount(), "
        "t.getColumns().getCount()]))\n" % name)
    if counts != [3, 3]:
        raise Fail("a refused structure change still mutated the table: "
                   "UNO saw %s rows/columns, expected [3, 3]" % counts)
    return "row below, column after A1; 3x3 seen by UNO; bad combinations refused"


def check_table_cells_merge_split(h):
    """table_cells merges/splits cells; UNO sees the shape, not the tool."""

    def new_table(rows):
        h.reset()
        h.call("doc_create", doc_type="writer")
        cells = "".join("<tr>%s</tr>" % "".join(
            "<td>%s%d</td>" % (chr(ord("A") + col), row + 1)
            for col in range(2)) for row in range(rows))
        h.call("text_apply_range", target="full", content=(
            "<p>Body.</p><table>%s</table>" % cells))
        listed = h.call("table_list")
        if not listed.get("tables"):
            raise Fail("no table was created: %s" % listed)
        return listed["tables"][0]["name"]

    def snapshot(name):
        return h.uno_run(
            FIND_WRITER_DOC + "t=d.getTextTables().getByName(%r)\n"
            "n=list(t.getCellNames())\n"
            "print(json.dumps({'names':n,'rows':t.getRows().getCount(),"
            "'cols':t.getColumns().getCount(),"
            "'texts':[t.getCellByName(x).getString() for x in n]}))\n" % name)

    # Merge A1:B1. The cell count must drop and both texts must survive.
    name = new_table(3)
    before = snapshot(name)
    if before is None:
        return "SKIPPED — out-of-band UNO failed: %s" % h.uno_last_error
    if before["rows"] != 3 or len(before["names"]) != 6:
        raise Fail("the starting table is not 3x2: %s" % before)
    merged = h.call("table_cells", table_name=name, action="merge",
                    cells=["A1", "B1"])
    if merged.get("status") != "ok":
        raise Fail("merge failed: %s" % merged)
    after_merge = snapshot(name)
    if after_merge is None:
        return "SKIPPED — out-of-band UNO failed: %s" % h.uno_last_error
    if len(after_merge["names"]) != 5:
        raise Fail("UNO saw %d cell names after merge, expected 5: %s"
                   % (len(after_merge["names"]), after_merge))
    if not any("A1" in (text or "") and "B1" in (text or "")
               for text in after_merge["texts"]):
        raise Fail("merged cell lost the original text: %s"
                   % after_merge["texts"])
    irregular = h.call("table_list", table_name=name)
    if irregular.get("irregular") is not True:
        raise Fail("merged table was not reported as irregular: %s" % irregular)
    # Existing row/column targeting must still work on an irregular table (#45).
    added = h.call("table_structure", table_name=name, action="add",
                   axis="rows", cell="A2")
    if added.get("status") != "ok":
        raise Fail("table_structure broke after a merge: %s" % added)

    # Direction follows the Writer dialog: horizontal adds rows, vertical adds
    # columns. The IDL prose says the opposite, so prove it against UNO.
    name = new_table(2)
    before = snapshot(name)
    if before is None:
        return "SKIPPED — out-of-band UNO failed: %s" % h.uno_last_error
    split_h = h.call("table_cells", table_name=name, action="split",
                     cells=["A1"], count=2, direction="horizontal")
    if split_h.get("status") != "ok":
        raise Fail("horizontal split failed: %s" % split_h)
    after_h = snapshot(name)
    if after_h is None:
        return "SKIPPED — out-of-band UNO failed: %s" % h.uno_last_error
    # `count` is the total number of pieces, so count=2 adds exactly one row.
    if (after_h["rows"] != before["rows"] + 1
            or after_h["cols"] != before["cols"]):
        raise Fail("horizontal split did not add rows (before=%s/%s, "
                   "after=%s/%s) — check split_direction_to_uno() and the docs"
                   % (before["rows"], before["cols"],
                      after_h["rows"], after_h["cols"]))
    if not any("A1" in (text or "") for text in after_h["texts"]):
        raise Fail("split lost the cell text: %s" % after_h["texts"])

    name = new_table(2)
    before = snapshot(name)
    if before is None:
        return "SKIPPED — out-of-band UNO failed: %s" % h.uno_last_error
    split_v = h.call("table_cells", table_name=name, action="split",
                     cells=["B2"], count=3, direction="vertical")
    if split_v.get("status") != "ok":
        raise Fail("vertical split failed: %s" % split_v)
    after_v = snapshot(name)
    if after_v is None:
        return "SKIPPED — out-of-band UNO failed: %s" % h.uno_last_error
    # A split on a lower row makes the table irregular; getColumns() still
    # counts the first row, so compare cell names instead of column count.
    # count=3 means three total pieces: B2/C2/D2, so two cells are added.
    if (len(after_v["names"]) != len(before["names"]) + 2
            or not {"C2", "D2"}.issubset(after_v["names"])
            or "E2" in after_v["names"]):
        raise Fail("vertical split did not add cells in row 2 "
                   "(before=%s, after=%s) — check split_direction_to_uno() "
                   "and the docs"
                   % (before["names"], after_v["names"]))

    for bad in (
            {"action": "merge", "cells": ["A1", "B3"]},
            {"action": "merge", "cells": ["A1", "B1"], "range": "A1:B1"},
            {"action": "merge", "cells": ["B2.1.1"]},
            {"action": "split", "cells": ["A1"], "count": 1,
             "direction": "horizontal"},
            {"action": "split", "cells": ["A1"]}):
        refused = h.call("table_cells", table_name=name, **bad)
        if (refused.get("status") == "ok"
                or refused.get("retryable") is not False):
            raise Fail("an invalid target was accepted: %s -> %s"
                       % (bad, refused))
    return ("merge kept both texts; horizontal split added rows, vertical "
            "added cells in the target row (UNO); irregular table still "
            "targetable; bad ranges refused")


def check_table_size(h):
    """Run all six Optimize Size commands in headless LO and verify via UNO.

    The out-of-band UNO snapshot confirms live geometry changes, not just the
    tool's response; this does not assert visual rendering.
    """
    h.reset()
    h.call("doc_create", doc_type="writer")
    h.call("text_apply_range", target="full", content=(
        "<p>Body.</p><table>"
        "<tr><td>x</td><td>a much much longer text</td><td>z</td></tr>"
        "<tr><td>x</td><td>y</td><td>z</td></tr>"
        "<tr><td>x</td><td>y</td><td>z</td></tr></table>"))
    listed = h.call("table_list")
    if not listed.get("tables"):
        raise Fail("no table was created: %s" % listed)
    name = listed["tables"][0]["name"]
    prefix = (FIND_WRITER_DOC
              + "t=d.getTextTables().getByName(%r)\n" % name)

    def snapshot():
        return h.uno_run(
            prefix
            + "r=t.getRows()\n"
            + "print(json.dumps({'heights':[r.getByIndex(i).getPropertyValue("
            "'Height') for i in range(r.getCount())],"
            "'auto':[bool(r.getByIndex(i).getPropertyValue('IsAutoHeight')) "
            "for i in range(r.getCount())],"
            "'seps':[s.Position for s in t.getPropertyValue("
            "'TableColumnSeparators')],"
            "'width':t.getPropertyValue('Width'),"
            "'rel':t.getPropertyValue('TableColumnRelativeSum')}))\n")

    def check_changed(result, before, after, columns=False):
        if columns:
            observed = (before["seps"] != after["seps"]
                        or before["width"] != after["width"])
        else:
            observed = (before["heights"] != after["heights"]
                        or before["auto"] != after["auto"])
        if result.get("changed") is not observed:
            raise Fail("%s changed=%r but UNO geometry says %r"
                       % (result.get("action"), result.get("changed"),
                          observed))

    def set_heights(values):
        body = prefix + "r=t.getRows()\n"
        for index, height in enumerate(values):
            body += ("q=r.getByIndex(%d); "
                     "q.setPropertyValue('IsAutoHeight',False); "
                     "q.setPropertyValue('Height',%d)\n" % (index, height))
        return h.uno_run(body + "print(json.dumps('ok'))\n")

    start = snapshot()
    if start is None:
        return "SKIPPED — out-of-band UNO failed: %s" % h.uno_last_error
    if len(start["heights"]) != 3 or len(start["seps"]) != 2:
        raise Fail("unexpected starting geometry: %s" % start)

    for action in ("distribute_rows", "optimal_row_height",
                   "minimal_row_height"):
        if set_heights([1000, 2000, 3000]) is None:
            return "SKIPPED — out-of-band UNO failed: %s" % h.uno_last_error
        before = snapshot()
        result = h.call("table_size", table_name=name, action=action)
        if result.get("status") != "ok":
            raise Fail("%s failed: %s" % (action, result))
        after = snapshot()
        if after is None:
            return "SKIPPED — out-of-band UNO failed: %s" % h.uno_last_error
        check_changed(result, before, after)
        if action == "distribute_rows":
            if max(after["heights"]) - min(after["heights"]) > 20:
                raise Fail("distribute_rows left uneven UNO heights: %s"
                           % after["heights"])
            reported = result.get("geometry_after", {}).get("row_heights_mm")
            expected = [round(value / 100.0, 2) for value in after["heights"]]
            if reported != expected:
                raise Fail("reported heights %s != UNO %s"
                           % (reported, expected))
        elif action == "optimal_row_height":
            if after["heights"] == before["heights"]:
                raise Fail("optimal_row_height changed nothing: %s"
                           % after["heights"])
        elif not any(after["auto"]):
            raise Fail("minimal_row_height left no auto-height row: %s"
                       % after["auto"])

    applied = h.call("table_size", table_name=name,
                     action="optimal_column_width")
    if applied.get("status") != "ok":
        raise Fail("optimal_column_width failed: %s" % applied)
    uneven = snapshot()
    if uneven is None:
        return "SKIPPED — out-of-band UNO failed: %s" % h.uno_last_error
    check_changed(applied, start, uneven, columns=True)
    if uneven["seps"] == start["seps"]:
        raise Fail("optimal_column_width changed no separator: %s"
                   % uneven["seps"])

    applied = h.call("table_size", table_name=name,
                     action="distribute_columns")
    if applied.get("status") != "ok":
        raise Fail("distribute_columns failed: %s" % applied)
    even = snapshot()
    if even is None:
        return "SKIPPED — out-of-band UNO failed: %s" % h.uno_last_error
    check_changed(applied, uneven, even, columns=True)
    expected = [round(even["rel"] * (i + 1) / 3)
                for i in range(len(even["seps"]))]
    if any(abs(got - want) > 20
           for got, want in zip(even["seps"], expected)):
        raise Fail("distribute_columns separators %s != even %s"
                   % (even["seps"], expected))

    applied = h.call("table_size", table_name=name,
                     action="minimal_column_width")
    if applied.get("status") != "ok":
        raise Fail("minimal_column_width failed: %s" % applied)
    minimal = snapshot()
    if minimal is None:
        return "SKIPPED — out-of-band UNO failed: %s" % h.uno_last_error
    check_changed(applied, even, minimal, columns=True)
    if minimal["seps"] == even["seps"]:
        raise Fail("minimal_column_width changed no separator: %s"
                   % minimal["seps"])

    bad = h.call("table_size", table_name=name, action="sideways")
    if bad.get("status") == "ok" or bad.get("retryable") is not False:
        raise Fail("an invalid action was accepted: %s" % bad)
    return ("all six Optimize Size commands ran; UNO saw even rows, optimal "
            "and minimal geometry, even columns; bad action refused")


def check_review_changes(h):
    """Tracked changes can be read and paged; page count is known (#2636).

    change_list gave type, author and date but not what changed, all at once;
    doc_stats reported page_count 0 on a long document.
    """
    h.reset()
    h.call("doc_create", doc_type="writer")
    para = "<p>The supervisory authority shall act. %s</p>" % ("filler " * 60)
    h.call("text_apply_range", target="full", content=para * 60)
    stats = h.call("doc_stats")
    if not stats.get("page_count"):
        raise Fail("doc_stats page_count is %r on a ~60-paragraph document"
                   % stats.get("page_count"))
    h.call("change_set", enabled=True)
    replaced = h.call("text_replace", search="supervisory authority",
                      replace="data protection authority", replace_all=True)
    if replaced.get("status") != "ok":
        raise Fail("tracked replace failed: %s" % replaced)
    page = h.call("change_list", limit=5)
    summary = page.get("summary", {})
    if summary.get("total") != 120 or page.get("returned") != 5 \
            or page.get("next_offset") != 5:
        raise Fail("expected 120 changes paged by 5: %s"
                   % {k: page.get(k) for k in
                      ("summary", "returned", "next_offset")})
    texts = {c.get("type"): c.get("text") for c in page.get("changes", [])}
    if not any("supervisory authority" in (t or "") or
               "data protection authority" in (t or "")
               for t in texts.values()):
        raise Fail("changes do not carry their text: %s" % page["changes"][:2])
    if any(c.get("paragraph_index") is None for c in page["changes"]):
        raise Fail("changes lack their paragraph: %s" % page["changes"][:2])
    deletes = h.call("change_list", type="delete", limit=500)
    if deletes.get("matched") != 60 or any(
            c.get("type", "").lower() != "delete"
            for c in deletes.get("changes", [])):
        raise Fail("type filter wrong: matched %s" % deletes.get("matched"))
    h.call("change_set", enabled=False)
    return "page_count %s; 120 changes with text and paragraph, paged and " \
           "filtered" % stats.get("page_count")


def check_change_author(h):
    """The agent's tracked changes carry writer.change_author (#2636).

    Writer signs changes with the user's name, so an agent's edits looked
    like the user's. Nelson swaps the profile name during the call; the
    user's own name must be back afterwards.
    """
    profile = (
        "from com.sun.star.beans import PropertyValue as P\n"
        "a=P(); a.Name='nodepath'; a.Value='/org.openoffice.UserProfile/Data'\n"
        "cp=c.ServiceManager.createInstanceWithContext("
        "'com.sun.star.configuration.ConfigurationProvider',c)\n"
        "d=cp.createInstanceWithArguments("
        "'com.sun.star.configuration.ConfigurationUpdateAccess',(a,))\n")
    user = h.uno_run(profile + "d.setPropertyValue('givenname','Smoke')\n"
                     "d.setPropertyValue('sn','User'); d.commitChanges()\n"
                     "print(json.dumps(d.getPropertyValue('givenname')))\n")
    if user is None:
        return "SKIPPED — uno module unavailable to set the user's name"
    try:
        h.reset()
        h.call("doc_create", doc_type="writer")
        h.set_config("writer.change_author", "AI agent (Nelson)")
        on = h.call("change_set", enabled=True)
        if on.get("author") != "AI agent (Nelson)":
            raise Fail("change_set does not say who signs: %s" % on)
        h.call("text_insert", paragraph_index=0, text="agent edit")
        after = h.uno_run(profile + "print(json.dumps([d.getPropertyValue("
                          "'givenname'), d.getPropertyValue('sn')]))\n")
        if after != ["Smoke", "User"]:
            raise Fail("user's name not restored after the call: %r" % after)
        h.set_config("writer.change_author", "")
        mine = h.call("change_set", enabled=True)
        if mine.get("author") != "Smoke User":
            raise Fail("without the setting, changes should carry the "
                       "user's name: %s" % mine)
        h.call("text_insert", paragraph_index=0, text="user-named edit")
        authors = h.call("change_list").get("summary", {}).get("by_author", {})
        if set(authors) != {"AI agent (Nelson)", "Smoke User"}:
            raise Fail("authors in the document: %s" % authors)
        h.call("change_set", enabled=False)
        return "agent edit signed 'AI agent (Nelson)', user's name restored " \
               "and used without the setting"
    finally:
        h.set_config("writer.change_author", "")
        h.uno_run(profile + "d.setPropertyValue('givenname','')\n"
                  "d.setPropertyValue('sn',''); d.commitChanges()\n"
                  "print('null')\n")


def check_open_twice(h):
    """doc_open on an open file switches to it (GitHub #40).

    It used to load the file again: a second document over the same file,
    two doc_ids both reported active, and closing either removed the lock
    file while the other stayed open. The first open here comes from
    outside Nelson, as in the report.
    """
    path = h.doc("open_twice.odt")
    h.reset()
    h.call("doc_create", doc_type="writer", path=path)
    h.call("doc_close")
    outside = h.uno_run(
        "p=PropertyValue(); p.Name='Hidden'; p.Value=False\n"
        "d=desktop.loadComponentFromURL(%r,'_blank',0,(p,))\n"
        "print(json.dumps(bool(d)))\n" % ("file://" + path))
    if outside is None:
        return "SKIPPED — uno module unavailable to open the file outside Nelson"
    first = h.call("doc_open", file_path=path)
    again = h.call("doc_open", file_path=path)
    if not first.get("already_open") or not again.get("already_open"):
        raise Fail("doc_open loaded an open file again: %s / %s"
                   % (first, again))
    if first.get("doc_id") != again.get("doc_id"):
        raise Fail("two doc_ids for one open file: %s, %s"
                   % (first.get("doc_id"), again.get("doc_id")))
    docs = h.call("doc_list_open").get("documents", [])
    mine = [d for d in docs if (d.get("url") or "").endswith("open_twice.odt")]
    if len(mine) != 1:
        raise Fail("doc_list_open lists the file %d times" % len(mine))
    if sum(1 for d in docs if d.get("is_active")) != 1:
        raise Fail("not exactly one active document: %s"
                   % [(d.get("title"), d.get("is_active")) for d in docs])
    lock = os.path.join(os.path.dirname(path),
                        ".~lock.open_twice.odt#")
    if not os.path.exists(lock):
        raise Fail("no lock file for the open document")
    h.call("doc_close", _document="id:%s" % first["doc_id"])
    return "second doc_open switched to the open file: one doc_id, one " \
           "active, lock held"


def check_open_answers_questions(h):
    """doc_open answers when LibreOffice would ask a question (#2836).

    With no interaction handler, a question during a load (a lock file, a
    password, a damaged file) opened a dialog nobody could answer: doc_open
    waited 60 s and ended in a 504, and every later call queued behind it.
    Each case must now come back at once with its own code, a CSV must still
    open (its import dialog takes the defaults), and read_only must open a
    locked file without touching the lock.
    """
    h.reset()
    locked, damaged = h.doc("locked.odt"), h.doc("damaged.odt")
    secret, csv = h.doc("secret.odt"), h.doc("data.csv")
    h.call("doc_create", doc_type="writer", path=locked)
    h.call("doc_close")
    lock = os.path.join(os.path.dirname(locked), ".~lock.locked.odt#")
    with open(lock, "w") as f:
        f.write("Ana Lopez,ana,otherhost,22.09.2026 10:00,file:///x;")
    with open(locked, "rb") as f:
        head = f.read(3000)
    with open(damaged, "wb") as f:
        f.write(head)
    with open(csv, "w") as f:
        f.write("name,value\nalpha,1\nbeta,2\n")
    made = h.uno_run(
        "p=PropertyValue(); p.Name='Hidden'; p.Value=True\n"
        "d=desktop.loadComponentFromURL('private:factory/swriter','_blank',"
        "0,(p,))\n"
        "d.getText().setString('secret')\n"
        "f=PropertyValue(); f.Name='FilterName'; f.Value='writer8'\n"
        "w=PropertyValue(); w.Name='Password'; w.Value='x'\n"
        "d.storeToURL(%r,(f,w))\n"
        "print(json.dumps(True))\n" % ("file://" + secret))

    def timed(**args):
        t0 = time.time()
        result = h.call("doc_open", **args)
        return result, time.time() - t0

    for path, code in ((locked, "document_locked"),
                       (damaged, "document_damaged"))\
            + (((secret, "password_required"),) if made else ()):
        got, took = timed(file_path=path)
        if got.get("code") != code or took > 10:
            raise Fail("%s: expected %s at once, got %s after %.1fs"
                       % (os.path.basename(path), code,
                          got.get("code") or got.get("status"), took))
    if "Ana Lopez" not in h.call("doc_open", file_path=locked).get(
            "message", ""):
        raise Fail("document_locked does not name who holds the lock")
    ro = h.call("doc_open", file_path=locked, read_only=True)
    if ro.get("status") != "ok":
        raise Fail("read_only did not open the locked file: %s" % ro)
    with open(lock) as f:
        if "Ana Lopez" not in f.read():
            raise Fail("opening read-only touched the other user's lock")
    h.call("doc_close")
    opened = h.call("doc_open", file_path=csv)
    if opened.get("status") != "ok":
        raise Fail("a CSV no longer opens: %s" % opened)
    h.call("doc_close")
    os.remove(lock)
    return "locked, damaged%s refused at once with their code; read_only " \
           "opens a locked file, lock kept; CSV opens" \
           % (", password" if made else "")


def check_formula_fill(h):
    """A single formula on a range shifts its relative references (#2633).

    E2:E9 with =C2+D2-1 used to put =C2+D2-1 in all eight cells: every row
    computed row 2.
    """
    h.reset()
    h.call("doc_create", doc_type="calc")
    h.call("calc_sheet", action="create", sheet_name="Data Sheet")
    h.call("calc_write_range", start_cell="C2", values=[
        [i * 10, i] for i in range(1, 9)])
    res = h.call("calc_write_formula", range_name="E2:E9",
                 formula_or_values="=C2+D2-1")
    if res.get("status") != "ok":
        raise Fail("fill failed: %s" % res)
    cells = h.call("calc_read_range", range_name="E2:E9")["result"]
    formulas = [row[0].get("formula") for row in cells]
    values = [row[0].get("value") for row in cells]
    if formulas[3] != "=C5+D5-1" or values != [i * 11 - 1.0
                                               for i in range(1, 9)]:
        raise Fail("references not shifted: %s / %s" % (formulas, values))

    h.call("calc_write_range", start_cell="A1", values=[[100]])
    h.call("calc_write_formula", range_name="F2:G3",
           formula_or_values="=$A$1+C2")
    block = h.call("calc_read_range", range_name="F2:G3")["result"]
    if block[1][1].get("formula") != "=$A$1+D3":
        raise Fail("absolute kept, relative shifted in both directions "
                   "expected =$A$1+D3, got %s" % block[1][1].get("formula"))

    h.call("calc_write_formula", range_name="H2:H4", formula_or_values="7")
    sevens = [r[0].get("value") for r in
              h.call("calc_read_range", range_name="H2:H4")["result"]]
    if sevens != [7.0, 7.0, 7.0]:
        raise Fail("a constant was incremented: %s" % sevens)

    h.call("calc_write_range", start_cell="'Data Sheet'.A1",
           values=[[1], [2], [3]])
    h.call("calc_write_formula", range_name="'Data Sheet'.B1:B3",
           formula_or_values="=A1*2")
    other = [r[0].get("value") for r in h.call(
        "calc_read_range", range_name="'Data Sheet'.B1:B3")["result"]]
    if other != [2.0, 4.0, 6.0]:
        raise Fail("fill on a qualified range wrong: %s" % other)
    return "E2:E9 shifted (E5 = =C5+D5-1), $A$1 kept, constants copied, " \
           "qualified range filled"


def _cell_offset_oracle(h, word):
    """Expected offset in the coordinate system a text cursor reports.

    XText.getString() and XTextCursor.getString() disagree on the width of
    a paragraph break in some LibreOffice builds, so s.find(word) alone is
    not a portable oracle. Measure the cursor's break width from the live
    document and correct the string index by the number of breaks before it.
    """
    return h.uno_run(
        FIND_WRITER_DOC +
        "s=d.getText().getString()\n"
        "e=d.getText().createEnumeration()\n"
        "prev=None\n"
        "width=2\n"
        "while e.hasMoreElements():\n"
        " x=e.nextElement()\n"
        " try:\n"
        "  if not x.getPropertySetInfo().hasPropertyByName('ParaStyleName'):"
        " raise ValueError()\n"
        "  c=d.getText().createTextCursor(); c.gotoStart(False)"
        "; c.gotoRange(x.getStart(), True)\n"
        "  start=len(c.getString())\n"
        "  if prev is not None:\n"
        "   width=max(0,start-prev); break\n"
        "  prev=start+len(x.getString())\n"
        " except Exception:\n"
        "  prev=None\n"
        "b=2 if '\\r\\n' in s else 1\n"
        "i=s.find(%r)\n"
        "print(json.dumps(i+s[:i].count('\\n')*(width-b)))\n" % word)


def _cell_offsets_oracle(h, word):
    """Expected offsets for every occurrence, measured outside Nelson."""
    return h.uno_run(
        FIND_WRITER_DOC +
        "s=d.getText().getString()\n"
        "e=d.getText().createEnumeration()\n"
        "prev=None\n"
        "width=2\n"
        "while e.hasMoreElements():\n"
        " x=e.nextElement()\n"
        " try:\n"
        "  if not x.getPropertySetInfo().hasPropertyByName('ParaStyleName'):"
        " raise ValueError()\n"
        "  c=d.getText().createTextCursor(); c.gotoStart(False)"
        "; c.gotoRange(x.getStart(), True)\n"
        "  start=len(c.getString())\n"
        "  if prev is not None:\n"
        "   width=max(0,start-prev); break\n"
        "  prev=start+len(x.getString())\n"
        " except Exception:\n"
        "  prev=None\n"
        "b=2 if '\\r\\n' in s else 1\n"
        "positions=[]\n"
        "i=0\n"
        "while True:\n"
        " i=s.find(%r,i)\n"
        " if i<0: break\n"
        " positions.append(i+s[:i].count('\\n')*(width-b))\n"
        " i+=1\n"
        "print(json.dumps(positions))\n" % word)


def _cell_mapping_report(h):
    """Inspect live UNO objects with the workspace offset mapper."""
    return h.uno_run(
        "import sys\n"
        "sys.path.insert(0, %r)\n" % ROOT +
        "from plugin.modules.writer import ops\n" +
        FIND_WRITER_DOC +
        "layout=ops.body_offsets(d.getText())\n"
        "result=[]\n"
        "tables=[]\n"
        "def visit(spans,depth=0):\n"
        " for span in spans or []:\n"
        "  result.append({'table':span['table'].getName(),"
        "'cell':span['name'],'mapped':span.get('mapped'),"
        "'start':span['start'],'end':span['end'],'depth':depth})\n"
        "  for nested in span.get('nested') or []: visit(nested,depth+1)\n"
        "for element,is_table,start,end,spans in layout:\n"
        " if is_table:\n"
        "  cells=[]\n"
        "  for cell_name in element.getCellNames():\n"
        "   cell=element.getCellByName(cell_name).getText()"
        "; c=cell.createTextCursor(); c.gotoStart(False); c.gotoEnd(True)\n"
        "   cells.append({'name':cell_name,'text':c.getString()})\n"
        "  anchor_error=None\n"
        "  try: anchor=ops._measure(d.getText(),"
        "element.getAnchor().getStart())\n"
        "  except Exception as exc: anchor=None; anchor_error=str(exc)\n"
        "  tables.append({'name':element.getName(),'start':start,"
        "'end':end,'anchor':anchor,'anchor_error':anchor_error,"
        "'span_count':len(spans or []),'cells':cells})\n"
        "  visit(spans)\n"
        "print(json.dumps({'spans':result,'tables':tables,"
        "'body':d.getText().getString()}))\n")


def check_unmapped_cell_offset_candidates(h):
    """Probe table layouts against an external UNO oracle and live mapper."""
    fixtures = [
        ("repeated cells and paragraphs",
         "<p>Intro</p><table><tr>"
         "<td><p>repeat</p><p>secondmark</p></td>"
         "<td><p>repeat</p><p>lastmark</p></td>"
         "</tr></table><p>Outro</p>",
         ("repeat", "secondmark", "lastmark")),
        ("nested table",
         "<p>Intro</p><table><tr><td>outermark"
         "<table><tr><td>nestedmark</td></tr></table>"
         "tailmark</td><td>rightmark</td></tr></table><p>Outro</p>",
         ("outermark", "nestedmark", "tailmark", "rightmark")),
        ("tables at document boundaries",
         "<table><tr><td>firstmark</td></tr></table>"
         "<table><tr><td>secondmark</td></tr></table>",
         ("firstmark", "secondmark")),
        ("single table only",
         "<table><tr><td>lonecell</td></tr></table>",
         ("lonecell",)),
        ("merged empty cell",
         "<p>Intro</p><table><tr><td>alpha</td><td></td></tr>"
         "<tr><td>charlie</td><td>delta</td></tr></table><p>Outro</p>",
         ("alpha", "charlie", "delta"), "A1:B1"),
    ]
    problems = []
    rejected = []
    for fixture in fixtures:
        name, markup, searches = fixture[:3]
        merge_range = fixture[3] if len(fixture) > 3 else None
        h.reset()
        h.call("doc_create", doc_type="writer")
        h.call("text_apply_range", target="full", format="html",
               content=markup)
        if merge_range:
            h.call("table_cells", table_name="Table1", action="merge",
                   range=merge_range)

        mapping = _cell_mapping_report(h)
        if mapping is None:
            return "SKIPPED — out-of-band UNO failed: %s" % h.uno_last_error
        spans = mapping["spans"]
        unmapped = [span for span in spans
                    if span["depth"] == 0 and span.get("mapped") is not True]
        nested_unmapped = [span for span in spans
                           if span["depth"] > 0
                           and span.get("mapped") is not True]
        missing = [table for table in mapping["tables"]
                   if table["cells"] and table["span_count"] == 0]
        unsafe = bool(unmapped or missing)
        first_hit = None

        for needle in searches:
            expected = _cell_offsets_oracle(h, needle)
            if expected is None:
                return "SKIPPED — out-of-band UNO failed: %s" % h.uno_last_error
            nested_hit = any(
                span["start"] <= offset <= span["end"]
                for span in nested_unmapped for offset in expected)
            result = h.call("text_find", search=needle)
            if unsafe:
                rejected.append("%s:%s" % (name, needle))
                if (result.get("status") != "error"
                        or result.get("code") != "offset_mapping_failed"
                        or result.get("ranges")):
                    problems.append(
                        "%s %r did not fail closed: %s (layout %s)"
                        % (name, needle, result, mapping))
                    continue
            elif nested_hit:
                rejected.append("%s:%s" % (name, needle))
                if not (
                        result.get("status") == "error"
                        and result.get("code") == "offset_mapping_failed"
                        and not result.get("ranges")
                        or result.get("status") == "ok"
                        and not result.get("ranges")):
                    problems.append(
                        "%s %r exposed an unmapped nested offset: %s"
                        % (name, needle, result))
                    continue
            elif nested_unmapped:
                rejected.append("%s:%s" % (name, needle))
                if not (
                        result.get("status") == "error"
                        and result.get("code") == "offset_mapping_failed"
                        and not result.get("ranges")
                        or result.get("status") == "ok"
                        and not result.get("ranges")):
                    problems.append(
                        "%s %r exposed offsets in a table with an "
                        "unmapped nested table: %s"
                        % (name, needle, result))
                    continue
            else:
                actual = [match["start"] for match in result.get("ranges", [])]
                if result.get("status") != "ok" or actual != expected:
                    problems.append(
                        "%s %r offsets %s, oracle %s"
                        % (name, needle, actual, expected))
                    continue
                for match in result.get("ranges", []):
                    if first_hit is None and match.get("in_table"):
                        first_hit = match
                    part = h.call("text_get_range", scope="range",
                                  format="html", start=match["start"],
                                  end=match["end"])
                    if (part.get("status") != "ok"
                            or needle not in part.get("content", "")):
                        problems.append(
                            "%s %r range read landed wrong: %s (spans %s)"
                            % (name, needle, part, mapping["spans"]))

            if unsafe or nested_hit or nested_unmapped:
                for start in expected:
                    end = start + len(needle)
                    for tool, args in (
                            ("text_get_range", {
                                "scope": "range", "start": start, "end": end}),
                            ("text_apply_range", {
                                "target": "range", "start": start, "end": end,
                                "content": "MUTATED"})):
                        response = h.call(tool, **args)
                        if (response.get("status") != "error"
                                or response.get("code") not in (
                                    ("offset_mapping_failed",
                                     "range_out_of_bounds")
                                    if unsafe else
                                    ("offset_mapping_failed",))):
                            problems.append(
                                "%s %r %s did not fail closed: %s"
                                % (name, needle, tool, response))
                after = _cell_mapping_report(h)
                if after is None:
                    return ("SKIPPED — out-of-band UNO failed: %s"
                            % h.uno_last_error)
                if after["tables"] != mapping["tables"]:
                    problems.append(
                        "%s changed table contents after rejected ranges"
                        % name)
                continue
        if unsafe or nested_unmapped or first_hit is None:
            continue

        before = {
            (table["name"], cell["name"]): cell["text"]
            for table in mapping["tables"] for cell in table["cells"]
        }
        replaced = h.call(
            "text_apply_range", target="range", start=first_hit["start"],
            end=first_hit["end"], content="rangeprobe")
        if replaced.get("status") != "ok":
            problems.append("%s valid range write failed: %s"
                            % (name, replaced))
            continue
        after = _cell_mapping_report(h)
        if after is None:
            return "SKIPPED — out-of-band UNO failed: %s" % h.uno_last_error
        after_cells = {
            (table["name"], cell["name"]): cell["text"]
            for table in after["tables"] for cell in table["cells"]
        }
        target_key = (first_hit.get("table"), first_hit.get("cell"))
        if "rangeprobe" not in after_cells.get(target_key, ""):
            problems.append("%s write missed target cell %s: %s"
                            % (name, target_key, after_cells))
        if any(before.get(key) != value
               for key, value in after_cells.items() if key != target_key):
            problems.append("%s write changed another cell" % name)

    if problems:
        raise Fail("; ".join(problems))
    detail = ("repeated, multi-paragraph and merged-empty offsets matched "
              "the UNO oracle")
    if rejected:
        detail += "; failed closed for unmapped cases " + ", ".join(rejected)
    else:
        detail += "; all fixtures mapped"
    return detail


def check_cell_range_offsets(h):
    """A text_find match in a table cell is a document-wide range offset.

    find_text_ranges used to measure from the cell's own XText, while the
    range tools measure from the body: a match in a cell could not be read,
    written or formatted. The body text is the oracle here, read over UNO
    from outside Nelson rather than from a tool's own answer.
    """
    h.reset()
    h.call("doc_create", doc_type="writer")
    h.call("text_apply_range", target="full", format="html", content=(
        "<p>Intro</p>"
        "<table><tr><td>alpha</td><td>bravo</td></tr>"
        "<tr><td>charlie</td><td>delta</td></tr></table>"
        "<p>Outro</p>"))
    problems = []

    expected = _cell_offset_oracle(h, "charlie")
    if expected is None:
        return "SKIPPED — out-of-band UNO failed: %s" % h.uno_last_error

    found_list = h.call("text_find", search="charlie")["ranges"]
    if not found_list:
        raise Fail("text_find found no match in a table cell")
    hit = found_list[0]
    if hit["start"] != expected or hit["end"] != expected + 7:
        problems.append("cell offset %s-%s, cursor says %s"
                        % (hit["start"], hit["end"], expected))
    if not hit.get("in_table") or not hit.get("table") or not hit.get("cell"):
        problems.append("cell match not annotated: %s" % hit)
    if hit.get("cell_start") is None or hit.get("cell_end") is None:
        problems.append("cell-relative offsets missing: %s" % hit)

    part = h.call("text_get_range", scope="range", format="html",
                  start=hit["start"], end=hit["end"])["content"]
    if "charlie" not in part or any(
            word in part for word in ("alpha", "bravo", "delta", "Outro")):
        problems.append("range read landed wrong: %r" % part[:300])

    again = h.call("text_find", search="charlie",
                   start=hit["start"])["ranges"]
    if not again or again[0]["start"] != hit["start"]:
        problems.append("text_find(start=%s) missed the cell match: %s"
                        % (hit["start"], again))

    h.call("text_apply_range", target="range",
           start=hit["start"], end=hit["end"], content="omega")
    cells = h.uno_run(
        FIND_WRITER_DOC +
        "t=d.getTextTables().getByName(%r)\n"
        "print(json.dumps({n:t.getCellByName(n).getString()"
        " for n in t.getCellNames()}))\n" % hit["table"])
    if cells is None:
        return "SKIPPED — out-of-band UNO failed: %s" % h.uno_last_error
    if cells.get(hit["cell"]) != "omega":
        problems.append("range write missed the cell: %s" % cells)
    if any(w not in " ".join(cells.values())
           for w in ("alpha", "bravo", "delta")):
        problems.append("range write touched another cell: %s" % cells)

    h.call("text_char_format", start=hit["start"],
           end=hit["start"] + 5, action="apply",
           properties={"highlight": "#FFFF00"})
    highlight = h.uno_run(
        FIND_WRITER_DOC +
        "t=d.getTextTables().getByName(%r)\n"
        "c=t.getCellByName(%r)\n"
        "got=[]\n"
        "e=c.getText().createEnumeration()\n"
        "while e.hasMoreElements():\n"
        " p=e.nextElement()\n"
        " pe=p.createEnumeration()\n"
        " while pe.hasMoreElements():\n"
        "  q=pe.nextElement()\n"
        "  if q.getString(): got.append([q.getString(),"
        "int(q.getPropertyValue('CharHighlight'))])\n"
        "print(json.dumps(got))\n" % (hit["table"], hit["cell"]))
    if highlight is None:
        return "SKIPPED — out-of-band UNO failed: %s" % h.uno_last_error
    if not any(text == "omega" and color == 0xFFFF00
               for text, color in highlight):
        problems.append("char format did not hit the cell text: %s"
                        % highlight)
    if problems:
        raise Fail("; ".join(problems))
    return "cell match offsets agree with the body; read, write and format land on it"


def check_cell_range_offsets_edge_cases(h):
    """Merged cells and tracked deletions in a cell keep body-wide offsets."""
    h.reset()
    h.call("doc_create", doc_type="writer")
    h.call("text_apply_range", target="full", format="html", content=(
        "<p>Intro</p>"
        "<table><tr><td>alpha</td><td>before</td></tr>"
        "<tr><td>charlie</td><td>delta</td></tr></table>"
        "<p>Outro</p>"))
    problems = []

    # After a merge, Writer may name cells differently. The mapping must
    # still find the cell that owns the match rather than the table edge.
    h.call("table_cells", table_name="Table1", action="merge",
           range="A1:B1")
    for word in ("alpha", "before", "charlie", "delta"):
        hit = h.call("text_find", search=word)["ranges"][0]
        expected = _cell_offset_oracle(h, word)
        if expected is None:
            return "SKIPPED — out-of-band UNO failed: %s" % h.uno_last_error
        if hit["start"] != expected:
            problems.append("merged cell %s offset %s, cursor says %s"
                            % (word, hit["start"], expected))
        if not hit.get("cell"):
            problems.append("merged cell %s has no cell name: %s"
                            % (word, hit))
        part = h.call("text_get_range", scope="range", format="html",
                      start=hit["start"], end=hit["end"])["content"]
        if word not in part:
            problems.append("merged cell %s range read %r" % (word, part))

    h.call("change_set", enabled=True)
    h.call("text_replace", search="delta", replace="omega",
           case_sensitive=True, replace_all=False)
    h.call("change_set", enabled=False)
    found = h.call("text_find", search="delta")["ranges"]
    if not found or not any(r.get("in_deletion") for r in found):
        problems.append("deleted cell text not reported: %s" % found)
    else:
        expected = _cell_offset_oracle(h, "delta")
        if expected is None:
            return "SKIPPED — out-of-band UNO failed: %s" % h.uno_last_error
        hit = next(r for r in found if r.get("in_deletion"))
        if hit["start"] != expected:
            problems.append("deleted cell offset %s, cursor says %s"
                            % (hit["start"], expected))
    # A merged cell covering an empty cell: the body cursor reads an empty
    # paragraph for that position, which a plain count of getCellNames()
    # misses. Offsets must still agree with the UNO cursor.
    h.call("doc_create", doc_type="writer")
    h.call("text_apply_range", target="full", format="html", content=(
        "<p>Intro</p>"
        "<table><tr><td>alpha</td><td></td></tr>"
        "<tr><td>charlie</td><td>delta</td></tr></table>"
        "<p>Outro</p>"))
    h.call("table_cells", table_name="Table1", action="merge",
           range="A1:B1")
    for word in ("alpha", "charlie", "delta"):
        found = h.call("text_find", search=word)["ranges"]
        if not found:
            problems.append("merged empty cell lost %s" % word)
            continue
        expected = _cell_offset_oracle(h, word)
        if expected is None:
            return "SKIPPED — out-of-band UNO failed: %s" % h.uno_last_error
        if found[0]["start"] != expected:
            problems.append("merged empty cell %s offset %s, cursor says %s"
                            % (word, found[0]["start"], expected))

    if problems:
        raise Fail("; ".join(problems))
    return "merged cells and tracked deletions keep document-wide offsets"


def check_log_clean(h):
    errors = h.log_errors()
    if errors:
        raise Fail("%d error(s) in the log:\n    %s"
                   % (len(errors), "\n    ".join(errors[:5])))
    return "no errors logged"


CHECKS = [
    ("handshake", check_handshake),
    ("tools listed", check_tools_listed),
    ("no document is no document (#43)", check_no_document_is_no_document),
    ("doc-type filtering", check_doc_type_filtering),
    ("open documents endpoint", check_open_documents_endpoint),
    ("unknown tool error", check_unknown_tool_error),
    ("deprecated aliases", check_alias_still_resolves),
    ("mutation classification", check_mutation_classification),
    ("document round-trip", check_round_trip),
    ("insert makes paragraphs (#46)", check_insert_makes_paragraphs),
    ("undo after edits (#47)", check_undo_after_edits),
    ("read with tracked changes (#48)", check_read_with_tracked_changes),
    ("irregular table (#45)", check_irregular_table),
    ("equations are read (#49)", check_formulas_are_read),
    ("equation tools (#49)", check_equation_tools),
    ("reads agree (#48, #49)", check_reads_agree),
    ("ranges follow text_find", check_ranges_follow_text_find),
    ("range offsets plain", check_range_offsets_plain),
    ("full replace over table", check_full_replace_preserving_over_table),
    ("batch cache between steps", check_batch_cache_between_steps),
    ("replace-all snapshot", check_replace_all_snapshot),
    ("stale range expect", check_stale_range_expect),
    ("table-only range offsets", check_table_only_range_offsets),
    ("tracked replace-all redlines", check_tracked_replace_all_redlines),
    ("replace-all skips deletions", check_replace_all_skips_tracked_deletions),
    ("negative paragraph index", check_negative_paragraph_index),
    ("table slot is not a paragraph", check_table_slot_is_not_a_paragraph),
    ("cell range offsets", check_cell_range_offsets),
    ("unmapped cell span candidates", check_unmapped_cell_offset_candidates),
    ("cell range offsets edge cases", check_cell_range_offsets_edge_cases),
    ("open is active (#34)", check_open_is_active),
    ("open twice (#40)", check_open_twice),
    ("open answers questions", check_open_answers_questions),
    ("save-as keeps original", check_save_as_keeps_original),
    ("doc_id uniqueness", check_doc_ids_distinct),
    ("listing leaves documents alone", check_listing_leaves_documents_alone),
    ("recording not forced", check_recording_not_forced),
    ("search backends agree", check_search_backends_agree),
    ("sheet-qualified refs", check_sheet_qualified_refs),
    ("calc sheet targets (#31-33)", check_calc_sheet_targets),
    ("array formulas (#2631)", check_array_formulas),
    ("sheet analysis (#2630)", check_sheet_analysis),
    ("planning sheet (#2632)", check_planning_sheet),
    ("chart legend and params (#2641)", check_chart_legend_and_params),
    ("text in tables (#2637)", check_table_text),
    ("paragraph in table cell", check_paragraph_cell),
    ("table get/vertical", check_table_get_vertical),
    ("table get/content", check_table_get_content),
    ("table structure position", check_table_structure_position),
    ("table cells merge/split (#2.9)", check_table_cells_merge_split),
    ("table size optimize (#2.7)", check_table_size),
    ("direct character formatting (#2.11)", check_char_format),
    ("clone atomicity and heading table", check_clone_atomicity_and_heading_table),
    ("selection in table cell", check_selection_in_table_cell),
    ("review changes (#2636)", check_review_changes),
    ("change author (#2636)", check_change_author),
    ("formula fill (#2633)", check_formula_fill),
    ("doc_close truthful (#36)", check_close_reports_truth),
    ("browser origin refused", check_origin_rejected),
    ("session semantics (#38)", check_session_semantics),
    ("heading bookmarks (#2644)", check_heading_bookmarks),
    ("heading content by path", check_heading_content_duplicates),
    ("caches follow the document", check_caches_follow_the_document),
    ("search reports styles", check_search_reports_styles),
    ("style_set (#2647)", check_style_set),
    ("style_set extras", check_style_set_extras),
    ("tab stops", check_tab_stops),
    ("numbering position", check_numbering_position),
    ("numbering convert", check_numbering_convert),
    ("reads are capped (#39)", check_reads_are_capped),
    ("markdown exchange (#2635)", check_markdown_exchange),
    ("close after rewrite (#2651)", check_close_after_rewrite),
    ("report building blocks (#2634)", check_report_building_blocks),
    # Restarts LibreOffice with a token and leaves it set: keep it last.
    ("access token", check_auth_token),
    ("log clean", check_log_clean),          # last: sees everything above
]


# ── helpers ──────────────────────────────────────────────────────────────

def _declared_version():
    ns = {}
    with open(os.path.join(ROOT, "plugin", "version.py"), encoding="utf-8") as f:
        exec(f.read(), ns)                               # noqa: S102
    return ns["EXTENSION_VERSION"]


def _digest(path):
    import hashlib
    with open(path, "rb") as f:
        return hashlib.md5(f.read()).hexdigest()


# ── main ─────────────────────────────────────────────────────────────────

def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--port", type=int, default=DEFAULT_PORT)
    ap.add_argument("--uno-port", type=int, default=UNO_PORT)
    ap.add_argument("--keep", action="store_true",
                    help="keep the profile and documents for inspection")
    ap.add_argument("--verbose", action="store_true")
    ap.add_argument("--only", action="append", default=[], metavar="NAME",
                    help="run only the checks whose name contains NAME "
                         "(repeatable); the log check always runs last")
    ap.add_argument("--wbox", action="store_true",
                    help="run LibreOffice's GUI in a wbox compositor "
                         "(offscreen unless WBOX_VISIBLE=1)")
    args = ap.parse_args()

    h = Harness(args.port, args.uno_port, args.verbose, args.keep, args.wbox)
    print("Nelson smoke test — profile %s" % h.profile)

    failures = []
    try:
        print("  installing extension ...", flush=True)
        h.install()
        if h.wbox:
            visible = os.environ.get("WBOX_VISIBLE", "").lower() in (
                "1", "true", "yes", "on")
            print("  starting LibreOffice in wbox (%s) ..."
                  % ("visible" if visible else "offscreen"), flush=True)
        else:
            print("  starting LibreOffice headless ...", flush=True)
        h.launch()
        print("  server up on port %d\n" % h.port, flush=True)

        checks = [(n, f) for n, f in CHECKS
                  if not args.only or n == "log clean"
                  or any(o.lower() in n.lower() for o in args.only)]
        for name, fn in checks:
            try:
                detail = fn(h)
                print("  PASS  %-26s %s" % (name, detail or ""), flush=True)
            except Fail as e:
                failures.append((name, str(e)))
                print("  FAIL  %-26s %s" % (name, e), flush=True)
            except Exception as e:                       # unexpected
                failures.append((name, "%s: %s" % (type(e).__name__, e)))
                print("  ERROR %-26s %s: %s" % (name, type(e).__name__, e),
                      flush=True)
    except Fail as e:
        print("\nsetup failed: %s" % e)
        h.stop()
        return 2
    finally:
        if not failures:
            h.stop()

    if failures:
        print("\n%d of %d checks failed:" % (len(failures), len(checks)))
        for name, why in failures:
            print("  - %s: %s" % (name, why))
        h.stop()
        return 1

    print("\nall %d checks passed" % len(checks))
    return 0


if __name__ == "__main__":
    sys.exit(main())
