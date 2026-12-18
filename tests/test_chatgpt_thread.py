"""`chatgpt:` keeps one ephemeral Codex thread per run (providers/chatgpt.py):
the system prompt goes to Codex once, later turns send only the new screen
and context, and Codex's resend of the thread is a stable prefix for the
prompt cache. Never runs the real Codex CLI or a model."""

import asyncio

import pytest

from freefall import config
from freefall.config import Config, ConfigError, load_config
from freefall.providers import chatgpt
from freefall.providers.base import Message
from freefall.types import Frame
from test_chatgpt_provider import MemoryTransport, fake_codex, note

MSGS = [Message("system", "SYSTEM PROMPT"), Message("user", "Task: open a new Safari tab")]
FRAME = Frame(b"\xff\xd8jpeg", 64, 40, 0.0)


def lines_turn(*lines):
    async def turn(t):
        await t.from_codex.put(
            {"id": 7, **note("item/tool/call", callId="c", tool="freefall_commands", arguments={"lines": list(lines)})}
        )
        await t.from_codex.put(note("turn/completed", turn={"id": "U", "status": "completed"}))

    return turn


def run_memory(on_turn, consume, **kw):
    async def go():
        t = MemoryTransport()
        peer = asyncio.create_task(fake_codex(t, on_turn))
        p = chatgpt.ChatGPTProvider("", argv=["codex", "app-server"], transport_factory=lambda argv, cwd: t, **kw)
        try:
            return await consume(p), t
        finally:
            peer.cancel()
            await chatgpt.close_all()

    return asyncio.run(go())


def methods(t):
    return [m.get("method") for m in t.sent if m.get("method") in ("thread/start", "turn/start")]


def turn_texts(t):
    return [m["params"]["input"][-1]["text"] for m in t.sent if m.get("method") == "turn/start"]


async def two_turns(p, second=MSGS):
    out = [c async for c in p.stream(MSGS, images=[FRAME])]
    out += [c async for c in p.stream(second, images=[FRAME])]
    return out


def test_turns_of_one_run_share_a_thread_and_send_the_prompt_once():
    chunks, t = run_memory(lines_turn("press cmd+t"), two_turns)
    assert chunks == ["press cmd+t\n", "press cmd+t\n"]
    assert methods(t) == ["thread/start", "turn/start", "turn/start"]
    start = next(m for m in t.sent if m.get("method") == "thread/start")["params"]
    assert start["ephemeral"] is True and start["baseInstructions"].endswith("SYSTEM PROMPT")
    first, second = turn_texts(t)
    assert first == "Task: open a new Safari tab"
    assert second.startswith("Next turn of the same task. ") and second.endswith("Task: open a new Safari tab")
    # Every turn still carries the screen: the thread holds the past, not the present.
    assert all(m["params"]["input"][0]["type"] == "image" for m in t.sent if m.get("method") == "turn/start")


def test_thread_turns_one_restores_a_fresh_thread_per_turn():
    _, t = run_memory(lines_turn("press cmd+t"), two_turns, thread_turns=1)
    assert methods(t) == ["thread/start", "turn/start", "thread/start", "turn/start"]
    assert not any(text.startswith("Next turn") for text in turn_texts(t))


def test_the_cap_starts_a_fresh_thread():
    async def three(p):
        for _ in range(3):
            [c async for c in p.stream(MSGS, images=[FRAME])]

    _, t = run_memory(lines_turn("press cmd+t"), three, thread_turns=2)
    assert methods(t) == ["thread/start", "turn/start", "turn/start", "thread/start", "turn/start"]


def test_a_changed_system_prompt_starts_a_fresh_thread():
    other = [Message("system", "ANOTHER PROMPT"), Message("user", "Task: continue")]
    _, t = run_memory(lines_turn("press cmd+t"), lambda p: two_turns(p, other))
    assert methods(t) == ["thread/start", "turn/start", "thread/start", "turn/start"]
    starts = [m["params"]["baseInstructions"] for m in t.sent if m.get("method") == "thread/start"]
    assert starts[0].endswith("SYSTEM PROMPT") and starts[1].endswith("ANOTHER PROMPT")


def test_end_run_drops_the_thread():
    async def consume(p):
        [c async for c in p.stream(MSGS, images=[FRAME])]
        p.end_run()
        [c async for c in p.stream(MSGS, images=[FRAME])]

    _, t = run_memory(lines_turn("press cmd+t"), consume)
    assert methods(t) == ["thread/start", "turn/start", "thread/start", "turn/start"]


def test_an_interrupted_turn_is_not_continued():
    # The brain stopped reading mid-turn (Esc twice, a new utterance): the
    # thread's state is unknown, so the next turn starts a fresh one.
    async def consume(p):
        gen = p.stream(MSGS, images=[FRAME])
        await gen.__anext__()
        await gen.aclose()
        [c async for c in p.stream(MSGS, images=[FRAME])]

    _, t = run_memory(lines_turn("press cmd+t", 'done "ok"'), consume)
    assert methods(t) == ["thread/start", "turn/start", "thread/start", "turn/start"]
    assert any(m.get("method") == "turn/interrupt" for m in t.sent)


def test_a_failed_turn_is_not_continued():
    calls = {"n": 0}

    async def turn(t):
        calls["n"] += 1
        if calls["n"] == 1:
            await t.from_codex.put(
                note("turn/completed", turn={"id": "U", "status": "failed", "error": {"message": "boom"}})
            )
        else:
            await lines_turn("press cmd+t")(t)

    async def consume(p):
        with pytest.raises(chatgpt.ProviderError):
            [c async for c in p.stream(MSGS, images=[FRAME])]
        return [c async for c in p.stream(MSGS, images=[FRAME])]

    chunks, t = run_memory(turn, consume)
    assert chunks == ["press cmd+t\n"]
    assert methods(t) == ["thread/start", "turn/start", "thread/start", "turn/start"]


def test_config_reaches_the_provider_and_is_bounded(tmp_path, monkeypatch):
    cfg = Config(provider="chatgpt:", codex_bin=str(tmp_path / "codex"), data_dir=str(tmp_path), codex_thread_turns=3)
    assert chatgpt.create("", cfg).thread_turns == 3
    assert chatgpt.create("", Config()).thread_turns == chatgpt.DEFAULT_THREAD_TURNS == 12
    monkeypatch.setattr(config, "CONFIG_PATHS", [tmp_path / "absent.toml"])
    for v in ("0", "101"):
        monkeypatch.setenv("FREEFALL_CODEX_THREAD_TURNS", v)
        with pytest.raises(ConfigError, match="codex_thread_turns"):
            load_config()
    monkeypatch.setenv("FREEFALL_CODEX_THREAD_TURNS", "4")
    assert load_config().codex_thread_turns == 4
