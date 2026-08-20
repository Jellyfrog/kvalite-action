#!/usr/bin/env python3
"""The program of the KVALITE action for GitHub Actions.

The action tests with the two frontends of KVALITE:

  the YAML suites   The engine runs the suite. The action sends the file and
                    it polls. Thus the runner needs no Go toolchain, no
                    Python package and no container.
  the pytest tests  The action makes a Python environment with the kvalite
                    client, and it runs pytest against the same engine. The
                    plugin writes the verdicts as JSON, and thus the two
                    frontends give one report.

This program itself uses the standard library only, because a pip install of
the program is a second thing that can fail. A pytest job installs the client
in its own environment.

It has two phases, and the action calls them in this sequence:

  run      It sends each suite file of the repository to the engine, it
           follows the tests, and it writes results.json. It also copies the
           trace of a run into the artifact directory.
  report   It writes the job summary, the comment of the pull request and
           the check run, and it gives the exit code of the step.

The two phases are separate, because the upload of the artifact is between
them: the comment gives the address of that artifact, and thus the report
comes after the upload.
"""

import glob
import hashlib
import json
import os
import re
import shlex
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request

# The verdict labels, as internal/suite/report.go has them. The ikea
# language and the sv language keep the Swedish names. These labels are
# intentional; do not remove them from those two languages.
SWEDISH = {
    "passed": "GODKÄND",
    "failed": "UNDERKÄND",
    "error": "FEL",
    "canceled": "AVBRUTEN",
    "skipped": "ÖVERHOPPAD",
}
LABELS = {
    "ikea": SWEDISH,
    "sv": SWEDISH,
    "en": {
        "passed": "PASSED",
        "failed": "FAILED",
        "error": "ERROR",
        "canceled": "CANCELED",
        "skipped": "SKIPPED",
    },
}
ICONS = {
    "passed": "✅",
    "failed": "❌",
    "error": "⚠️",
    "canceled": "⏹️",
    "skipped": "⏭️",
}
GOOD = ("passed", "skipped")

MARKER = "<!-- kvalite-action:%s -->"


# ------------------------------------------------------------------ the inputs

def inp(name, default=""):
    """Gives the value of one action input."""
    key = "INPUT_" + name.upper().replace("-", "_")
    value = os.environ.get(key, "")
    return value.strip() if value.strip() else default


def flag(name, default=False):
    """Gives a true or false input."""
    value = inp(name).lower()
    if value in ("true", "yes", "1"):
        return True
    if value in ("false", "no", "0"):
        return False
    return default


def log(message):
    print(message, flush=True)


def notice(message):
    print("::notice::" + message, flush=True)


def warn(message):
    print("::warning::" + message, flush=True)


def fail(message):
    print("::error::" + message, flush=True)
    sys.exit(1)


def output(name, value):
    """Writes one step output."""
    path = os.environ.get("GITHUB_OUTPUT")
    if not path:
        return
    with open(path, "a", encoding="utf-8") as f:
        if "\n" in value:
            f.write("%s<<KVALITE_EOF\n%s\nKVALITE_EOF\n" % (name, value))
        else:
            f.write("%s=%s\n" % (name, value))


# -------------------------------------------------------------- the HTTP layer

class Engine:
    """The HTTP client of one KVALITE engine."""

    def __init__(self, base, token):
        self.base = base.rstrip("/")
        self.token = token

    def request(self, method, path, body=None, ctype="application/json", raw=False, timeout=120):
        url = self.base + "/api/v1" + path
        data = None
        headers = {"Accept": "application/json"}
        if body is not None:
            data = body if isinstance(body, bytes) else json.dumps(body).encode("utf-8")
            headers["Content-Type"] = ctype
        if self.token:
            headers["Authorization"] = "Bearer " + self.token
        req = urllib.request.Request(url, data=data, headers=headers, method=method)
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                payload = resp.read()
        except urllib.error.HTTPError as err:
            payload = err.read()
            message = payload.decode("utf-8", "replace")
            try:
                message = json.loads(payload)["error"]
            except Exception:
                pass
            raise EngineError("%s %s: HTTP %d: %s" % (method, path, err.code, message), err.code)
        except urllib.error.URLError as err:
            raise EngineError("%s %s: %s" % (method, path, err.reason), 0)
        if raw:
            return payload
        if not payload:
            return {}
        return json.loads(payload)

    def healthy(self):
        try:
            self.request("GET", "/health", timeout=15)
            return True
        except EngineError:
            return False


class EngineError(Exception):
    def __init__(self, message, status):
        super().__init__(message)
        self.status = status


# ------------------------------------------------------------------- the phase

def suite_files(patterns, required=True):
    """Gives the suite files of the repository, in the sequence of the input.

    A pattern is a path or a glob, and the input separates the patterns with
    a new line or with a comma.
    """
    out = []
    if not patterns.strip():
        return []
    for line in re.split(r"[\n,]", patterns):
        pattern = line.strip()
        if not pattern:
            continue
        found = sorted(glob.glob(pattern, recursive=True))
        if not found:
            fail("the suites input has %r, and no file has that name" % pattern)
        for path in found:
            if os.path.isfile(path) and path not in out:
                out.append(path)
    if not out and required:
        fail("the action needs the suites input or the tests input")
    return out


def suite_name(path, prefix):
    """Makes the name of the file in the storage of the engine.

    A name of the engine has no directory part and a maximum of 100
    characters, and thus a path becomes one short name. The prefix keeps the
    suites of this pull request separate from the suites of the engine and
    from the suites of a second pull request, and the hash of the path keeps
    two files of the same base name separate.
    """
    base = re.sub(r"\.ya?ml$", "", os.path.basename(path))
    base = re.sub(r"[^A-Za-z0-9._-]+", "-", base).strip("-.")
    short = hashlib.sha256(path.encode("utf-8")).hexdigest()[:6]
    name = re.sub(r"-+", "-", (prefix + base).lower())[:88]
    return name.strip("-.") + "-" + short + ".yaml"


def upload(engine, path, name):
    """Puts one suite file in the storage of the engine.

    The body of the request is the file itself. The engine parses it, and
    thus a spelling error stops the action before the first boot.
    """
    with open(path, "rb") as f:
        data = f.read()
    return engine.request("POST", "/suites?name=" + urllib.parse.quote(name), body=data,
                          ctype="application/x-yaml")


def import_iso(engine, url):
    """Puts an ISO in the storage of the engine, and it waits for the file.

    The engine does the download, and it answers before that download. A
    file that the engine already has gives the key with no second transfer.
    """
    iso = engine.request("POST", "/isos", body={"url": url})
    key = iso.get("key", "")
    said = ""
    while iso.get("status") == "downloading":
        time.sleep(5)
        iso = engine.request("GET", "/isos/" + urllib.parse.quote(key))
        total = iso.get("total_bytes") or 0
        if total:
            percent = "%.0f%%" % (100.0 * iso.get("bytes", 0) / total)
            if percent != said:
                log("  the engine downloads the ISO: " + percent)
                said = percent
    if iso.get("status") != "ready":
        fail("the engine could not get the ISO %s: %s" % (url, iso.get("error", "")))
    return key


def run_suite(engine, name, options, poll):
    """Starts one suite in the engine, and it follows that execution.

    The engine answers the start immediately, because a suite takes minutes
    or hours. Thus this function polls the record of the execution, and it
    writes each new line of the commentary to the log of the job.
    """
    exec_record = engine.request("POST", "/suites/%s/run" % urllib.parse.quote(name), body=options)
    exec_id = exec_record["id"]
    log("  the engine runs %s as the execution %s (%d tests)"
        % (name, exec_id, len(exec_record.get("planned", []))))
    seen = 0
    while True:
        time.sleep(poll)
        try:
            exec_record = engine.request("GET", "/suite-runs/" + exec_id)
        except EngineError as err:
            warn("the engine did not answer: %s" % err)
            continue
        lines = exec_record.get("log", [])
        for line in lines[seen:]:
            log("    " + line)
        seen = len(lines)
        if exec_record.get("finished_at"):
            return exec_record


def trace_folder(test_name):
    """Gives the directory of one trace in the artifact.

    The name of a test is "<file>::<test>", and a directory name has no
    slash. The test alone is sufficient here, because one artifact holds one
    workflow job.
    """
    return re.sub(r"[^A-Za-z0-9._-]+", "-", test_name.split("::")[-1]).strip("-") or "run"


def save_trace(engine, run_id, folder):
    """Copies the trace of one run into the artifact directory.

    The engine keeps the full trace, and a person of the pull request has no
    access to that machine. Thus the artifact gives the video, the serial
    log, the timeline and the screen of each assert.
    """
    os.makedirs(folder, exist_ok=True)
    saved = []

    def write(name, data, mode="wb"):
        with open(os.path.join(folder, name), mode) as f:
            f.write(data)
        saved.append(name)

    try:
        write("video.mp4", engine.request("GET", "/runs/%s/video" % run_id, raw=True, timeout=600))
    except EngineError as err:
        warn("the run %s has no video: %s" % (run_id, err))
    events = []
    try:
        payload = engine.request("GET", "/runs/%s/events" % run_id)
        events = payload.get("events", []) if isinstance(payload, dict) else payload
        write("events.json", json.dumps(events, indent=2, ensure_ascii=False).encode("utf-8"))
    except EngineError as err:
        warn("the run %s has no timeline: %s" % (run_id, err))
    try:
        serial = engine.request("GET", "/runs/%s/serial" % run_id).get("text", "")
        if serial:
            write("serial.log", serial.encode("utf-8", "replace"))
    except EngineError:
        pass
    try:
        meta = engine.request("GET", "/runs/" + run_id)
        write("run.json", json.dumps(meta, indent=2, ensure_ascii=False).encode("utf-8"))
    except EngineError:
        pass
    # Each assert keeps its screen, and the name of that image is in the
    # timeline. Thus a person sees the screen of the step that failed.
    shots = 0
    for event in events if isinstance(events, list) else []:
        shot = event.get("shot") if isinstance(event, dict) else None
        if not shot or shots >= 40:
            continue
        try:
            write(shot, engine.request("GET", "/runs/%s/shots/%s" % (run_id, urllib.parse.quote(shot)), raw=True))
            shots += 1
        except EngineError:
            pass
    return saved


# ------------------------------------------------------------------- pytest

def python_environment(work, client_spec):
    """Makes the Python environment of a pytest job, and it gives the
    command of that environment.

    The kvalite client is a package, and thus a pytest job needs an
    installation. The environment is a venv of the runner, because a pip
    install in the system Python of a runner is not always permitted. A
    runner with no venv module gets a user installation.
    """
    venv = os.path.join(work, "venv")
    python = os.path.join(venv, "bin", "python")
    if not os.path.isfile(python):
        made = subprocess.run([sys.executable, "-m", "venv", venv],
                              capture_output=True, text=True)
        if made.returncode != 0:
            warn("this runner makes no venv (%s). The action installs the client "
                 "for the user." % made.stderr.strip().splitlines()[-1:])
            python = sys.executable
            install = [python, "-m", "pip", "install", "--user", "--quiet"]
            run_or_fail(install + shlex.split(client_spec) + ["pytest"])
            return [python, "-m", "pytest"]
    run_or_fail([python, "-m", "pip", "install", "--quiet", "--upgrade", "pip"])
    run_or_fail([python, "-m", "pip", "install", "--quiet"]
                + shlex.split(client_spec) + ["pytest"])
    return [python, "-m", "pytest"]


def run_or_fail(command):
    """Does one command of the environment, and it stops the action on an
    error. The output goes to the log of the job."""
    log("  $ " + " ".join(command))
    done = subprocess.run(command, capture_output=True, text=True)
    if done.stdout.strip():
        log(done.stdout.strip())
    if done.returncode != 0:
        log(done.stderr.strip())
        fail("the command did not complete: " + " ".join(command))


def pytest_verdicts(engine, work, traces, want):
    """Runs the pytest tests of the repository, and it gives their verdicts.

    The plugin of the client writes the verdict of each test to the report
    file, with the trace URL and the usage. Thus this function reads the
    same shape as a YAML suite gives, and the report shows the two together.
    """
    tests = [t for t in re.split(r"[\n,]", inp("tests")) if t.strip()]
    if not tests:
        return []
    report = os.path.join(work, "pytest-report.json")
    if os.path.isfile(report):
        os.remove(report)

    command = inp("pytest-command")
    if command:
        # The repository gives its own command, for example "uv run pytest".
        # Then the environment of that repository applies, with its lock
        # file.
        base = shlex.split(command)
    else:
        base = python_environment(work, inp("client-spec", "kvalite"))
    args = base + [t.strip() for t in tests] + shlex.split(inp("pytest-args"))

    env = dict(os.environ)
    env["KVALITE_URL"] = engine.base
    env["KVALITE_REPORT"] = report
    if engine.token:
        env["KVALITE_TOKEN"] = engine.token
    if inp("lang"):
        env["KVALITE_LANG"] = inp("lang")

    log("::group::pytest")
    log("  $ " + " ".join(args))
    done = subprocess.run(args, env=env, text=True)
    log("::endgroup::")

    if not os.path.isfile(report):
        # An old client writes no report. The exit code is then the one
        # answer, and the report shows one line for the full session.
        status = "passed" if done.returncode == 0 else "failed"
        detail = "" if done.returncode == 0 else (
            "pytest gave the exit code %d, and the client wrote no report file. "
            "A client of version 0.2 or later writes it." % done.returncode)
        return [{"name": " ".join(tests), "status": status, "detail": detail,
                 "suite_file": tests[0]}]

    with open(report, encoding="utf-8") as f:
        verdicts = json.load(f).get("verdicts", [])
    for verdict in verdicts:
        verdict["suite_file"] = verdict.get("name", "").split("::")[0]
        run_id = verdict.get("run_id", "")
        keep = want == "always" or (want == "failed" and verdict.get("status") not in GOOD)
        if run_id and keep:
            folder = os.path.join(traces, trace_folder(verdict["name"]))
            verdict["trace_files"] = save_trace(engine, run_id, folder)
    return verdicts


def phase_run():
    """The run phase: it sends each suite to the engine and it follows it."""
    base = inp("engine-url", os.environ.get("KVALITE_URL", "http://localhost:8080"))
    token = inp("token", os.environ.get("KVALITE_TOKEN", ""))
    work = os.environ["KVALITE_WORK"]
    traces = os.path.join(work, "traces")
    os.makedirs(work, exist_ok=True)

    engine = Engine(base, token)
    if not engine.healthy():
        fail("no KVALITE engine answers at %s — give the engine-url input, or start the engine on this runner" % base)
    facts = engine.request("GET", "/health")
    log("the engine at %s answers: %s" % (base, json.dumps(facts)))

    iso_key = inp("iso-key")
    iso = inp("iso")
    if iso and not iso_key:
        if iso.startswith("http://") or iso.startswith("https://"):
            log("the action puts the ISO %s in the storage of the engine" % iso)
            iso_key = import_iso(engine, iso)
        else:
            iso_key = iso

    options = {}
    if inp("test"):
        options["test"] = inp("test")
    if inp("driver"):
        options["driver"] = inp("driver")
    if iso_key:
        options["iso_key"] = iso_key

    prefix = inp("suite-prefix", default_prefix())
    poll = float(inp("poll-seconds", "5"))
    keep = flag("keep-suites", False)
    want = inp("artifacts", "failed")

    results = {
        "engine": base,
        # The engine states its own public address in each trace URL. The
        # input replaces the host of that URL, for an engine that answers at
        # a second address.
        # The engine runs a YAML suite with its loopback transport, and that
        # transport gives each trace URL the name "kvalite.engine". No
        # browser resolves it. Thus the address of the engine is the default
        # here, and the input gives the public address of the web UI.
        "trace_base": inp("trace-base-url", base).rstrip("/"),
        "suites": [],
        "verdicts": [],
        "status": "passed",
    }
    for path in suite_files(inp("suites"), required=not inp("tests")):
        name = suite_name(path, prefix)
        log("::group::%s" % path)
        started = time.time()
        record = {"file": path, "name": name}
        try:
            stored = upload(engine, path, name)
            record["title"] = stored.get("title", "")
            exec_record = run_suite(engine, name, options, poll)
        except EngineError as err:
            log("::endgroup::")
            record["status"] = "error"
            record["detail"] = str(err)
            results["suites"].append(record)
            results["verdicts"].append({
                "name": path, "status": "error", "detail": str(err), "suite_file": path,
            })
            results["status"] = "error"
            warn("the suite %s did not run: %s" % (path, err))
            continue
        finally:
            if not keep:
                try:
                    engine.request("DELETE", "/suites/" + urllib.parse.quote(name))
                except EngineError:
                    pass
        record["status"] = exec_record.get("status", "error")
        record["exec_id"] = exec_record.get("id", "")
        record["seconds"] = round(time.time() - started, 1)
        results["suites"].append(record)

        for verdict in exec_record.get("verdicts", []):
            verdict["suite_file"] = path
            # The engine knows the uploaded copy, and a person knows the file
            # of the repository. Thus the report gives the path of the file.
            verdict["name"] = verdict.get("name", "").replace(name, path, 1)
            results["verdicts"].append(verdict)
            run_id = verdict.get("run_id", "")
            keep_trace = want == "always" or (want == "failed" and verdict["status"] not in GOOD)
            if run_id and keep_trace:
                folder = os.path.join(traces, trace_folder(verdict["name"]))
                verdict["trace_files"] = save_trace(engine, run_id, folder)
        log("::endgroup::")
        log("%s: %s" % (path, record["status"]))

    results["verdicts"] += pytest_verdicts(engine, work, traces, want)

    for verdict in results["verdicts"]:
        if verdict["status"] not in GOOD:
            results["status"] = "failed" if results["status"] != "error" else "error"
    if not results["verdicts"]:
        results["status"] = "error"

    with open(os.path.join(work, "results.json"), "w", encoding="utf-8") as f:
        json.dump(results, f, indent=2, ensure_ascii=False)
    counts = tally(results["verdicts"])
    output("status", results["status"])
    output("passed", str(counts["passed"]))
    output("failed", str(counts["failed"] + counts["error"] + counts["canceled"]))
    output("skipped", str(counts["skipped"]))
    output("results-json", os.path.join(work, "results.json"))
    output("traces-path", traces)
    output("has-traces", "true" if os.path.isdir(traces) and os.listdir(traces) else "false")
    return 0


def default_prefix():
    """Gives the prefix of the suite names of this workflow.

    Two pull requests can test at the same time, and each one must keep its
    own file. Thus the number of the pull request, or the name of the
    branch, is in the name.
    """
    ref = os.environ.get("GITHUB_REF_NAME", "local")
    repo = os.environ.get("GITHUB_REPOSITORY", "kvalite").split("/")[-1]
    return re.sub(r"[^A-Za-z0-9]+", "-", "ci-%s-%s-" % (repo, ref))


def tally(verdicts):
    counts = {key: 0 for key in LABELS["en"]}
    for verdict in verdicts:
        counts[verdict.get("status", "error")] = counts.get(verdict.get("status", "error"), 0) + 1
    return counts


# ------------------------------------------------------------------ the report

def duration(usage):
    if not usage:
        return ""
    seconds = usage.get("runtime_seconds") or 0
    if not seconds:
        return ""
    if seconds < 10:
        return "%.1fs" % seconds
    if seconds < 60:
        return "%.0fs" % seconds
    return "%dm %ds" % (int(seconds) // 60, int(seconds) % 60)


def table(results, lang):
    """Makes the verdict table of the report, in the language of the input."""
    labels = LABELS.get(lang, LABELS["ikea"])
    lines = ["| | Test | Verdict | Time | Trace |", "|---|---|---|---|---|"]
    for verdict in results["verdicts"]:
        status = verdict.get("status", "error")
        name = verdict.get("name", "")
        url = verdict.get("url", "")
        if url and results.get("trace_base"):
            url = re.sub(r"^https?://[^/]+", results["trace_base"], url)
        run_id = verdict.get("run_id", "")
        trace = "[%s](%s)" % (run_id.split("-")[-1] or "trace", url) if url else ""
        lines.append("| %s | `%s` | **%s** | %s | %s |" % (
            ICONS.get(status, "•"), name, labels.get(status, status.upper()),
            duration(verdict.get("usage")), trace))
    return "\n".join(lines)


def details(results):
    """Gives the message of each test that did not pass."""
    out = []
    for verdict in results["verdicts"]:
        if verdict.get("status") in GOOD or not verdict.get("detail"):
            continue
        out.append("<details><summary><code>%s</code></summary>\n\n```\n%s\n```\n</details>"
                   % (verdict.get("name", ""), verdict["detail"].strip()[:4000]))
    return "\n\n".join(out)


def skips(results, lang):
    """Gives the cause of each test that the runner skipped.

    A skipped test is the usual answer for a checkpoint that the engine does
    not have, or for an ISO with no value. A person of the pull request must
    see that cause; if not, the report shows an empty verdict with no
    explanation.
    """
    labels = LABELS.get(lang, LABELS["ikea"])
    out = []
    for verdict in results["verdicts"]:
        if verdict.get("status") != "skipped" or not verdict.get("detail"):
            continue
        out.append("%s **%s** `%s` — %s" % (
            ICONS["skipped"], labels["skipped"], verdict.get("name", ""),
            verdict["detail"].strip().split("\n")[0][:300]))
    return "\n\n".join(out)


def body(results, lang, artifact_url):
    """Makes the full report for the comment and for the job summary."""
    labels = LABELS.get(lang, LABELS["ikea"])
    counts = tally(results["verdicts"])
    parts = []
    for status in ("passed", "failed", "error", "canceled", "skipped"):
        if counts.get(status):
            parts.append("%d %s" % (counts[status], labels.get(status, status)))
    head = "%s **KVALITE** — %s" % (
        ICONS.get(results.get("status", "error"), "•"), ", ".join(parts) or "no test")
    text = [head, "", table(results, lang)]
    detail = details(results)
    if detail:
        text += ["", detail]
    skipped = skips(results, lang)
    if skipped:
        text += ["", skipped]
    feet = []
    if artifact_url:
        feet.append("[the traces of this run](%s)" % artifact_url)
    sha = os.environ.get("KVALITE_HEAD_SHA", "")
    if sha:
        feet.append("commit `%s`" % sha[:7])
    feet.append("engine `%s`" % results.get("engine", ""))
    text += ["", "<sub>%s</sub>" % " · ".join(feet)]
    return "\n".join(text)


class GitHub:
    """The client of the GitHub API of this workflow."""

    def __init__(self, token):
        self.token = token
        self.api = os.environ.get("GITHUB_API_URL", "https://api.github.com")
        self.repo = os.environ.get("GITHUB_REPOSITORY", "")

    def request(self, method, path, body=None):
        url = self.api + path
        data = json.dumps(body).encode("utf-8") if body is not None else None
        headers = {
            "Accept": "application/vnd.github+json",
            "Authorization": "Bearer " + self.token,
            "X-GitHub-Api-Version": "2022-11-28",
        }
        if data:
            headers["Content-Type"] = "application/json"
        req = urllib.request.Request(url, data=data, headers=headers, method=method)
        with urllib.request.urlopen(req, timeout=60) as resp:
            payload = resp.read()
        return json.loads(payload) if payload else {}


def pull_number():
    """Gives the number of the pull request of this workflow, or zero."""
    path = os.environ.get("GITHUB_EVENT_PATH", "")
    if not path or not os.path.isfile(path):
        return 0
    with open(path, encoding="utf-8") as f:
        event = json.load(f)
    for key in ("pull_request", "issue"):
        if isinstance(event.get(key), dict) and event[key].get("number"):
            return int(event[key]["number"])
    return 0


def comment(gh, number, text, key):
    """Writes the report on the pull request, and it keeps one comment.

    The marker names the comment of this action. Thus a new commit changes
    the comment that is there, and a long pull request gets no second copy
    for each push.
    """
    marker = MARKER % key
    text = marker + "\n" + text
    path = "/repos/%s/issues/%d/comments" % (gh.repo, number)
    try:
        for item in gh.request("GET", path + "?per_page=100"):
            if marker in (item.get("body") or ""):
                gh.request("PATCH", "/repos/%s/issues/comments/%d" % (gh.repo, item["id"]),
                           {"body": text})
                log("the action changed the comment %d of the pull request" % item["id"])
                return
        gh.request("POST", path, {"body": text})
        log("the action wrote the comment of the pull request")
    except urllib.error.HTTPError as err:
        warn("the action could not write the comment (HTTP %d). The workflow needs "
             "`pull-requests: write`, and a pull request from a fork gets no write "
             "permission." % err.code)


def annotations(results):
    """Makes one annotation for each test that did not pass.

    The annotation goes to the line of the test in its suite file. Thus a
    person sees the failure in the file view of the pull request.
    """
    out = []
    for verdict in results["verdicts"]:
        if verdict.get("status") in GOOD:
            continue
        path = verdict.get("suite_file", "")
        name = verdict.get("name", "").split("::")[-1]
        line = 1
        if path and os.path.isfile(path):
            with open(path, encoding="utf-8") as f:
                for number, text in enumerate(f, start=1):
                    # A YAML test is "- name: <test>", and a pytest test is
                    # "def <test>(". Thus one search covers the two files.
                    if re.search(r"name:\s*%s\s*$" % re.escape(name), text.strip()) \
                            or re.match(r"\s*(async\s+)?def\s+%s\s*\(" % re.escape(name.split("[")[0]), text):
                        line = number
                        break
        out.append({
            "path": path or "README.md",
            "start_line": line,
            "end_line": line,
            "annotation_level": "failure",
            "title": "KVALITE: %s" % verdict.get("status", "error"),
            "message": (verdict.get("detail") or "the test did not pass")[:4000],
        })
    return out[:50]


def check_run(gh, results, text):
    """Makes the check run of this report on the head commit."""
    sha = os.environ.get("KVALITE_HEAD_SHA", os.environ.get("GITHUB_SHA", ""))
    if not sha:
        return
    counts = tally(results["verdicts"])
    conclusion = "success" if results.get("status") == "passed" else "failure"
    title = "%d passed, %d failed, %d skipped" % (
        counts["passed"], counts["failed"] + counts["error"] + counts["canceled"], counts["skipped"])
    try:
        gh.request("POST", "/repos/%s/check-runs" % gh.repo, {
            "name": inp("check-name", "KVALITE"),
            "head_sha": sha,
            "status": "completed",
            "conclusion": conclusion,
            "output": {
                "title": title,
                "summary": text[:60000],
                "annotations": annotations(results),
            },
        })
        log("the action made the check run on %s" % sha[:7])
    except urllib.error.HTTPError as err:
        warn("the action could not make the check run (HTTP %d). The workflow needs "
             "`checks: write`." % err.code)


def phase_report():
    """The report phase: the job summary, the comment and the check run."""
    work = os.environ["KVALITE_WORK"]
    path = os.path.join(work, "results.json")
    if not os.path.isfile(path):
        fail("the action has no results.json — the run phase did not complete")
    with open(path, encoding="utf-8") as f:
        results = json.load(f)

    lang = inp("lang", "ikea")
    if lang not in LABELS:
        warn("the language %r is not ikea, en or sv — the action uses ikea" % lang)
        lang = "ikea"
    text = body(results, lang, inp("artifact-url"))

    summary = os.environ.get("GITHUB_STEP_SUMMARY")
    if summary:
        with open(summary, "a", encoding="utf-8") as f:
            f.write(text + "\n")

    token = inp("github-token")
    number = pull_number()
    if token:
        gh = GitHub(token)
        if flag("comment", True) and number:
            comment(gh, number, text, inp("comment-key", inp("check-name", "kvalite")))
        if flag("check", True):
            check_run(gh, results, text)
    elif flag("comment", True) or flag("check", True):
        warn("the action got no github-token, and thus it wrote no comment and no check run")

    counts = tally(results["verdicts"])
    bad = counts["failed"] + counts["error"] + counts["canceled"]
    log("KVALITE: %d passed, %d failed, %d skipped" % (counts["passed"], bad, counts["skipped"]))
    if bad and flag("fail-on-error", True):
        fail("%d of %d tests did not pass" % (bad, len(results["verdicts"])))
    return 0


def main():
    phase = sys.argv[1] if len(sys.argv) > 1 else ""
    if phase == "run":
        return phase_run()
    if phase == "report":
        return phase_report()
    print("usage: kvalite_ci.py run|report", file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main())
