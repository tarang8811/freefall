# Faster and cheaper on a ChatGPT plan: the `claude/plan-speed` branch

What this branch changes, how to turn each part on or off, and how to
measure it on a Mac. Everything here keeps the safety model: every line
still goes through the safety gate, Codex stays locked down and ephemeral,
and nothing new leaves the Mac.

## What is in it

Taken from upstream PR #1974 (ivan-rivera-projects), one commit each:

| Commit | What it does | Setting |
|---|---|---|
| Safety: fast path for presses on benign named controls | `press #N` on an enabled, named button, link, menu item or tab outside a dialog skips the decider | `risk_fast_path` |
| Safety: answer floor-forced risk checks locally and cache risk answers | No decider call when the rule floor already forces a confirm; identical checks on the same frame reuse the score | `risk_local`, `risk_cache` |
| Server: move per-frame Pillow work off the event loop | JPEG decode, diff and crops run in a worker thread | always on |
| Client: burst screen capture to 20 fps for 1.5 s after each action | The reaction frame reaches the brain in tens of ms instead of the 4 fps idle cadence | `burstFPS` in the Mac client |
| Planner: cache the static prompt and cut vision tokens with downscaled frames | `cache_control` for Anthropic and OpenRouter Claude models, `prompt_cache_key` for OpenAI Responses; frames downscaled to `planner_max_edge` (default 1024) | `planner_max_edge` (0 = off) |
| Protocol: bundle frame metadata into the binary frame (kind 4) | Removes the 50 ms metadata grace wait before settle | always on, old clients still accepted |
| Client: skip redundant AX element reads on heartbeat frames | No AX read when the pixels did not change | always on |

Taken from upstream PR #1587 (Theskr142):

- Reuse HTTPS connections after the last planner response event: no new
  TCP and TLS handshake per turn for API providers.

Left out of #1974 on purpose: speculative prefill (never adopted on Codex and
billed when discarded), the routines and router features, Live warm-up and
streaming speech-to-text (needs an API key).

New in this branch:

- **One Codex thread per run** (`src/freefall/providers/chatgpt.py`). The
  system prompt goes to Codex once; each turn sends only the new screen and
  context. Codex resends the thread as a stable prefix, so OpenAI's prompt
  cache serves the instructions and the earlier turns. Cap:
  `codex_thread_turns` (default 12, `FREEFALL_CODEX_THREAD_TURNS`); 1 restores
  a fresh thread per turn. A changed prompt, an interrupted or failed turn, or
  the end of the run always starts a fresh thread.
- **"press <name>" with no model** (`src/freefall/instant.py`,
  `match_element`). With a target app, "press Search", "click the Compose
  button" or "tap Inbox tab" resolves against the element table and runs as
  `press #N` through the gate. Two matches, a disabled control or an unknown
  name go to the planner.

## The fastest setup on the plan

```toml
# ~/.config/freefall/config.toml
provider = "chatgpt:"
decider = "local"          # no decider round trip; the offline check stays
codex_effort = "low"
codex_thread_turns = 12
planner_max_edge = 1024
risk_fast_path = true
risk_local = true
risk_cache = true
stt_early = "on"           # transcription starts during the pause before release
```

Keep a target app selected (Background or Private mode) so the element table
is sent: that is what makes "press <name>" and the fast path work.

## Measuring it (on a Mac, nothing here runs in CI)

Offline, no model, Freefall's own overhead only:

```sh
make venv
.venv/bin/python scripts/bench_speed.py --runs 5 --planner codex-stub --label after
```

Compare the `action p50` and `done p50` columns against the committed
`BENCHMARKS.md` numbers for the same machine class.

With the real ChatGPT plan, before and after the thread change:

```sh
# fresh thread every turn (old behaviour)
FREEFALL_CODEX_THREAD_TURNS=1 freefall run --provider chatgpt: --runs-dir ~/ff-runs "open a new tab and search for weather"
# shared thread (new default)
freefall run --provider chatgpt: --runs-dir ~/ff-runs "open a new tab and search for weather"
freefall replay ~/ff-runs/<run>.jsonl
```

`replay` prints the six clocks per line. The ones that should move:
`inference` (time to the first command of each turn after the first) and the
`input_tokens` the Codex token usage reports. The first turn of a run is the
same either way: nothing is cached yet.

For "press <name>": say "press <a button name>" with a target app selected
and check the run log: its `run_done` event has `summary: element` and
`turns: 0`, and no `turn` event was written. The time from release to the
client's `computer.commands` should be under 100 ms.

## What this does not change

- Codex's own time to first token. Freefall cannot pre-start a Codex turn,
  so there is no speculative prefill on the plan.
- The decider cannot run on the plan cheaply. `local` or a loopback
  one-token model (upstream PRs #1827, #1678) is the fast choice.
- Multi-step tasks stay bounded by one Codex turn per action.
