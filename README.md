# Harness Studio

Codex CLI에 코드 수정을 맡기고, 테스트와 검수까지 거친 결과를 확인하는 로컬 웹 프로그램입니다. [English](#english)

![샘플 작업이 올라간 작업 보드](docs/board.png)

작업을 실행하면 이 순서로 진행합니다.

1. 원본 저장소는 그대로 두고, 따로 만든 작업 폴더(git worktree)에서 Codex가 코드를 고칩니다.
2. 미리 적어 둔 테스트 명령을 돌립니다.
3. 읽기 전용으로 띄운 다른 Codex가 바뀐 코드를 검수합니다.
4. 테스트나 검수에서 걸리면 정해 둔 횟수(최대 3번)까지 다시 고칩니다.
5. 바뀐 내용, 테스트 결과, 검수 의견을 한 화면에 모아 보여 줍니다.

병합이나 push는 하지 않습니다. 결과를 보고 직접 합치면 됩니다.

## 켜 보기

Python 3.10 이상과 Git이 필요합니다. 파이썬 표준 라이브러리만 써서 같이 설치되는 패키지는 없습니다.

[uv](https://docs.astral.sh/uv/)가 있으면 한 줄로 켤 수 있습니다.

```bash
uvx --from git+https://github.com/lukemin-dev/harness-studio harness-studio --open
```

저장소를 받아서 켜려면 이렇게 합니다.

```bash
git clone https://github.com/lukemin-dev/harness-studio.git
cd harness-studio
python3 -m harness.app --open
```

Windows에서는 `python -m harness.app --open`을 쓰거나 `start.cmd`를 더블클릭합니다.

브라우저에서 http://127.0.0.1:8765 가 열립니다. 포트와 데이터 폴더는 `--port 8766 --data 원하는폴더`처럼 바꿀 수 있습니다.

Codex가 없어도 화면은 볼 수 있습니다. **샘플 준비**를 누르고 작업 카드의 **데모**를 누르면, AI를 부르지 않고 단계가 넘어가는 모습만 보여 줍니다.

![데모를 실행한 화면](docs/demo-run.png)

## Codex로 실행하기

1. [Codex CLI](https://github.com/openai/codex)를 설치하고 `codex login`으로 로그인합니다. API 키를 따로 살 필요는 없고, 쓰고 있는 ChatGPT 요금제의 Codex 사용량에서 빠집니다.
2. 샘플 카드에서 **Codex 실행**을 눌러 봅니다. 계산기 예제에 설명 한 줄을 추가하고 테스트와 검수까지 돌립니다.
3. **프로젝트 연결**에서 내 Git 저장소의 맨 위 폴더를 등록합니다. 커밋이 하나 이상 있어야 하고, 커밋하지 않은 변경이 있으면 시작하지 않습니다.
4. **새 작업**에 할 일과 완료 기준을 적고 실행합니다.
5. 결과에서 변경 내용과 검사 결과, 보고서를 확인합니다.

할 일과 완료 기준은 이런 식으로 적습니다.

> 이 XML에서 MSSQL 방식의 문자열 연결을 PostgreSQL 문법으로 바꿔 주세요. SQL ID와 파라미터 이름, 조회 조건은 그대로 두세요.

> 지정한 XML 한 개만 바뀌어야 합니다. XML이 정상으로 읽히고, 바꾸기 전후의 SQL ID가 같아야 합니다.

바뀐 파일이 허용 범위 안인지는 프로그램이 검사합니다. SQL의 뜻이 그대로인지 같은 것은 등록한 테스트와 검수하는 Codex가 봅니다. 실제 DB나 화면은 직접 확인해야 합니다.

자주 하는 작업은 양식으로도 채울 수 있습니다. 쓰는 법은 [분석부터 검수까지 사용하기](docs/WORKFLOW-GUIDE.md)에 있습니다.

## 프로젝트 설정

| 항목 | 쓰는 법 |
|---|---|
| 수정 허용 파일 | 저장소 기준 상대 경로를 한 줄에 하나씩 적습니다. 예: `src/mapper/common.xml` |
| 검사 명령 | 명령과 인자를 나눠 JSON 배열로 적습니다. 아래 예시 참고 |
| 재수정 횟수 | 검사나 검수에서 떨어졌을 때 다시 시도할 횟수입니다. 0~3 |
| 제한시간 | 작업 하나에 쓸 전체 시간입니다. 10~7200초 |
| 프로젝트 규칙 | 건드리면 안 되는 것이나 지켜야 할 구조를 적습니다 |
| Codex 모델 | 비우면 CLI 기본 설정을 씁니다 |

```json
[
  ["{python}", "-m", "unittest", "discover", "-s", "tests", "-v"]
]
```

`{python}`은 Harness Studio를 실행한 Python으로 바뀝니다. 셸을 거치지 않으므로 `&&`나 `>` 같은 문법은 쓸 수 없습니다.

허용 파일에는 `*`를 쓸 수 있는데, `/`까지 포함해서 맞춥니다. 좁게 잡으려면 파일을 하나씩 적으세요.

## 상태

| 상태 | 뜻 |
|---|---|
| 소스·검사 통과 | 등록한 검사 명령과 검수를 모두 통과 |
| 소스 검수 통과 | 검수는 통과했지만 등록한 검사 명령이 없음 |
| 검증 실패 | 다시 고쳐도 검사나 검수를 통과하지 못함 |
| 확인 필요 | 허용 범위를 벗어난 수정, 로그인 오류, 시간 초과 등으로 멈춤 |
| 종료로 중단 | 실행 중에 프로그램이 꺼졌음 |
| 데모 완료 | 단계만 보여 준 것이라 실제 검증은 아님 |

위쪽에 `Codex 설치 확인`이라고 떠도 로그인까지 확인한 것은 아닙니다. 로그인은 `codex login status`로 확인하세요.

## 쓰기 전에 알아 둘 점

- 혼자 쓰는 로컬 도구이고, 작업은 한 번에 하나만 실행합니다. 팀 계정, 원격 접속, 자동 배포, PR 생성은 없습니다.
- 검사 명령은 내 PC 권한으로 실행됩니다. 믿을 수 있는 저장소와 명령만 등록하세요. worktree는 보안을 위한 격리 환경이 아닙니다. 자세한 범위는 [SECURITY.md](SECURITY.md)에 있습니다.
- 허용 파일 검사는 고친 뒤에 확인하는 방식이라 접근 자체를 막지는 못합니다. Git이 무시하는 파일이나 외부 서비스에서 생긴 변경도 잡지 못합니다.
- 고치는 Codex와 검수하는 Codex는 따로 실행되지만 같은 모델을 씁니다.
- Codex 사용량이나 비용은 보여 주지 않습니다.
- 프로그램을 강제로 끄면 실행 중이던 프로세스가 남을 수 있습니다.
- 작업 기록과 로그는 `.harness/`에 암호화하지 않고 저장합니다. 이 폴더는 Git에 올라가지 않습니다.
- 로그는 명령 하나에 1,500줄까지만 남깁니다.

실제 Codex 실행은 2026년 10월 Windows에서 계산기 샘플로 확인했습니다([기록](docs/END-TO-END-VALIDATION.md)). 큰 저장소에서 오래 돌려 보지는 않았습니다.

## 테스트

```bash
python3 -m unittest discover -s tests -v
node --test tests/frontend.test.cjs
```

AI 호출만 가짜로 바꾸고, 임시 Git 저장소와 실제 검사 명령으로 돌립니다. GitHub Actions에서도 Windows와 Linux로 같은 테스트를 돌립니다. Node는 화면 코드 테스트에만 필요합니다.

```text
harness/
  app.py          로컬 HTTP 서버와 샘플 만들기
  core.py         작업 기록(SQLite), 작업 폴더, 실행과 중단, 검수
  bridge.py       터미널에서 상태를 보고 작업을 등록하는 도구
  static/         관리 화면
tests/            자동 테스트
```

작업을 하나씩 반복 실행하는 아이디어는 [Ralph](https://github.com/chrismdp/ralph)에서 얻었고, 코드는 따로 만들었습니다.

## English

Harness Studio is a local web app for the Codex CLI. You describe a task, Codex edits the code in a separate git worktree, your own test commands run, and a second, read-only Codex reviews the change. The diff, test output and review end up on one screen. It never merges or pushes for you.

```bash
uvx --from git+https://github.com/lukemin-dev/harness-studio harness-studio --open
```

It needs Python 3.10+ and Git, and installs no other packages. To look around without Codex, click **샘플 준비** (create sample) and then **데모** (demo), which walks through the stages without calling any AI. For real runs, install the Codex CLI and run `codex login`.

The interface is in Korean for now. It runs one task at a time with your own user permissions, so only register repositories and commands you trust.
