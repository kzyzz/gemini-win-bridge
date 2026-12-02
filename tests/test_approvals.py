import re

from gwb.security.approvals import Approvals


def test_create_returns_hex_id_and_lists_as_pending():
    store = Approvals()
    approval = store.create("sess-1", "rm -rf x", "needs a wipe")
    assert re.fullmatch(r"[0-9a-f]{12}", approval.id)
    assert approval in store.pending()


def test_approve_then_consume_is_one_time():
    store = Approvals()
    approval = store.create("sess-1", "rm -rf x", "needs a wipe")
    assert store.approve(approval.id) is approval
    assert approval.approved
    assert store.consume("rm -rf x") is approval
    assert store.consume("rm -rf x") is None


def test_consume_requires_exact_command_string():
    store = Approvals()
    approval = store.create("sess-1", "rm -rf x", "needs a wipe")
    store.approve(approval.id)
    assert store.consume("rm -rf x ") is None


def test_unapproved_not_consumed_and_deny_removes():
    store = Approvals()
    approval = store.create("sess-1", "rm -rf x", "needs a wipe")
    assert store.consume("rm -rf x") is None
    assert store.deny(approval.id) is True
    assert store.pending() == []


def test_expired_items_are_purged():
    store = Approvals()
    store.create("sess-1", "rm -rf x", "needs a wipe", now=0)
    assert store.pending(now=301) == []
    assert store.consume("rm -rf x", now=301) is None


def test_max_pending_evicts_oldest():
    store = Approvals(max_pending=3)
    oldest = store.create("sess-1", "c1", "r1")
    store.create("sess-1", "c2", "r2")
    store.create("sess-1", "c3", "r3")
    store.create("sess-1", "c4", "r4")
    pending = store.pending()
    assert len(pending) == 3
    assert all(a.id != oldest.id for a in pending)
