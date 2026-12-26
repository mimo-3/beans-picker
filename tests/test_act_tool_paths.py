from __future__ import annotations

import asyncio
import json
from dataclasses import replace
from pathlib import Path

import pytest
from mcp.types import TextContent

from beans_picker._json import JsonValue
from beans_picker.candidates.build import BuildOptions, build_candidates
from beans_picker.driver.sentinel import ActivationSentinel
from beans_picker.driver.types import ToolOk, ToolRefused, ToolResult, carried_foreground
from beans_picker.errors import DriverTimeout, ToolError
from beans_picker.observe.png import Rgba
from beans_picker.observe.snapshot import build_snapshot
from beans_picker.observe.types import Snapshot
from beans_picker.server import error
from beans_picker.tools.act import NEW_CANDIDATES, SETTLE_RETAKES, act_tool
from tests.fakes import FakeDriver
from tests.helpers import blank, encode_png, paint, snap_fixture
from tests.test_act import first, popup_window, row_window, text_window
from tests.test_state import el
from tests.tool_fakes import FakeSession, jev_picking, shown

CLOSE_ALL = "\u3059\u3079\u3066\u3092\u9589\u3058\u308b"


def _ok() -> ToolOk:
    return ToolOk(data={"effect": "confirmed"}, text="", ms=1)


class _Stealing:
    """A driver whose every call brings the target app forward; the sentinel puts the previous app back."""

    def __init__(self, pid: int) -> None:
        self.pid = pid
        self.front: int | None = 1
        self.fail: Exception | None = None
        self.driver = FakeDriver(self._call)
        self.driver.sentinel = ActivationSentinel(self._front, sleep=_never, restore=self._restore)

    async def _front(self) -> int | None:
        return self.front

    async def _restore(self, pid: int) -> bool:
        self.front = pid
        return True

    async def _call(self, tool: str, args: dict[str, object]) -> ToolResult:
        self.front = self.pid
        self.driver.sentinel.end(tool)
        await self.driver.sentinel.sample()
        if self.fail is not None:
            raise self.fail
        return _ok()


async def _never(_: float) -> None:
    await asyncio.Event().wait()


async def test_an_activation_is_reported_and_the_step_still_verified(tmp_path: Path) -> None:
    calc = snap_fixture("calculator")
    stealing = _Stealing(calc.pid)
    session = FakeSession([calc, shown(calc, "7")], jev_picking('"Seven"'), driver=stealing.driver, cache=tmp_path)
    out = await act_tool(session, {"app": "Calculator", "instruction": "press 7"})
    assert out["status"] == "done"
    assert list(out)[-1] == "foreground"
    assert [(f["pid"], f["restored"]) for f in out["foreground"]] == [(calc.pid, True)]
    assert set(out["foreground"][0]) == {"pid", "during", "at", "restored"}
    assert stealing.front == 1
    assert not stealing.driver.sentinel.watching


async def test_each_step_of_a_sequence_reports_its_activations(tmp_path: Path) -> None:
    calc = snap_fixture("calculator")
    seven = next(c for c in build_candidates(calc) if "Seven" in c.summary)
    stealing = _Stealing(calc.pid)
    snaps = [calc, shown(calc, "7"), shown(calc, "77")]
    session = FakeSession(snaps, driver=stealing.driver, cache=tmp_path)
    step = {"instruction": "7", "candidateId": seven.id}
    out = await act_tool(session, {"pid": calc.pid, **step, "then": [step]})  # type: ignore[typeddict-item]
    assert out["steps"][0]["status"] == "done"
    assert [len(s.get("foreground", [])) for s in out["steps"]] == [1, 1]
    assert out["foreground"] == [f for s in out["steps"] for f in s.get("foreground", [])]


async def test_a_step_that_times_out_after_an_activation_still_reports_it(tmp_path: Path) -> None:
    calc = snap_fixture("calculator")
    stealing = _Stealing(calc.pid)
    stealing.fail = DriverTimeout("cua-driver did not answer click")
    session = FakeSession([calc, shown(calc, "7")], jev_picking('"Seven"'), driver=stealing.driver, cache=tmp_path)
    with pytest.raises(DriverTimeout) as info:
        await act_tool(session, {"app": "Calculator", "instruction": "press 7"})
    assert [a.pid for a in carried_foreground(info.value).activations] == [calc.pid]
    failed = error("driver_timeout", "slow", carried_foreground(info.value))
    first = failed.content[0]
    assert isinstance(first, TextContent)
    assert [f["pid"] for f in json.loads(first.text)["foreground"]] == [calc.pid]
    assert not stealing.driver.sentinel.watching


async def test_a_later_step_that_times_out_keeps_its_activation(tmp_path: Path) -> None:
    calc = snap_fixture("calculator")
    seven = next(c for c in build_candidates(calc) if "Seven" in c.summary)
    stealing = _Stealing(calc.pid)
    calls = 0

    async def on_call(tool: str, args: dict[str, object]) -> ToolResult:
        nonlocal calls
        calls += 1
        stealing.fail = DriverTimeout("slow") if calls > 1 else None
        return await stealing._call(tool, args)

    stealing.driver.on_call = on_call
    session = FakeSession([calc, shown(calc, "7"), shown(calc, "77")], driver=stealing.driver, cache=tmp_path)
    step = {"instruction": "7", "candidateId": seven.id}
    out = await act_tool(session, {"pid": calc.pid, **step, "then": [step]})  # type: ignore[typeddict-item]
    assert [s["status"] for s in out["steps"]] == ["done", "failed"]
    assert out["steps"][1]["code"] == "driver_timeout"
    assert len(out["steps"][1].get("foreground", [])) == 1
    assert len(out["foreground"]) == 2


async def test_a_quiet_step_has_no_foreground(tmp_path: Path) -> None:
    calc = snap_fixture("calculator")
    session = FakeSession([calc, shown(calc, "7")], jev_picking('"Seven"'), cache=tmp_path)
    out = await act_tool(session, {"app": "Calculator", "instruction": "press 7"})
    assert out["status"] == "done"
    assert "foreground" not in out


async def test_a_clear_pick_reports_the_pick_and_usage_last(tmp_path: Path) -> None:
    calc = snap_fixture("calculator")
    session = FakeSession([calc, shown(calc, "7")], jev_picking('"Seven"'), cache=tmp_path)
    out = await act_tool(session, {"app": "Calculator", "instruction": "press 7"})
    assert list(out) == ["status", "window", "message", "action", "verification", "change", "pick", "jev"]
    assert out["pick"] == {"p": 0.95, "rule": "strict"}
    assert out["action"]["route"]
    assert out["change"]["texts_changed"] == ["7"]


async def test_a_candidate_id_step_reports_no_usage_and_never_opens_jev(tmp_path: Path) -> None:
    calc = snap_fixture("calculator")
    seven = next(c for c in build_candidates(calc) if "Seven" in c.summary)
    session = FakeSession([calc, shown(calc, "7")], cache=tmp_path)
    out = await act_tool(session, {"pid": calc.pid, "instruction": "7", "candidateId": seven.id})
    assert out["status"] == "done"
    assert "jev" not in out
    assert "pick" not in out
    assert session.jev_calls == 0


async def test_then_stops_at_a_middle_ambiguous_step(tmp_path: Path) -> None:
    calc = snap_fixture("calculator")
    seven = next(c for c in build_candidates(calc) if "Seven" in c.summary)
    after = shown(calc, "7")
    session = FakeSession([calc, after], jev_picking('"Seven"', '"Eight"'), cache=tmp_path)
    out = await act_tool(
        session,
        {
            "pid": calc.pid,
            "instruction": "7",
            "candidateId": seven.id,
            "then": [{"instruction": "a digit"}, {"instruction": "8", "candidateId": seven.id}],
        },
    )
    assert list(out) == ["status", "message", "window", "steps", "skipped"]
    assert out["status"] == "ambiguous"
    assert out["message"] == "stopped at step 2 of 3 (ambiguous); the rest were not run"
    assert out["skipped"] == 1
    assert [s["status"] for s in out["steps"]] == ["done", "ambiguous"]
    assert all("window" not in s for s in out["steps"])
    assert "jev" not in out["steps"][0]
    assert out["steps"][1]["jev"] == {"calls": 1, "inputTokens": 10, "ms": 1}
    assert len(session.calls) == 1


async def test_a_sequence_that_runs_through_has_no_skipped_count(tmp_path: Path) -> None:
    calc = snap_fixture("calculator")
    seven = next(c for c in build_candidates(calc) if "Seven" in c.summary)
    snaps = [calc, shown(calc, "7"), shown(calc, "77")]
    session = FakeSession(snaps, cache=tmp_path)
    out = await act_tool(
        session, {"pid": calc.pid, "instruction": "7", "candidateId": seven.id, "then": [{"instruction": "7"}]}
    )
    assert out["status"] == "not_found"
    out = await act_tool(
        FakeSession(snaps, cache=tmp_path),
        {"pid": calc.pid, "instruction": "7", "candidateId": seven.id, "then": []},
    )
    assert "steps" not in out
    session = FakeSession(snaps, cache=tmp_path)
    out = await act_tool(
        session,
        {
            "pid": calc.pid,
            "instruction": "7",
            "candidateId": seven.id,
            "then": [{"instruction": "7", "candidateId": seven.id}],
        },
    )
    assert out["message"] == "ran all 2 steps"
    assert "skipped" not in out


async def test_a_failing_first_step_still_answers_as_a_sequence(tmp_path: Path) -> None:
    calc = snap_fixture("calculator")
    session = FakeSession([calc], cache=tmp_path)
    out = await act_tool(
        session,
        {"pid": calc.pid, "instruction": "x", "candidateId": "cdeadbeef", "then": [{"instruction": "y"}] * 3},
    )
    assert (out["status"], out["skipped"]) == ("not_found", 3)
    assert out["message"] == "stopped at step 1 of 4 (not_found); the rest were not run"


async def test_pre_checks_text_not_used_and_foreground_required(tmp_path: Path) -> None:
    calc = snap_fixture("calculator")
    cands = build_candidates(calc)
    seven = next(c for c in cands if "Seven" in c.summary)
    session = FakeSession([calc], cache=tmp_path)
    out = await act_tool(session, {"pid": calc.pid, "instruction": "7", "candidateId": seven.id, "text": "7"})
    assert list(out) == ["status", "code", "window", "message", "action"]
    assert out["code"] == "text_not_used"
    assert out["message"] == "click enters no text; leave `text` out or pick a text candidate"
    background_less = [c for c in cands if c.needs_foreground]
    if background_less:
        out = await act_tool(
            session,
            {"pid": calc.pid, "instruction": "m", "candidateId": background_less[0].id, "allowDestructive": True},
        )
        assert out["code"] == "foreground_required"
    assert session.calls == []


async def test_a_destructive_pick_by_jev_asks_first_and_carries_the_pick(tmp_path: Path) -> None:
    calc = snap_fixture("calculator")
    session = FakeSession([calc], jev_picking(CLOSE_ALL), cache=tmp_path)
    out = await act_tool(session, {"pid": calc.pid, "instruction": "close all windows"})
    assert list(out) == ["status", "window", "message", "action", "pick", "jev"]
    assert out["status"] == "needs_confirmation"
    assert out["action"].get("destructive") is True
    assert session.calls == []


async def test_allow_destructive_passes_the_confirmation_and_meets_the_next_check(tmp_path: Path) -> None:
    calc = snap_fixture("calculator")
    close_all = next(c for c in build_candidates(calc) if c.menu is not None and c.menu.path[-1] == CLOSE_ALL)
    assert close_all.destructive
    assert close_all.needs_foreground
    session = FakeSession([calc], cache=tmp_path)
    out = await act_tool(
        session, {"pid": calc.pid, "instruction": "close all", "candidateId": close_all.id, "allowDestructive": True}
    )
    assert list(out) == ["status", "code", "window", "message", "action"]
    assert out["code"] == "foreground_required"
    assert out["message"] == "this menu command has no keyboard shortcut, so it cannot run in the background"
    assert out["action"] == {
        "id": close_all.id,
        "kind": "menu",
        "does": close_all.summary,
        "destructive": True,
        "needsForeground": True,
    }
    assert session.calls == []


async def test_jev_not_found_lists_the_best_five_with_p(tmp_path: Path) -> None:
    win = popup_window("Small", False)
    session = FakeSession([win], jev_picking("no such control"), cache=tmp_path)
    out = await act_tool(session, {"pid": 1, "instruction": "fly"})
    assert list(out) == ["status", "window", "message", "candidates", "jev"]
    assert out["message"] == "Jev found no action for this instruction (p(none)=0.95)"
    assert len(out["candidates"]) == 5
    assert all("p" in c for c in out["candidates"])


async def test_a_text_with_nowhere_to_go_is_not_found(tmp_path: Path) -> None:
    session = FakeSession([row_window()], cache=tmp_path)
    out = await act_tool(session, {"pid": 1, "instruction": "type", "text": "x"})
    assert out == {
        "status": "not_found",
        "window": {"app": "", "pid": 1, "windowId": 1, "title": "Team drive"},
        "message": "no field, pop-up or keypad on this window can take text",
        "jev": {"calls": 1, "inputTokens": 10, "ms": 1},
    }


async def test_a_refusal_is_reported_with_cua_drivers_own_code(tmp_path: Path) -> None:
    calc = snap_fixture("calculator")
    seven = next(c for c in build_candidates(calc) if "Seven" in c.summary)

    def on_call(tool: str, args: dict[str, object]) -> ToolResult:
        return ToolRefused(code="brand_new_code", message="the daemon said no", data={}, text="", ms=1)

    session = FakeSession([calc], driver=FakeDriver(on_call), cache=tmp_path)
    out = await act_tool(session, {"pid": calc.pid, "instruction": "7", "candidateId": seven.id})
    assert list(out) == ["status", "code", "window", "message", "action"]
    assert out["status"] == "failed"
    assert out["code"] == "brand_new_code"
    assert "route" in out["action"]


async def test_a_rows_unchanged_click_is_unverified_not_no_effect(tmp_path: Path) -> None:
    win = row_window()
    row = next(
        c for c in build_candidates(win) if c.kind == "click" and c.target is not None and c.target.role == "AXRow"
    )
    session = FakeSession([win], cache=tmp_path)
    out = await act_tool(session, {"pid": 1, "instruction": "select", "candidateId": row.id})
    assert session.fake_driver.tools == ["click"]
    assert out["status"] == "unverified"
    assert out["message"].startswith("nothing on the window changed, but a row's selection")
    assert out["verification"] == {"snapshots": 5}


async def test_a_field_that_stays_wrong_after_a_second_typing_is_judged_against_the_first_before(
    tmp_path: Path,
) -> None:
    def on_call(tool: str, args: dict[str, object]) -> ToolResult:
        return _ok()

    windows = iter([text_window("120"), text_window("120"), *[text_window("9x")] * 20])
    session = FakeSession(lambda: next(windows), driver=FakeDriver(on_call), cache=tmp_path)
    set_value = first(build_candidates(text_window("120"), BuildOptions(list_text_kinds=True, text="9")), "set_value")
    out = await act_tool(session, {"pid": 1, "instruction": "seats 9", "candidateId": set_value.id, "text": "9"})
    assert out["status"] == "mismatch"
    assert out["action"]["route"] == ["press_key", "press_key", "type_text", "press_key", "press_key", "type_text"]


async def test_a_failed_retype_reports_the_window_it_left(tmp_path: Path) -> None:
    def on_call(tool: str, args: dict[str, object]) -> ToolResult:
        if tool == "press_key":
            return ToolRefused(code="key_refused", message="no keys today", data={}, text="", ms=1)
        return _ok()

    session = FakeSession([text_window("120")], driver=FakeDriver(on_call), cache=tmp_path)
    set_value = first(build_candidates(text_window("120"), BuildOptions(list_text_kinds=True, text="9")), "set_value")
    out = await act_tool(session, {"pid": 1, "instruction": "seats 9", "candidateId": set_value.id, "text": "9"})
    assert list(out) == ["status", "code", "window", "message", "action"]
    assert (out["status"], out["code"], out["message"]) == ("failed", "key_refused", "no keys today")
    assert out["action"]["route"] == ["press_key"]


def _checkbox_window(value: str | None) -> Snapshot:
    frame: JsonValue = {"x": 10, "y": 10, "w": 20, "h": 20}
    elements: list[JsonValue] = [
        el(0, "AXWindow", title="Prefs", frame={"x": 0, "y": 0, "w": 100, "h": 100}),
        el(1, "AXCheckBox", 0, 1, label="Gift", frame=frame, actions=["press"]),
    ]
    md = '- [0] AXWindow "Prefs"\n  - [1] AXCheckBox (Gift) [actions=[press]]'
    snap = build_snapshot({"elements": elements, "tree_markdown": md, "window_title": "Prefs"}, 1, 1)
    if value is not None:
        snap.nodes[1].value = value
    return snap


async def test_a_toggle_whose_state_is_not_read_is_judged_by_its_pixels(tmp_path: Path) -> None:
    shots: list[Rgba] = [blank(100, 100), paint(blank(100, 100), 10, 10, 30, 30, 0)]

    def on_call(tool: str, args: dict[str, object]) -> ToolResult:
        if tool == "get_cursor_position":
            return ToolOk(data={"x": 90, "y": 90}, text="", ms=1)
        if tool == "get_window_state":
            out = args.get("screenshot_out_file")
            assert isinstance(out, str)
            Path(out).write_bytes(encode_png(shots.pop(0) if len(shots) > 1 else shots[0]))
            return ToolOk(data={"window_bounds": {"x": 0, "y": 0, "width": 100, "height": 100}}, text="", ms=1)
        return _ok()

    win = _checkbox_window(None)
    toggle = first(build_candidates(win), "toggle")
    session = FakeSession([win], driver=FakeDriver(on_call), cache=tmp_path)
    out = await act_tool(session, {"pid": 1, "instruction": "tick gift", "candidateId": toggle.id})
    assert out["status"] == "done"
    assert out["message"] == 'CheckBox "Gift" changed its appearance (its state is not in the accessibility tree)'
    assert out["verification"] == {"snapshots": 1}


async def test_a_popup_choice_via_jev_enters_the_text(tmp_path: Path) -> None:
    closed, is_open, chosen = popup_window("Small", False), popup_window("Small", True), popup_window("Large", False)
    session = FakeSession([closed, is_open, chosen], jev_picking("PopUpButton"), cache=tmp_path)
    out = await act_tool(session, {"pid": 1, "instruction": "size large", "text": "Large"})
    assert out["status"] == "done"
    assert session._jev.states[0]["text"] == "Large"


def _dialog_window(open_: bool, *, loading: bool = False) -> Snapshot:
    elements: list[JsonValue] = [el(0, "AXWindow", title="Tags"), el(1, "AXButton", 0, 1, label="Manage tags")]
    md = ['- [0] AXWindow "Tags"', '  - [1] AXButton "Manage tags"']
    if loading:
        # Placeholders for what is still loading.
        elements += [el(i, "AXGroup", 0, 1) for i in range(10, 15)]
        md += [f"  - [{i}] AXGroup" for i in range(10, 15)]
    if open_:
        elements += [el(2, "AXTextField", 0, 1, label="Tag name"), el(3, "AXButton", 0, 1, label="Add tag")]
        md += ['  - [2] AXTextField "Tag name"', '  - [3] AXButton "Add tag"']
    return build_snapshot({"elements": elements, "tree_markdown": "\n".join(md), "window_title": "Tags"}, 1, 1)


async def test_an_act_that_brings_up_controls_hands_back_their_ids(tmp_path: Path) -> None:
    closed, opened = _dialog_window(False), _dialog_window(True)
    manage = next(c for c in build_candidates(closed) if "Manage tags" in c.summary)
    session = FakeSession([closed, opened, opened], cache=tmp_path)
    out = await act_tool(session, {"pid": 1, "instruction": "open tag management", "candidateId": manage.id})
    assert out["status"] == "done"
    new = {c["id"]: c["does"] for c in out["newCandidates"]}
    later = {c.id: c.summary for c in build_candidates(opened, BuildOptions(list_text_kinds=True))}
    assert set(new) <= set(later)
    assert any("Add tag" in d for d in new.values())
    assert any("Tag name" in d for d in new.values())
    assert not any("Manage tags" in d for d in new.values())
    assert "screenText" in out
    assert "newTotal" not in out
    assert out["verification"] == {"snapshots": 2}


async def test_a_click_waits_while_the_page_is_still_loading_and_reports_where_it_landed(tmp_path: Path) -> None:
    closed, loading, opened = _dialog_window(False), _dialog_window(False, loading=True), _dialog_window(True)
    manage = next(c for c in build_candidates(closed) if "Manage tags" in c.summary)
    session = FakeSession([closed, loading, opened, opened, closed], cache=tmp_path)
    out = await act_tool(session, {"pid": 1, "instruction": "open tag management", "candidateId": manage.id})
    assert out["status"] == "done"
    assert out["verification"] == {"snapshots": 3}
    assert any("Add tag" in x for x in out["change"]["appeared"])
    assert any("Tag name" in c["does"] for c in out["newCandidates"])


async def test_a_field_entry_does_not_wait_for_the_window_to_settle(tmp_path: Path) -> None:
    before = text_window("")
    field = first(build_candidates(before, BuildOptions(list_text_kinds=True, text="Ada")), "set_value")
    session = FakeSession([before, text_window("Ada"), text_window("Ada!")], cache=tmp_path)
    out = await act_tool(session, {"pid": 1, "instruction": "name", "candidateId": field.id, "text": "Ada"})
    assert out["status"] == "done"
    assert out["verification"]["snapshots"] == 1
    assert "screenText" not in out


def _page_window(buttons: int) -> Snapshot:
    elements: list[JsonValue] = [el(0, "AXWindow", title="Shop"), el(1, "AXButton", 0, 1, label="Next page")]
    md = ['- [0] AXWindow "Shop"', '  - [1] AXButton "Next page"']
    for i in range(2, buttons + 2):
        elements.append(el(i, "AXButton", 0, 1, label=f"Item {i}"))
        md.append(f'  - [{i}] AXButton "Item {i}"')
    return build_snapshot({"elements": elements, "tree_markdown": "\n".join(md), "window_title": "Shop"}, 1, 1)


async def test_a_step_that_opens_a_long_page_lists_as_many_new_ids_as_an_observe_and_counts_the_rest(
    tmp_path: Path,
) -> None:
    before, after = _page_window(0), _page_window(NEW_CANDIDATES + 5)
    nxt = next(c for c in build_candidates(before) if "Next page" in c.summary)
    session = FakeSession([before, after], cache=tmp_path)
    out = await act_tool(session, {"pid": 1, "instruction": "next page", "candidateId": nxt.id})
    assert len(out["newCandidates"]) == NEW_CANDIDATES
    assert out["newTotal"] == NEW_CANDIDATES + 5


async def test_a_page_whose_controls_keep_changing_ends_the_wait_after_a_few_snapshots(tmp_path: Path) -> None:
    closed = _dialog_window(False)
    manage = next(c for c in build_candidates(closed) if "Manage tags" in c.summary)
    frames = [closed, *[_dialog_window(True, loading=i % 2 == 0) for i in range(20)]]
    session = FakeSession(frames, cache=tmp_path)
    out = await act_tool(session, {"pid": 1, "instruction": "open tag management", "candidateId": manage.id})
    assert out["status"] == "done"
    assert out["verification"] == {"snapshots": 1 + SETTLE_RETAKES}


async def test_a_choice_the_page_puts_back_while_it_settles_is_not_reported_done(tmp_path: Path) -> None:
    closed, is_open, chosen = popup_window("Small", False), popup_window("Small", True), popup_window("Large", False)
    session = FakeSession([closed, is_open, chosen, chosen, closed], jev_picking("PopUpButton"), cache=tmp_path)
    out = await act_tool(session, {"pid": 1, "instruction": "size large", "text": "Large"})
    assert out["status"] != "done"


async def test_a_snapshot_that_fails_while_the_page_settles_keeps_the_step_done(tmp_path: Path) -> None:
    closed, opened = _dialog_window(False), _dialog_window(True)
    manage = next(c for c in build_candidates(closed) if "Manage tags" in c.summary)
    frames = iter([closed, closed, opened])  # the first finds the target

    def snap() -> Snapshot:
        frame = next(frames, None)
        if frame is None:
            raise ToolError("window_not_found", "pid 1 has no window 1")
        return frame

    session = FakeSession(snap, cache=tmp_path)
    out = await act_tool(session, {"pid": 1, "instruction": "open tag management", "candidateId": manage.id})
    assert out["status"] == "done"
    assert out["verification"] == {"snapshots": 1}


@pytest.mark.parametrize("change", ["gone", "disabled", "no_token", "ambiguous", "outside_web"])
async def test_web_retry_stops_when_the_field_is_no_longer_available(tmp_path: Path, change: str) -> None:
    before, after = text_window("120"), text_window("12")
    field = after.nodes[-1]
    if change == "gone":
        after.nodes.pop()
    elif change == "disabled":
        field.enabled = False
    elif change == "no_token":
        field.token = ""
    elif change == "ambiguous":
        after.nodes.append(replace(field, index=3, token=field.token + "-other"))
    else:
        field.parent = None
    session = FakeSession([before, after], cache=tmp_path)
    action = first(build_candidates(before, BuildOptions(list_text_kinds=True)), "set_value")
    out = await act_tool(session, {"pid": 1, "instruction": "seats", "candidateId": action.id, "text": "9"})
    assert session.fake_driver.tools == ["press_key", "press_key", "type_text"]
    assert (out["status"], out["code"]) == ("failed", "target_gone")
    assert out["message"] == "the web field is no longer available; observe again"


async def test_web_retry_uses_the_new_token_for_every_key(tmp_path: Path) -> None:
    before, after = text_window(""), text_window("1")
    after.nodes[-1].token += "-fresh"
    fresh = after.nodes[-1].token
    session = FakeSession([before, after], cache=tmp_path)
    action = first(build_candidates(before, BuildOptions(list_text_kinds=True)), "set_value")
    out = await act_tool(session, {"pid": 1, "instruction": "seats", "candidateId": action.id, "text": "12"})
    assert out["status"] == "mismatch"
    assert [args["element_token"] for _, args in session.calls] == [before.nodes[-1].token, fresh, fresh, fresh]
