"""Spoken "press <name>" resolved against the client's element table with no
model (instant.match_element). The line it makes, `press #N`, goes through
the safety gate and the client like a model's. No TCP, no model, no OS input."""

import asyncio

import pytest

from freefall import instant
from freefall.elements import parse_table
from test_elements import FIELD, RESULT, SEARCH, SEND, client, payload
from test_server import send, until

COMPOSE = dict(n=5, role="AXButton", title="Compose", id="compose", x=40, y=60, w=30, h=16)
INBOX_TAB = dict(n=6, role="AXRadioButton", subrole="AXTabButton", title="Inbox", x=4, y=80, w=30, h=12)
INBOX_LINK = dict(n=7, role="AXLink", title="Inbox", x=40, y=80, w=30, h=12)
OFF = dict(n=8, role="AXButton", title="Archive", enabled=False, x=80, y=80, w=30, h=12)
TABLE = parse_table(payload(FIELD, SEARCH, SEND, RESULT, COMPOSE, INBOX_TAB, INBOX_LINK, OFF))


@pytest.mark.parametrize(
    "text, n",
    [
        ("press Search", 2),
        ("Press search.", 2),
        ("click the Compose button", 5),
        ("tap on Compose", 5),
        ("please hit Compose please", 5),
        ("select Send", 3),  # matched here; the gate's name floor asks before it runs
        ("press 'Compose'", 5),
        ("press  compose ", 5),
        ("click the Inbox link", 7),  # the role word picks between two "Inbox" controls
    ],
)
def test_one_named_control_matches(text, n):
    intent = instant.match_element(text, TABLE)
    assert intent is not None and intent.kind == "element" and intent.element == n
    assert instant.plan(intent, 128, 96) == [f"press #{n}"]


@pytest.mark.parametrize(
    "text",
    [
        "press Inbox",  # two controls go by that name
        "press Archive",  # disabled
        "press No search yet",  # static text, not a control
        "press Compos",  # not the name
        "press Compose and then Send",
        "press Search field",  # "field" is no control word
        "click Compose button twice",
        "Compose",  # no verb
        "press a",  # one character
        "type Compose",
    ],
)
def test_everything_else_goes_to_the_model(text):
    assert instant.match_element(text, TABLE) is None


def test_no_table_means_no_match():
    assert instant.match_element("press Search", None) is None


def test_press_return_stays_a_key():
    # instant.match handles keys first; match_element never sees them in the
    # session, and would not match a control named "return" either way.
    assert instant.match("press return", platform="macos") is not None
    assert instant.match("press Search", platform="macos") is None


def test_spoken_press_runs_as_an_element_command_through_the_gate():
    async def run():
        async with client() as (ws, s):
            await send(ws, "ax.elements", **payload(FIELD, SEARCH, SEND, COMPOSE))
            await asyncio.sleep(0.05)
            # A benign named button: the gate's fast path, no decider, no model.
            await send(ws, "input.text.append", text="press Compose")
            safety = await until(ws, "computer.safety.finished")
            assert safety["outcome"] == "allow"
            c = (await until(ws, "computer.commands"))["cmds"][0]
            assert c["line"] == "press #5" and c["element"] == dict(table="t1", n=5) and c["mode"] == "background"
            await send(ws, "computer.command.results", results=[dict(cmd_id=c["cmd_id"], at=1, ok=True)])
            done = await until(ws, "task.updated", state="done")
            assert done["title"] == "press Compose"
            await asyncio.wait_for(s.job, 2)

            # A name the rules flag (Send) asks first: the shortcut never bypasses the floor.
            await send(ws, "input.text.append", text="press Send")
            q = await until(ws, "confirm.request")
            assert q["summary"] == 'press #3 (button "Send")'
            await send(ws, "confirm.reply", confirm_id=q["confirm_id"], approved=False)
            await asyncio.wait_for(s.job, 2)

    asyncio.run(run())


def test_an_unknown_name_still_goes_to_the_model(monkeypatch):
    built = []

    class Planner:
        name = "fake:test"
        timing = None

        async def stream(self, *a, **kw):
            yield 'done "ok"\n'

    def provider(*args, **kwargs):
        built.append(args[0])
        return Planner()

    monkeypatch.setattr("freefall.server.session.get_provider", provider)

    async def run():
        async with client(mode="dry-run") as (ws, s):
            await send(ws, "ax.elements", **payload(FIELD, SEARCH, SEND))
            await asyncio.sleep(0.05)
            await send(ws, "input.text.append", text="press Compose")
            await until(ws, "computer.label.updated", label="Thinking")
            c = (await until(ws, "computer.commands"))["cmds"][0]
            await send(ws, "computer.command.results", results=[dict(cmd_id=c["cmd_id"], at=1, ok=True)])
            await asyncio.wait_for(s.job, 3)

    asyncio.run(run())
    assert built == ["fake"]
