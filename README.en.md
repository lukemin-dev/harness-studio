# Harness Studio

[한국어](./README.md) | English

A local web app that lets Codex or Claude Code edit code in a separate git worktree, runs your tests, and has a second, read-only AI review the change before you merge it yourself. Claude can review what Codex wrote, or the other way round.

![Clicking demo on the task card goes through path check, Codex edit, tests and review, then shows the result screen](docs/demo-en.gif)

The recording is the demo, which does not call any AI. The green strip with English text was added to the recording; the app itself is in Korean for now. With Git and [uv](https://docs.astral.sh/uv/), one line starts it:

```bash
uvx --from git+https://github.com/lukemin-dev/harness-studio harness-studio --open
```

Do not shorten it to `uvx harness-studio`. The `harness-studio` package on PyPI is a different program by someone else.

When the browser opens, click **샘플 준비** (create sample), then **데모** (demo) on the task card. You need neither Codex nor Claude Code for this.

## What happens when you run a task

1. Your repository stays untouched. The AI you chose as editor works in a separate folder (a git worktree).
2. The test commands you registered run.
3. The AI you chose as reviewer is started separately, read-only, and reviews the change.
4. If the tests or the review fail, the editor tries again, up to the number of retries you set (3 at most).
5. The change, the test results and the review are collected on one screen.

It never merges or pushes. You look at the result and merge it yourself.

## Start it

You need Python 3.10 or newer and Git. It uses only the Python standard library, so no other packages are installed.

Without uv, clone the repository:

```bash
git clone https://github.com/lukemin-dev/harness-studio.git
cd harness-studio
python3 -m harness.app --open
```

On Windows, use `python -m harness.app --open`. Double-clicking `start.cmd` also works, unless PowerShell scripts are blocked, which is the Windows default.

It opens http://127.0.0.1:8765 in your browser. You can change the port and the data folder, for example `--port 8766 --data some-folder`. Press Ctrl+C in the terminal to stop it.

The demo only shows the stages and what each one does. It does not edit code or run tests.

## Buttons and labels in English

| On screen | Meaning |
|---|---|
| 샘플 준비 | Create a small calculator project to try things on |
| 데모 | Demo, walks through the stages without AI |
| Codex 실행, Claude 실행, Codex·Claude 실행 | Run the task with the AI set in the project |
| 수정 담당, 검수 담당 | Editor and reviewer: Codex or Claude |
| 프로젝트 연결 | Register a Git repository |
| 새 작업 | New task |
| 경로 확인, Codex 수정, 자동 검사, 독립 검수 | The four stages: path check, edit, tests, review |
| 실행 로그, 변경 내용, 검사 결과 | Log, diff, results |
| 보고서 받기 | Download the report |
| 실행 중단 | Stop the run |

## Run it with an AI

Install the one you want to use and sign in. One is enough.

| | Sign in | Usage |
|---|---|---|
| [Codex CLI](https://github.com/openai/codex) | `codex login` | The Codex usage of your ChatGPT plan |
| [Claude Code](https://code.claude.com/docs) | `claude auth login` | The usage of your Claude plan |

1. Click **Codex 실행** on the sample card. It says **Claude 실행** if only Claude Code is installed. It adds a one-line description to the calculator example, then runs the test and the review.
2. Under **프로젝트 연결**, register the top folder of your own Git repository and choose the editor and the reviewer. It needs at least one commit, and a run does not start while there are uncommitted changes.
3. Under **새 작업**, write what to do and when it counts as done, then run it.
4. Check the change, the test results and the report.

Registered tasks sit on the board as cards and move between columns depending on the result.

![Task board with the sample task](docs/board.png)

A task and its acceptance criteria look like this:

> Change the MSSQL-style string concatenation in this XML to PostgreSQL syntax. Keep the SQL IDs, parameter names and query conditions as they are.

> Only the given XML file may change. The XML must still parse, and the SQL IDs must be the same before and after.

The program checks whether the changed files are inside the allowed scope. Whether the meaning of the SQL stayed the same is up to your registered tests and the reviewer. Check the real database and screens yourself.

There are templates for common tasks. They are described in [the workflow guide](docs/WORKFLOW-GUIDE.md) (in Korean).

## Project settings

| Setting | How to fill it in |
|---|---|
| 수정 허용 파일 (files that may change) | One path per line, relative to the repository, for example `src/mapper/common.xml` |
| 검사 명령 (test commands) | A JSON array with the command and its arguments split up, see the example below |
| 재수정 횟수 (retries) | How often to try again after a failed test or review, 0 to 3 |
| 제한시간 (time limit) | Total time for one task, 10 to 7200 seconds |
| 프로젝트 규칙 (project rules) | What must not be touched and which structure to keep |
| 수정 담당, 검수 담당 (editor, reviewer) | Codex or Claude. Both are Codex unless you change it |
| Codex 모델, Claude 모델 (models) | Leave them empty to use the CLI default |

```json
[
  ["{python}", "-m", "unittest", "discover", "-s", "tests", "-v"]
]
```

`{python}` is replaced with the Python that runs Harness Studio. Commands do not go through a shell, so syntax such as `&&` and `>` does not work.

You can use `*` in the allowed files. It also matches `/`, so list files one by one if you want a narrow scope.

## Results

| Status | Meaning |
|---|---|
| 소스·검사 통과 | All registered test commands and the review passed |
| 소스 검수 통과 | The review passed, but no test command is registered |
| 검증 실패 | Tests or review still failed after the retries |
| 확인 필요 | Stopped because of an edit outside the scope, a sign-in error, a timeout or similar |
| 종료로 중단 | The program was closed during the run |
| 데모 완료 | Only the stages were shown, nothing was verified |

`설치 확인` in the top corner means that the tool is installed. It does not check whether you are signed in. Use `codex login status` or `claude auth status` for that.

## Before you use it

- It is a local tool for one person and runs one task at a time. There are no team accounts, remote access, automatic deployment or pull requests.
- Test commands run with your own user permissions, so register only repositories and commands you trust. A worktree is not a security sandbox. See [SECURITY.md](SECURITY.md) for the details.
- Allowed files are checked after the edit, so the check does not prevent access. It also misses files ignored by Git and changes made in outside services.
- If the editor and the reviewer are the same AI, they run separately but use the same model.
- Claude only gets tools to read and edit files. It cannot run commands or open files outside the working folder, and your own Claude Code settings, hooks and MCP servers are not used.
- When Claude reviews, it receives the whole change as text. The run stops if that is over 200,000 characters or if a new file is not text.
- It does not show AI usage or cost.
- If you force the program to close, processes that were running may be left behind.
- Task records and logs are stored unencrypted in `.harness/` under the folder where you started the program. That folder is not committed to Git.
- Logs keep at most 1,500 lines per command.

I checked real Codex runs on Windows in October 2026 with the calculator sample ([record](docs/END-TO-END-VALIDATION.md), in Korean). For Claude, I ran the real Claude Code 2.1.356 on Linux from edit to review with scripted answers, but not yet with the real model. I have not run it for long on a large repository. I have not run the real Codex on Linux or macOS either.

## Tests

```bash
python3 -m unittest discover -s tests -v
node --test tests/frontend.test.cjs
```

Only the AI calls are replaced. The tests use temporary Git repositories and real test commands. GitHub Actions runs them on Windows and Linux. Node is needed only for the page tests.

```text
harness/
  app.py          local HTTP server and the sample project
  core.py         task records (SQLite), working folders, running, stopping, review
  bridge.py       terminal tool to check status and register tasks
  static/         the web page
tests/            automated tests
```

The idea of repeating one task at a time comes from [Ralph](https://github.com/chrismdp/ralph). The code was written separately.
