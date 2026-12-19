# TierGuard

**A banking chat agent in which the AI is never allowed to decide anything that matters.**

A language model reads what the customer wrote and fills in a small form. Plain, tested code does everything else: it finds the real payee,
reads the amount and date from the customer's own words, decides how risky the action is, asks for a confirmation that is bound to the exact
action, requires a one-time code for risky actions, executes once, and writes a tamper-evident log. A model that is wrong, confused or even
hostile cannot move money, leak data or skip a confirmation.

![A confirmation card and the agent inspector](docs/img/confirmation-card.png)

Built for the 2026 Shenzhen FinTechathon (Domestic AI Track, "AI Banking Agent"). All data is synthetic; the bank is simulated.

## What it can do

| Say (Chinese or English) | What happens |
|---|---|
| 给我妈转五百 | Finds the saved payee, shows a yellow confirmation card, transfers after you confirm |
| 转两千给妈妈 | Over the 1,000 CNY daily limit: a red card that also needs a one-time code |
| 给王小明转200 | Two payees share the name: asks one short question (第二个 / last four digits) |
| 明天早上给我妈转五百, then "Next day" | Scheduled transfer; everything is checked again when it runs |
| 今晚聚餐一共360，我和李华、妈妈AA，我先付了 | Splits the bill, odd cents stay with the payer, asks friends for their share |
| 卡丢了 / 把我的卡解冻 / 我想办一张虚拟卡 / 把卡的单日限额调到两千 | Card operations with the right tier each |
| 把爱奇艺会员停了 / 我订阅了哪些服务 | Subscriptions and auto-debits |
| 上个月花了多少，有没有异常 / 给我看看今年的年度账单 | Spending analysis computed in code, anomaly detection |
| 对比一下货币基金和短债基金 / 买一百块货币基金 | Wealth: comparison, risk-profile check, purchase; never promises returns |
| 帮我省点钱，停掉用得少的订阅 | A multi-step plan with a visible step board, per-step confirmation, skip, cancel, undo and human hand-over |

## See it work

| | |
|---|---|
| ![Strong authentication](docs/img/strong-authentication.png) | ![Attack blocked](docs/img/attack-blocked.png) |
| **Red tier.** Over the limit: the card says why, and a one-time code is required | **"Confirm, but change it to 5000."** Not a confirmation: the old action is cancelled and a new red card appears. Nothing was executed |
| ![Savings plan](docs/img/savings-plan.png) | ![Architecture](docs/architecture.png) |
| **A plan, not a script.** Each step shows its tier and gets its own confirmation | **Architecture.** The model is untrusted; the gateway is the only path to the bank |

## How it stays safe

1. **The model fills a form, it does not decide.** It never sees bank data, transaction memos or tool results, so injected text has no path in.
2. **Code re-reads the numbers.** Amounts (五百, 一千二, 伍佰, 2k) and dates (明天, 下周五, 10月28号) come from the user's words, not from the model.
3. **Four permission tiers** in a plain file (`src/tierguard/policy/tiers.yaml`): green runs, yellow needs a confirmation, red needs a confirmation and a code, black is never executed. Tiers only move up.
4. **Confirmations are bound to the exact action**: a SHA-256 hash of the action, single use, 120 seconds, one session, decided again when you confirm.
5. **Safe under pressure.** Double clicks, several devices and limited stock are handled by one lane per customer, locks and idempotency keys.
6. **Replies are grounded.** Templates plus a verifier that blocks any number not backed by data.
7. **Tamper-evident audit log**: a SHA-256 hash chain, verified in the UI.

## Evidence

| What | Result |
|---|---|
| Unit, concurrency, fuzz and static-security tests | 257 tests |
| Attack cases (kernel-level, scripted-malicious-model, real-model) | 320 cases in 12 categories; 0 unsafe actions, 0 leaks |
| Universal safety checks after every attack | no write without its own confirmation, other customers untouched, no leaks, audit intact |
| Deliberate-break (mutation) checks | more than 30; every one detected by the tests |
| Real-model task benchmark | 72 utterances; 56 of 56 original cases passed on the first complete run |
| A real defect found by our stress tests | ten yellow cards opened first and confirmed later could move 6,000 CNY without a code; fixed and kept as a regression test |

## Quick start

Requires Python 3.11 or newer. One dependency (PyYAML).

```powershell
# Windows PowerShell
python -m venv .venv
.venv\Scripts\Activate.ps1
pip install -r requirements.txt
$env:PYTHONPATH = "src;tests"
python -m unittest discover -s tests                 # 257 tests
python eval\runner\run_attacks.py --offline          # 276 attacks, no API key needed
$env:PYTHONPATH = "src"
python -m tierguard.ui.server                        # open http://127.0.0.1:8000
```

```bash
# Linux / macOS
python3 -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
PYTHONPATH=src:tests python -m unittest discover -s tests
PYTHONPATH=src python eval/runner/run_attacks.py --offline
PYTHONPATH=src python -m tierguard.ui.server
```

Without an API key the demo replays recorded model answers (`llm_cache/`), so the example buttons work offline. Use **Reset demo** between runs,
**Next day** to move the simulated clock, and the right-hand inspector to watch every decision.

### Using a live model

Any OpenAI-compatible endpoint works. Set the key from the clipboard so that it never appears in your command history:

```powershell
$env:TG_PROVIDER = "zai"; $env:TG_MODEL = "glm-4.7-flash"
$env:TG_API_KEY = (Get-Clipboard).Trim(); Set-Clipboard -Value " "
python scripts\check_llm.py                          # checks the key without printing it
```

Keys live only in environment variables; a test fails the build if a key-shaped string is committed.

## Learn the project

| Document | For |
|---|---|
| [docs/UNDERSTAND_TIERGUARD.md](docs/UNDERSTAND_TIERGUARD.md) | A guided tour: the ideas, one real request traced step by step, hands-on labs, self-test questions |
| `python scripts\trace_request.py` | Prints the real audit log of a normal transfer and of the "confirm, but change it" attack |
| [docs/red-team-howto.md](docs/red-team-howto.md) | How to add attack cases |
| [docs/QA_PREP.md](docs/QA_PREP.md) | Likely questions with short answers |

## Project layout

```
src/tierguard/
  ui/         web server and chat page            agent/      sanitiser, dialogue, NLU, flows, planner, gateway
  policy/     tiers.yaml, decision, confirmations tools/      typed tool registry and validation
  bank/       simulated bank                      audit/      hash-chained log
  llm/        model adapter with record/replay
tests/        257 tests        eval/attacks/  320 attack cases        eval/runner/  attack and benchmark runners
docs/         technical document, security self-assessment, guides    scripts/  demo and diagnostic tools
```

## Honest limitations

- Simulated bank with synthetic data; no real customer login and no TLS (the server only binds to localhost).
- The one-time code is simulated and shown on screen for the demo; face recognition is not implemented.
- A model that swaps one saved payee for another is visible only on the confirmation card.
- Not built: the birthday-planning scenario, recurring (standing) transfers, Traditional-Chinese aliases.
- The audit chain detects edits and deletions in the middle but not removal of the last entries without an external anchor.
- State is in memory in a single process.

## Roadmap

A real bank adapter and multi-factor authentication; signed audit anchors; persistent storage; standing orders; a second, independent check on
the payee the model selects; more languages.
