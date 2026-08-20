# kvalite-action

Test a pull request with [KVALITE](https://github.com/Jellyfrog/KVALITE), the
test automation engine for operating systems.

KVALITE boots a real operating system under QEMU/KVM or in a Kubernetes
cluster, and it controls that system as a person does: with a virtual
keyboard, a virtual mouse, the serial console and OCR of the framebuffer.
This action gives the guest tests of a repository to an engine, and it reports
the verdict of each test on the pull request.

```yaml
name: KVALITE

on: [pull_request]

permissions:
  contents: read
  pull-requests: write
  checks: write

jobs:
  tests:
    runs-on: ubuntu-latest
    steps:
      - uses: actions/checkout@v5
      - uses: Jellyfrog/kvalite-action@v1
        with:
          engine-url: ${{ secrets.KVALITE_URL }}
          token: ${{ secrets.KVALITE_TOKEN }}
          suites: tests/*.yaml
```

## What the pull request gets

- **One comment** with the verdict of each test — GODKÄND or UNDERKÄND — the
  time of each run and a link to the trace. The action changes that comment at
  each new commit, and thus a long pull request gets no second copy.
- **One check run** with an annotation at the line of each test that did not
  pass, in its own file. Thus the failure is also in the file view.
- **One artifact** with the video of each run, the serial log, the timeline
  and the screen of each assert. The `artifacts` input selects `failed` (the
  default), `always` or `never`.
- **The job summary** with the same table, also for a workflow with no write
  permission.

## The two frontends

KVALITE tests a guest with YAML suites or with pytest, and this action does
the two together. The verdicts come to one report.

```yaml
      - uses: Jellyfrog/kvalite-action@v1
        with:
          engine-url: ${{ secrets.KVALITE_URL }}
          suites: tests/*.yaml            # the engine runs these
          tests: tests/test_desktop.py    # pytest runs these
```

**The YAML suites.** The action puts a copy of each file in the storage of
the engine, it starts the suite, and it polls the record of that execution.
The engine does each wait, each retry and each match. Thus the runner needs no
Go toolchain, no Python package and no container, and a GitHub-hosted runner
is sufficient.

**The pytest tests.** The action makes a Python environment with the
`kvalite` client, and it runs pytest against the same engine. The plugin of
that client writes the verdict of each test as JSON, and thus the report
shows the pytest tests beside the YAML tests. Give `pytest-command` for a
repository with its own environment:

```yaml
        with:
          tests: tests/
          pytest-command: uv run pytest    # the lock file of the repository
          pytest-args: -m slow -v
```

Without that input, the action makes a venv and it installs `client-spec`
(the default is `kvalite`) and pytest.

## The engine

The action needs an engine that already operates, and the runner must reach
the address of that engine. There are two usual arrangements:

- **A hosted runner and an engine of your own.** The engine is on a machine
  with KVM, or in a Kubernetes cluster with KubeVirt, and it answers at a name
  that the runner resolves.
- **A runner beside the engine.** The runner is in the same network or in the
  same cluster, and `engine-url` is the internal address, for example
  `http://kvalite.kvalite.svc:8080`. Then no address of the engine is on the
  internet.

An engine keeps its ISO cache and its checkpoints. Thus the second pull
request of a day starts with no download, and a test that restores a
checkpoint takes minutes and not an hour.

`token` is an API token of the engine (`kvalite token mint --roles write`).
An engine that permits anonymous access needs none.

The trace links come from the engine. An engine that runs a YAML suite gives
each link the internal name of its loopback transport, so give
`trace-base-url` the public address of the web UI:

```yaml
          trace-base-url: https://kvalite.example.com
```

## A pull request from a fork

GitHub gives no secret and no write permission to a workflow of a fork. Thus
the action reaches no engine that needs a token, and it writes no comment and
no check run. It writes a warning there, and it stops no workflow. Give the
tests of a fork a second event, for example a label or `workflow_dispatch`,
and a person of the repository then starts them.

## The inputs

| Input | The default | What it does |
|---|---|---|
| `suites` | — | The YAML suite files, as paths or globs, separated by a new line or by a comma. |
| `tests` | — | The pytest files or directories, with the same separators. |
| `engine-url` | `http://localhost:8080` | The address of the engine. |
| `token` | — | An API token of the engine. |
| `test` | — | Run only the YAML tests whose name contains this text. |
| `driver` | — | The driver of each test that names no driver: `kvm`, `qemu` or `kubevirt`. |
| `iso` | — | A URL or a storage key that replaces the ISO of each YAML test. |
| `pytest-command` | — | The command of the pytest tests, for example `uv run pytest`. |
| `client-spec` | `kvalite` | The pip requirement of the client for the environment of the action. |
| `pytest-args` | `-v` | More arguments for pytest. |
| `lang` | `ikea` | The language of the verdict labels: `ikea`, `en` or `sv`. |
| `artifacts` | `failed` | Which traces to upload: `failed`, `always` or `never`. |
| `artifact-name` | `kvalite-traces` | The name of the workflow artifact. |
| `artifact-retention-days` | `14` | The number of days that GitHub keeps the artifact. |
| `trace-base-url` | the engine URL | The public address of the web UI, for the links of the report. |
| `comment` | `true` | Write the report as one comment of the pull request. |
| `check` | `true` | Make the check run with the annotations. |
| `check-name` | `KVALITE` | The name of the check run. |
| `fail-on-error` | `true` | Give the step a failure when a test does not pass. |
| `keep-suites` | `false` | Keep the uploaded copy of each YAML suite in the engine. |
| `poll-seconds` | `5` | The time between two polls during a suite. |
| `github-token` | `github.token` | The token for the comment and for the check run. |

The outputs are `status`, `passed`, `failed`, `skipped`, `results-json` and
`artifact-url`. Thus a second step can read the verdicts.

## The duration

An installation of an operating system takes 30 minutes or more, and the
duration changes by a factor of ten with the load of the host machine. A
GitHub job stops after six hours. Thus give a long suite its own job with a
label or with `workflow_dispatch`, and give the fast suites the job that each
pull request runs.

## The program

`kvalite_ci.py` is the program of the action, and it uses the standard library
only: a `pip install` on a runner is a second thing that can fail. It has two
phases. `run` sends the tests and writes `results.json` with the traces, and
`report` writes the job summary, the comment and the check run. The upload of
the artifact is between the two, because the comment gives the address of that
artifact.

```sh
python3 -m unittest discover -s . -v      # the tests of this repository
```

## License

MIT. See [LICENSE](LICENSE).
