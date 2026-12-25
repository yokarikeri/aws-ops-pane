"""Recording changes with a real git in a temporary directory (AUD-01 to AUD-13)."""

import json
import multiprocessing
from datetime import timedelta
from pathlib import Path

import pytest

from aws_ops_pane.audit.record import (
    ChangeStatus,
    OperationResult,
    dump_record,
    new_change_id,
    parse_record,
)
from aws_ops_pane.audit.recorder import ActiveChange, Recorder
from aws_ops_pane.audit.store import AuditStore, safe_name
from aws_ops_pane.core import timefmt
from aws_ops_pane.core.errors import AuditError, AuthExpiredError
from aws_ops_pane.core.model import ResourceKey
from tests.audit.helpers import ROLE, STARTED, THING, Cloud, change, git, recorder, registry

STATE = "state/123456789012/ap-northeast-1/t.thing/x-1.json"
CHANGE = "changes/2026/11/20261116T021500Z-7f3a"


@pytest.fixture
def cloud() -> Cloud:
    return Cloud()


@pytest.fixture
def base(tmp_path: Path) -> Path:
    """``tmp_path`` itself also holds the files of the shared fixtures."""
    directory = tmp_path / "base"
    directory.mkdir()
    return directory


def finish(active: ActiveChange, *results: OperationResult) -> None:
    for operation, result in zip(active.record.operations, results, strict=True):
        active.update(operation.model_copy(update={"result": result}))


def files(directory: Path, commit: str) -> set[str]:
    return set(git(directory, "show", "--name-only", "--format=", commit).splitlines())


def test_one_change_makes_two_commits(base: Path, cloud: Cloud) -> None:
    """AUD-02, AUD-03, AUD-04, AUD-05."""
    directory = base / "audit"
    active = recorder(directory, cloud).begin(change(), "spec: {}\n")
    assert files(directory, "HEAD") == {
        "README.md",
        ".gitignore",
        STATE,
        f"{CHANGE}/change.yaml",
        f"{CHANGE}/request.yaml",
        f"{CHANGE}/before/t.thing/x-1.json",
    }
    assert git(directory, "log", "-1", "--format=%s") == "pre(t.thing): update x-1 (web)"

    cloud.state[THING] = {"Size": 2}
    finish(active, OperationResult.SUCCESS)
    done = active.complete()
    assert done.status is ChangeStatus.SUCCESS and not done.warnings
    assert done.after is not None and done.after[THING].raw == {"Size": 2}

    assert git(directory, "rev-list", "--count", "HEAD") == "2"
    assert files(directory, "HEAD") == {
        STATE,
        f"{CHANGE}/change.yaml",
        f"{CHANGE}/after/t.thing/x-1.json",
    }
    message = git(directory, "log", "-1", "--format=%B")
    assert message.startswith("apply(t.thing): update x-1 (web) [success]\n\nChange-Id: 2026")
    assert "Operations: 1 (ec2:Set)" in message
    # The second commit shows this change and nothing else.
    diff = git(directory, "show", "--format=", "HEAD", "--", STATE).splitlines()
    changed = [line for line in diff if line[:1] in "+-" and line[:3] not in ("+++", "---")]
    assert changed == ['-    "Size": 1', '+    "Size": 2']
    assert git(directory, "status", "--porcelain") == ""

    record = parse_record((directory / CHANGE / "change.yaml").read_text(), "x")
    assert record.status is ChangeStatus.SUCCESS and record.after == "captured"
    assert record.operations[0].result is OperationResult.SUCCESS
    assert (directory / CHANGE / "request.yaml").read_text() == "spec: {}\n"
    assert directory.stat().st_mode & 0o077 == 0


def test_created_deleted_and_global_resources(base: Path, cloud: Cloud) -> None:
    created = ResourceKey("t.thing", "x-2")
    cloud.state[ROLE] = {"Path": "/"}
    active = recorder(base, cloud).begin(change(THING, created, ROLE), "")
    del cloud.state[THING]
    cloud.state[created] = {"Size": 5}
    finish(active, OperationResult.SUCCESS)
    active.complete()
    record = base / CHANGE
    assert not (record / "before/t.thing/x-2.json").exists()
    assert not (record / "after/t.thing/x-1.json").exists()
    assert not (base / STATE).exists()
    assert (record / "after/t.thing/x-2.json").exists()
    assert (base / "state/123456789012/global/t.role/admin.json").exists()
    assert git(base, "status", "--porcelain") == ""


@pytest.mark.parametrize(
    ("results", "status"),
    [
        ((OperationResult.SUCCESS, OperationResult.FAILED), ChangeStatus.PARTIAL),
        ((OperationResult.FAILED, OperationResult.NOT_RUN), ChangeStatus.FAILED),
    ],
)
def test_failures_are_recorded(
    base: Path, cloud: Cloud, results: tuple[OperationResult, ...], status: ChangeStatus
) -> None:  # AUD-06
    active = recorder(base, cloud).begin(change(apis=("A", "B")), "")
    cloud.state[THING] = {"Size": 7}
    finish(active, *results)
    assert active.complete().status is status
    assert git(base, "log", "-1", "--format=%s").endswith(f"[{status}]")
    assert json.loads((base / STATE).read_text())["properties"] == {"Size": 7}


def test_results_are_recorded_even_if_the_state_cannot_be_read(
    base: Path, cloud: Cloud
) -> None:  # AUD-06
    active = recorder(base, cloud).begin(change(), "")
    finish(active, OperationResult.SUCCESS)
    cloud.error = AuthExpiredError("token expired")
    done = active.complete()
    assert done.after is None and "token expired" in done.warnings[0]
    record = parse_record((base / CHANGE / "change.yaml").read_text(), "x")
    assert (record.status, record.after) == (ChangeStatus.SUCCESS, "unavailable")
    assert git(base, "status", "--porcelain") == ""


def test_existing_repository_and_foreign_files(base: Path, cloud: Cloud) -> None:
    """AUD-02, AUD-07: only our paths are committed, whatever is staged."""
    git(base, "init", "--quiet")
    (base / "mine.txt").write_text("staged by the user")
    git(base, "add", "mine.txt")
    directory = base / "records"
    active = recorder(directory, cloud).begin(change(), "")
    finish(active, OperationResult.SUCCESS)
    active.complete()
    assert not (directory / ".git").exists()
    committed = files(base, "HEAD") | files(base, "HEAD~1")
    assert committed and all(name.startswith("records/") for name in committed)
    assert git(base, "status", "--porcelain") == "A  mine.txt"


def test_failed_first_commit_stops_the_change_and_leaves_no_trace(
    base: Path, cloud: Cloud
) -> None:  # AUD-05
    active = recorder(base, cloud).begin(change(), "")
    finish(active, OperationResult.SUCCESS)
    active.complete()
    before = (base / STATE).read_text()

    cloud.state[THING] = {"Size": 3}
    (base / ".git/index.lock").touch()
    second = change(change_id="20261116T030000Z-0001")
    with pytest.raises(AuditError, match=r"index\.lock"):
        recorder(base, cloud).begin(second, "")
    (base / ".git/index.lock").unlink()
    assert (base / STATE).read_text() == before
    assert git(base, "status", "--porcelain") == ""
    assert recorder(base, cloud).interrupted() == []
    recorder(base, cloud).begin(second, "").complete()  # the lock was released


def test_ignored_directory_stops_the_change(base: Path, cloud: Cloud) -> None:
    git(base, "init", "--quiet")
    (base / ".gitignore").write_text("records/\n")
    with pytest.raises(AuditError, match="ignored"):
        recorder(base / "records", cloud).begin(change(), "")
    assert not (base / "records" / CHANGE).exists()


def test_failed_second_commit_is_retried(base: Path, cloud: Cloud) -> None:  # AUD-08
    active = recorder(base, cloud).begin(change(), "")
    finish(active, OperationResult.SUCCESS)
    cloud.state[THING] = {"Size": 2}
    (base / ".git/index.lock").touch()
    done = active.complete()
    assert done.status is ChangeStatus.SUCCESS and len(done.warnings) == 1
    (base / ".git/index.lock").unlink()

    assert recorder(base, cloud).interrupted() == []
    assert git(base, "log", "-1", "--format=%s").endswith("[success]")
    assert git(base, "status", "--porcelain") == ""


def crash(active: ActiveChange) -> None:
    """What the operating system does when the process dies."""
    assert active._lock is not None
    active._lock.release()


def test_interrupted_change_is_found_and_completed(base: Path, cloud: Cloud) -> None:
    """AUD-08: the known results stay; the call in flight is unknown."""
    active = recorder(base, cloud).begin(change(apis=("A", "B", "C")), "")
    finish(active, OperationResult.SUCCESS, OperationResult.RUNNING, OperationResult.NOT_RUN)
    assert recorder(base, cloud).interrupted() == []  # still running
    crash(active)
    cloud.state[THING] = {"Size": 9}

    again = recorder(base, cloud)
    (found,) = again.interrupted()
    with pytest.raises(AuditError, match="ap-northeast-1"):
        again.resume(found.change_id, account_id="123456789012", region="us-east-1")
    done = again.resume(found.change_id, account_id="123456789012", region="ap-northeast-1")
    assert done.status is ChangeStatus.INTERRUPTED
    record = again.store.read(found.change_id)
    assert [operation.result for operation in record.operations] == [
        OperationResult.SUCCESS,
        OperationResult.UNKNOWN,
        OperationResult.NOT_RUN,
    ]
    assert again.interrupted() == []
    assert git(base, "log", "-1", "--format=%s").endswith("[interrupted]")


def _try_to_begin(directory: Path, results: multiprocessing.Queue[str]) -> None:
    try:
        recorder(directory, Cloud()).begin(change(change_id="20261116T030000Z-0002"), "")
        results.put("began")
    except AuditError as exc:
        results.put(str(exc))


def test_second_process_cannot_write(base: Path, cloud: Cloud) -> None:  # AUD-09
    recorder_: Recorder = recorder(base, cloud)
    active = recorder_.begin(change(), "")
    context = multiprocessing.get_context("spawn")
    results = context.Queue()
    process = context.Process(target=_try_to_begin, args=(base, results))
    process.start()
    answer = results.get(timeout=20)
    process.join(timeout=20)
    active.complete()
    assert "Another instance" in answer


def test_commit_dates_follow_the_time_zone(base: Path, cloud: Cloud) -> None:  # AUD-10
    timefmt.set_timezone("Asia/Tokyo")
    active = recorder(base, cloud).begin(change(), "")
    dates = git(base, "log", "-1", "--format=%aI %cI").split()
    assert dates == ["2026-11-16T11:15:00+09:00"] * 2
    assert "Time: 2026-11-16 Mon 11:15 JST" in git(base, "log", "-1", "--format=%B")
    active.complete()
    assert "2026-11-16T02:15:00Z" in (base / CHANGE / "change.yaml").read_text()


def test_author_falls_back_only_without_an_identity(
    base: Path, cloud: Cloud, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
    active = recorder(base, cloud).begin(change(), "")
    author = "--format=%an <%ae>"
    assert git(base, "log", "-1", author) == "aws-ops-pane <aws-ops-pane@localhost>"
    git(base, "config", "user.name", "Alice")
    git(base, "config", "user.email", "alice@example.com")
    active.complete()
    assert git(base, "log", "-1", author) == "Alice <alice@example.com>"


def test_git_environment_of_a_hook_is_ignored(
    base: Path, cloud: Cloud, monkeypatch: pytest.MonkeyPatch
) -> None:
    other = base / "other"
    other.mkdir()
    git(other, "init", "--quiet")
    monkeypatch.setenv("GIT_DIR", str(other / ".git"))
    monkeypatch.setenv("GIT_INDEX_FILE", str(other / ".git/index"))
    recorder(base / "audit", cloud).begin(change(), "").complete()
    monkeypatch.delenv("GIT_DIR")
    monkeypatch.delenv("GIT_INDEX_FILE")
    assert git(base / "audit", "rev-list", "--count", "HEAD") == "2"
    assert git(other, "status", "--porcelain") == ""


def test_user_hooks_do_not_run(base: Path, cloud: Cloud) -> None:
    git(base, "init", "--quiet")
    for name in ("pre-commit", "commit-msg", "post-commit"):
        hook = base / ".git/hooks" / name
        hook.parent.mkdir(exist_ok=True)
        hook.write_text(f"#!/bin/sh\ntouch {base}/ran\nexit 1\n")
        hook.chmod(0o755)
    recorder(base, cloud).begin(change(), "").complete()
    assert not (base / "ran").exists()


def test_disabled_recorder_writes_nothing(base: Path, cloud: Cloud) -> None:  # AUD-13
    directory = base / "audit"
    quiet = recorder(directory, cloud, enabled=False)
    active = quiet.begin(change(), "")
    finish(active, OperationResult.SUCCESS)
    done = active.complete()
    assert done.status is ChangeStatus.SUCCESS and done.after is not None
    assert quiet.interrupted() == [] and not directory.exists()


def test_safe_names_never_collide() -> None:  # AUD-03
    assert safe_name("sg-0123456789abcdef0") == "sg-0123456789abcdef0"
    arn = "arn:aws:elasticloadbalancing:x:1:loadbalancer/app/web/50dc6c495c0c9188"
    assert safe_name(arn).startswith("arn_aws_elasticloadbalancing_x_1_loadbalancer_app_web_")
    names = {safe_name(name) for name in ("a+b", "a=b", "a_b", "..", ".", "a" * 300, "a" * 301)}
    assert len(names) == 7
    assert all("/" not in name and name[0] != "." and len(name) < 200 for name in names)


def test_record_round_trip() -> None:  # AUD-04
    record = change(apis=("A",))
    record.target_name = "日本語: yes"
    text = dump_record(record)
    assert text.startswith("schema: aws-ops-pane.change/v1\nchange_id: ")
    assert "account_id: '123456789012'" in text and "日本語" in text
    assert parse_record(text, "x") == record
    with pytest.raises(AuditError, match=r"change\.yaml"):
        parse_record("schema: other/v9", "change.yaml")


def test_change_ids_are_utc_and_unique() -> None:
    assert new_change_id(STARTED).startswith("20261116T021500Z-")
    assert len({new_change_id(STARTED) for _ in range(20)}) > 1


def test_nothing_is_sent_to_a_remote(base: Path, cloud: Cloud) -> None:  # AUD-11
    remote, audit = base / "remote.git", base / "audit"
    git(base, "init", "--quiet", "--bare", str(remote))
    git(base, "init", "--quiet", "--initial-branch=main", str(audit))
    git(audit, "remote", "add", "origin", str(remote))
    git(audit, "config", "branch.main.remote", "origin")
    git(audit, "config", "branch.main.merge", "refs/heads/main")
    git(audit, "config", "push.default", "current")
    active = recorder(audit, cloud).begin(change(), "spec: {}\n")
    finish(active, OperationResult.SUCCESS)
    active.complete()
    assert git(audit, "log", "--format=%s") and git(remote, "for-each-ref") == ""


def test_history_orders_changes_of_the_same_second(tmp_path: Path) -> None:  # AUD-14
    """The random end of the change ID must not decide."""
    store = AuditStore(tmp_path, registry())
    order = ["9999", "0000", "5555"]  # as they happened
    for index, suffix in enumerate(order):
        record = change(change_id=f"20261116T021500Z-{suffix}")
        record.started_at = STARTED + timedelta(milliseconds=index)
        path = store.change_dir(record.change_id) / "change.yaml"
        path.parent.mkdir(parents=True)
        path.write_text(dump_record(record), encoding="utf-8")
    for limit in (1, 2, 10):
        found = store.history(limit)
        assert [r.change_id[-4:] for r in found.records] == order[::-1][:limit]
        assert found.total == 3
