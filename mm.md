refactor: 하드코딩 비밀값을 .env 로 이전 + AI advisor 를 `claude -p` 로 전환

## 배경
- Gmail 앱 비밀번호가 gmail_sender.py / gmail_etf/run.py 에 하드코딩돼 있었고 로그인이 거절되는 상태였음.
- KRX_ID/KRX_PW 는 셸(.bashrc) 환경변수에만 의존, ANTHROPIC_API_KEY 는 없으면 AI 조언이 조용히 skip 되고 있었음.

## 변경
- src/candle/env.py (신규): 프로젝트 루트 .env 를 os.environ 으로 로드(stdlib only, 기존 환경변수 우선).
  get_gmail_credentials() 는 GMAIL_SENDER / GMAIL_APP_PASSWORD 가 없으면 RuntimeError.
- src/candle/__init__.py: import 시 .env 자동 로드 → pykrx 가 KRX_ID/KRX_PW 를 환경변수로 읽음.
- gmail_sender.py, src/candle/gmail_etf/run.py: 하드코딩 비밀번호/계정 제거, get_gmail_credentials() 사용.
- .env.example (신규): GMAIL_SENDER, GMAIL_APP_PASSWORD, KRX_ID, KRX_PW 템플릿. .gitignore 에 .env 추가.
- src/candle/simulate/ai_advisor.py: anthropic SDK/ANTHROPIC_API_KEY 제거, `claude -p` subprocess 호출로 전환
  (json-schema 구조화 출력, --tools "" ). 기본 설정이면 MCP/스킬/CLAUDE.md 로드로 호출당 ~$3 가 들어
  --disable-slash-commands --strict-mcp-config --setting-sources "" --max-budget-usd 0.5 적용(최소 호출 ~$0.01).
  claude CLI 가 PATH 에 없을 때만 skip.
- simulate/run.py, cli.py, universe/kospi200.py: 안내 문구/주석 갱신.

## 참고
- 옛 Gmail 앱 비밀번호는 git 히스토리에 남아 있으므로 폐기하고 새로 발급 필요.
- pyproject.toml 의 anthropic 의존성은 미사용이나 이번에는 유지.

Co-Authored-By: Claude Sonnet 5.5 <noreply@anthropic.com>
Claude-Session: https://claude.ai/code/session_01QyPagQpBePnWDfC2XzoQk7
