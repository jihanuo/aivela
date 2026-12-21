"""P2: one bound target's state in memory — identity, ambiguity, changes,
stale references, password fields, late frames, target switches, tools."""

import asyncio

import pytest

from aivela.desktop_state import (
    AppIdentity,
    DesktopState,
    DesktopStateSubscriber,
    Scope,
    WindowIdentity,
    desktop_find_element,
    desktop_get_changes,
    desktop_get_state,
    desktop_resolve,
    desktop_wait_for,
    summary_for_model,
)
from freefall.elements import ElementTable

APP = AppIdentity(4242, 1)
WIN = WindowIdentity("app", 100, 1)


def el(n, role="AXButton", name=None, id=None, x=0, y=0, w=40, h=20, value=None, layer=None, **kw):
    out = {"n": n, "role": role, "x": x, "y": y, "w": w, "h": h, "enabled": True}
    if name is not None:
        out["title"] = name
    if id is not None:
        out["id"] = id
    if value is not None:
        out["value"] = value
    if layer is not None:
        out["layer"] = layer
    out.update(kw)
    return out


def table(table_id, frame_seq, elements, **kw):
    return {"table": table_id, "frame_seq": frame_seq, "frame": [1280, 800], "elements": elements, **kw}


def bound(state=None, **kw):
    state = state or DesktopState(**kw)
    state.authorize(Scope(APP, WIN, task_id="t1"))
    return state


def test_same_name_buttons_are_ambiguous_and_the_layer_resolves_only_when_unique():
    s = bound()
    s.ingest(table("t1", 1, [el(1, name="OK", x=10), el(2, name="OK", x=500)]), frame_seq=1, observed_at=1.0)
    found = desktop_find_element(s, "AXButton", "OK")
    assert found["status"] == "ambiguous" and len(found["candidates"]) == 2
    assert "element" not in found  # never auto-picked, never clicked
    # A dialog on top with the only layered match: that one is the answer.
    s.ingest(table("t2", 2, [el(1, name="OK", x=10), el(2, name="OK", x=500), el(3, name="OK", x=600, layer="dialog")]), frame_seq=2, observed_at=2.0)
    found = desktop_find_element(s, "AXButton", "OK")
    assert found["status"] == "found" and found["element"]["n"] == 3 and found["table_id"] == "t2"
    assert desktop_find_element(s, "AXButton", "Missing")["status"] == "gone"


def test_a_window_move_is_a_modify_with_an_id_and_a_new_identity_without_one():
    s = bound()
    s.ingest(table("t1", 1, [el(1, id="search-box", x=10, y=10), el(2, name="Help", x=10, y=50)]), frame_seq=1, observed_at=1.0)
    ids = [r.entity_id for r in s.refs]
    # Both move 100 px to the right.
    r = s.ingest(table("t2", 2, [el(1, id="search-box", x=110, y=10), el(2, name="Help", x=110, y=50)]), frame_seq=2, observed_at=2.0)
    assert r["status"] == "changed" and s.desktop_revision == 2
    by_id = {c["entity_id"] for c in r["changes"]["modified"]}
    assert ids[0] in by_id and ids[1] not in by_id  # with an id: same control, moved
    assert len(r["changes"]["removed"]) == 1 and len(r["changes"]["added"]) == 1  # without: a new identity
    # Resolving the old geometry-based id is refused: it is not in the table.
    assert desktop_resolve(s, ids[1])["status"] == "gone"


def test_a_list_reorder_with_ids_changes_nothing_and_dialogs_are_added_on_top():
    s = bound()
    rows = [el(i, role="AXRow", name=f"row {i}", id=f"row-{i}", x=10, y=100 + 20 * i) for i in range(1, 4)]
    s.ingest(table("t1", 1, rows), frame_seq=1, observed_at=1.0)
    reordered = [rows[2], rows[0], rows[1]]
    r = s.ingest(table("t2", 2, reordered), frame_seq=2, observed_at=2.0)
    assert r["status"] == "unchanged" and s.desktop_revision == 1
    # A dialog opens over the list: one added element, layered, listed first.
    r = s.ingest(table("t3", 3, [el(9, name="Save", x=600, y=400, layer="dialog"), *reordered]), frame_seq=3, observed_at=3.0)
    assert [c["name"] for c in r["changes"]["added"]] == ["Save"]
    summary = summary_for_model(s)
    assert summary["controls"][0]["layer"] == "dialog" and summary["controls"][0]["name"] == "Save"


def test_a_restarted_app_or_a_moved_window_drops_every_reference():
    s = bound()
    s.ingest(table("t1", 1, [el(1, id="field", x=10, y=10, role="AXTextField", value="hello")]), frame_seq=1, observed_at=1.0)
    entity = s.refs[0].entity_id
    # Same pid, new creation time: a new app. Everything of the old one goes.
    restarted = Scope(AppIdentity(4242, 2), WIN, task_id="t1")
    assert s.authorize(restarted) is True
    assert s.refs == [] and s.desktop_revision == 0 and s.table_id is None
    assert desktop_resolve(s, entity)["status"] == "gone"
    assert desktop_get_state(s)["controls"] == []
    # Another window of the same app: also cleared.
    s.ingest(table("t2", 5, [el(1, id="field", x=10, y=10, role="AXTextField", value="hello")]), frame_seq=5, observed_at=5.0)
    other = Scope(APP, WindowIdentity("app", 101, 1), task_id="t1")
    s.authorize(other)
    assert s.refs == [] and s.table_id is None
    # Revoked: nothing can be read at all.
    s.authorize(Scope(APP, WIN))
    s.revoke()
    assert desktop_get_state(s) == {"status": "unavailable"}
    assert desktop_find_element(s, "AXButton", "OK") == {"status": "unavailable"}


def test_password_values_are_never_stored_or_summarized():
    s = bound()
    r = s.ingest(
        table("t1", 1, [el(1, id="password-field", role="AXTextField", value="hunter2", x=10, y=10), el(2, id="name", role="AXTextField", value="Jev", x=10, y=50)]),
        frame_seq=1,
        observed_at=1.0,
    )
    values = {c["entity_id"]: c.get("value") for c in r["changes"]["added"]}
    assert all(v is None for v in values.values())  # a change never carries text
    stored = {ref.automation_id: ref.value for ref in s.refs}
    assert stored == {"password-field": None, "name": "Jev"}
    summary = summary_for_model(s, with_values=True)
    texts = [c.get("value") for c in summary["controls"]]
    assert "hunter2" not in texts and "Jev" in texts
    # Typing into the password field changes a value but never says what.
    r = s.ingest(table("t2", 2, [el(1, id="password-field", role="AXTextField", value="h", x=10, y=10), el(2, id="name", role="AXTextField", value="Jev", x=10, y=50)]), frame_seq=2, observed_at=2.0)
    assert "hunter2" not in str(r) and "h" != r["changes"]["modified"][0]["fields"].get("value")


def test_a_burst_of_events_causes_one_refresh_and_a_late_frame_never_wins():
    s = bound()
    s.ingest(table("t1", 10, [el(1, name="A", id="a")]), frame_seq=10, observed_at=1.0)
    for _ in range(10):
        s.mark_pending()
    assert s.take_pending() is True
    assert s.take_pending() is False  # ten events, one refresh
    # An old frame arriving late is refused and changes nothing.
    r = s.ingest(table("t0", 5, [el(1, name="OLD", id="a")]), frame_seq=5, observed_at=0.5)
    assert r["status"] == "stale" and s.frame_seq == 10 and s.refs[0].name == "A"
    # The same table again is unchanged: no revision bump.
    r = s.ingest(table("t1", 10, [el(1, name="A", id="a")]), frame_seq=10, observed_at=2.0)
    assert r["status"] == "unchanged" and s.desktop_revision == 1
    # A table marked unchanged by the client refreshes only the timestamp.
    r = s.ingest({"table": "t1", "frame_seq": 11, "frame": [1280, 800], "unchanged": True}, frame_seq=11, observed_at=3.0)
    assert r["status"] == "unchanged" and s.observed_at == 3.0
    # Without an authorization nothing is accepted.
    bare = DesktopState()
    assert bare.ingest(table("t1", 1, []), frame_seq=1, observed_at=1.0)["status"] == "unavailable"
    assert bare.fallback_due(0.0) is False
    s.last_refresh_at = 0.0
    assert s.fallback_due(2.9) is False and s.fallback_due(3.0) is True


def test_changes_come_back_since_a_revision_or_ask_for_a_resync():
    s = bound(max_diffs=3)
    for i in range(1, 6):
        s.ingest(table(f"t{i}", i, [el(1, name=f"n{i}", id="a")]), frame_seq=i, observed_at=float(i))
    assert s.desktop_revision == 5
    got = desktop_get_changes(s, 3)
    assert got["status"] == "ok" and [c["revision"] for c in got["changes"]] == [4, 5]
    # Older than the bounded history: resync, not a guess.
    assert desktop_get_changes(s, 0)["status"] == "resync_required"
    assert desktop_get_changes(s, 9)["status"] == "resync_required"
    s.revoke()
    assert desktop_get_changes(s, 0)["status"] == "unavailable"


def test_stale_table_and_entity_references_are_refused_before_any_action():
    s = bound()
    s.ingest(table("t1", 1, [el(1, id="a", name="A"), el(2, name="B")]), frame_seq=1, observed_at=1.0)
    old_b = s.refs[1].entity_id
    s.ingest(table("t2", 2, [el(1, id="a", name="A"), el(2, name="B", x=999)]), frame_seq=2, observed_at=2.0)
    # The index #2 is only valid inside its table; the entity that moved is gone.
    assert desktop_resolve(s, old_b)["status"] == "gone"
    assert desktop_resolve(s, s.refs[0].entity_id)["status"] == "found"
    # Asking for an entity of a previous table is a stale reference.
    assert desktop_get_state(s, {"entity_id": old_b})["status"] == "gone"


def test_wait_for_returns_the_latest_state_or_a_clear_outcome():
    async def run():
        s = bound()
        s.ingest(table("t1", 1, [el(1, name="Open", id="open")]), frame_seq=1, observed_at=1.0)
        # Appears on the second refresh.
        calls = []

        def refresh():
            calls.append(1)
            if len(calls) == 2:
                s.ingest(table("t2", 2, [el(1, name="Open", id="open"), el(2, name="Save", id="save", layer="dialog")]), frame_seq=2, observed_at=2.0)

        hit = await desktop_wait_for(s, {"kind": "element", "role": "AXButton", "name": "Save"}, timeout_s=1, refresh=refresh)
        assert hit["status"] == "ok" and hit["state"]["table_id"] == "t2"
        miss = await desktop_wait_for(s, {"kind": "element", "name": "Never"}, timeout_s=0.1)
        assert miss["status"] == "timeout" and miss["state"]["status"] == "ok"
        cancel = asyncio.Event()
        cancel.set()
        assert (await desktop_wait_for(s, {"kind": "element", "name": "Open"}, cancel=cancel))["status"] == "cancelled"
        # The target goes away while waiting.
        async def lose():
            await asyncio.sleep(0.1)
            s.revoke()

        asyncio.create_task(lose())
        out = await desktop_wait_for(s, {"kind": "element", "name": "Never"}, timeout_s=1)
        assert out["status"] == "target_lost"

    asyncio.run(run())


def test_subscriber_scope_update_and_revoke_clear_stale_target_state():
    s = DesktopState()
    sub = DesktopStateSubscriber(
        s,
        scope={"app": {"pid": 7, "start_time": 1}, "window": {"instance": "w", "hwnd": 10, "lifecycle": 1}, "task_id": "t1"},
    )
    assert s.authorized and s.scope.window.key() == "w:10:1"
    sub.on_table(
        ElementTable(
            table="tbl-1",
            frame_seq=1,
            width=800,
            height=600,
            elements={1: {"role": "button", "name": "Save", "id": "save", "path": "form", "x": 10, "y": 20, "w": 30, "h": 12}},
        )
    )
    assert s.refs and s.refs[0].entity_id == "form|button#save"
    # Real target info arrives: a new window clears every old reference.
    sub.update_scope(window=WindowIdentity("w", 11, 1))
    assert s.scope.window.key() == "w:11:1"
    assert s.refs == [] and s.table_id is None and s.desktop_revision == 0
    # A table stamped for another window is refused, never matched.
    refused = s.ingest(
        {"table": "tbl-2", "window": "w:10:1", "frame_seq": 2, "elements": [{"role": "button", "name": "Save", "id": "save"}]},
        frame_seq=2,
        observed_at=2.0,
    )
    assert refused["status"] == "refused" and s.refs == []
    # Target lost / authorization withdrawn: revoked, all references gone.
    sub.on_table(
        ElementTable(table="tbl-2", frame_seq=2, width=800, height=600, elements={1: {"role": "button", "name": "OK", "id": "ok"}})
    )
    assert s.refs
    sub.update_scope()
    assert s.scope is None and s.refs == [] and s.task_revision == 0
    assert desktop_get_state(s) == {"status": "unavailable"}


def test_the_summary_carries_no_pixels_and_only_the_bounded_controls():
    s = bound()
    elements = [el(i, name=f"row {i}", id=f"r{i}") for i in range(1, 61)]
    s.ingest(table("t1", 1, elements), frame_seq=1, observed_at=1.0)
    summary = summary_for_model(s)
    assert summary["controls_total"] == 60 and len(summary["controls"]) == 40
    assert "jpeg" not in summary and "screenshot" not in summary
    assert summary["scope"] == {"app": "4242:1", "window": "app:100:1", "task_id": "t1", "task_revision": 0}
    state = desktop_get_state(s)
    assert state["status"] == "ok" and state["revision"] == 1
