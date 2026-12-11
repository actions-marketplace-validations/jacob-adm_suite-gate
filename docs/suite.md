# The tools

suite-gate runs and connects a set of separate command-line tools. Each one answers one question
about a repository, a release or a machine, and each has its own repository, tests and
documentation. This page lists them with the pages that test or measure them, so you can decide
which to stack.

## What each tool reports

| Tool | What it reports | Install |
| --- | --- | --- |
| [git-surface](https://github.com/jacob-adm/git-surface) | What a branch changes that runs or is trusted: CI files, install scripts, hooks, dependency files, AI agent instruction files and hidden text | `pip install git-surface` |
| [trust-path](https://github.com/jacob-adm/trust-path) | The paths by which untrusted input (pull request titles, issue text, fork code) can reach a secret, a write permission, an environment or an AI agent action in GitHub Actions workflows | `pip install trust-path` |
| [release-drift](https://github.com/jacob-adm/release-drift) | What changed between two releases of a PyPI or npm package, what a lockfile upgrade pulls in, and the files of a release that are not in its git tag | `pip install release-drift` |
| [git-overlap](https://github.com/jacob-adm/git-overlap) | Which files each branch changes, and which branches will collide before they are merged | `pip install git-overlap` |
| [pr-merge-audit](https://github.com/jacob-adm/pr-merge-audit) | Which open pull requests merge cleanly with the base branch, which conflict, and which break each other's tests | `pip install pr-merge-audit` |
| [bug-age](https://github.com/jacob-adm/bug-age) | How long fixed bugs lived in a repository, in commits, days and releases, from its history alone | `pip install bug-age` |
| [glassbox](https://github.com/jacob-adm/glassbox) | What AI agents and other local processes can reach on macOS and Linux: files and directories, persistence and network connections | `brew install jacob-adm/tap/glassbox` |
| [devdrop](https://github.com/jacob-adm/devdrop) | Installs one Android or iOS build on every attached device, emulator and simulator, after checking that each can run it | `pip install git+https://github.com/jacob-adm/devdrop` |
| suite-gate | One verdict per branch from git-surface, trust-path, release-drift and git-overlap, a GitHub Action, and an MCP server for git-surface, trust-path, release-drift, git-overlap, pr-merge-audit and glassbox | `pip install suite-gate` |

## Evidence

Each page below is in the tool's repository, describes how its numbers were produced, and gives
the command to produce them again.

| Tool | Page | What it shows |
| --- | --- | --- |
| git-surface | [Documented attacks, replayed](https://github.com/jacob-adm/git-surface/blob/main/docs/incidents.md) | Published attacks rebuilt as branches, with what `git surface` reports for each; a test checks the page against the command's output |
| trust-path | [Benchmark](https://github.com/jacob-adm/trust-path/blob/main/docs/benchmark.md) | Pinned commits of public repositories, including commits before documented incidents, and a per-file comparison with zizmor |
| trust-path | [Records on popular repositories](https://github.com/jacob-adm/trust-path/blob/main/docs/noise.md) | 179 records on the 100 most-starred repositories with workflows, each read by hand: 37 open or open but not verified, the rest guarded, data only or wrong |
| release-drift | [Findings on ordinary releases](https://github.com/jacob-adm/release-drift/blob/main/docs/noise.md) | 199 release pairs of the most-downloaded PyPI and npm packages: 10.6% have a finding, and the replayed 2026 attacks are still reported |
| release-drift | [Source comparison](https://github.com/jacob-adm/release-drift/blob/main/docs/source-comparison.md) | Every file a build writes that is not in git and that the source check accepts, and why |
| git-overlap | [Using it with other tools](https://github.com/jacob-adm/git-overlap/blob/main/docs/other-tools.md) | Tested stacks with git-surface, trust-path and pr-merge-audit |
| pr-merge-audit | [Testing](https://github.com/jacob-adm/pr-merge-audit/blob/main/docs/testing.md), [Timings](https://github.com/jacob-adm/pr-merge-audit/blob/main/docs/timings.md) | Tests on real git repositories without mocks, and the cost of a build in test-suite runs |
| bug-age | [Accuracy](https://github.com/jacob-adm/bug-age/blob/main/docs/accuracy.md) | The bug-introducing commit it names, against a developer-informed oracle (Rosa et al., ICSE 2021, 83 Python fixes): F1 0.63, with PyDriller's B-SZZ at 0.61 on the same fixes |
| glassbox | [Using glassbox with other tools](https://github.com/jacob-adm/glassbox/blob/main/docs/integration.md) | Real runs beside other tools on macOS, with the commands and output |
| devdrop | [Testing](https://github.com/jacob-adm/devdrop/blob/main/docs/testing.md) | Unit, CLI and fuzz tests, and end-to-end runs on emulators, simulators and an attached iPhone |
| suite-gate | [GitHub Action](action.md), [Gate](gate.md) | The verdict rules, and the tests that run the Action as a pull request checkout |

## Using them together

- On every pull request: the [GitHub Action](action.md) runs git-surface, trust-path,
  release-drift and git-overlap and gives one verdict.
- From an AI agent: the [MCP server](mcp.md) offers each of its six tools that is installed, and
  those six write the same [audit result format](format.md) with `--audit-json`.
- Each tool also runs on its own, with its own CI example in its repository.
