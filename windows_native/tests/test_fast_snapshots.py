"""Fast 轮询快照、跨实例读改写与异常恢复回归。"""

from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace

import pytest

from windows_native.jenkins.runner import DeploymentTaskRunner
from windows_native.jenkins.tasks import DeploymentTaskRepository
from windows_native.task_manager import TaskManager


def _create(repo):
    choices = [{"environment": "local", "project_full_name": "demo", "branch": "sample"}]
    return repo.create("sample", choices, start_immediately=False)


def test_concurrent_updates_and_external_replacement(tmp_path):
    repos = [DeploymentTaskRepository(tmp_path) for _ in range(2)]
    with ThreadPoolExecutor(max_workers=2) as pool:
        ids = {row["task_id"] for row in pool.map(_create, repos)}
    assert len(ids) == 2
    first, second = repos
    assert {row["task_id"] for row in first.summaries()} == ids
    second.trash(ids.pop())
    assert len(first.summaries()) == 1
    second._store.clear()
    assert first.summaries() == []
    new = _create(second)
    assert first.list() == [new]


def test_published_task_is_isolated_from_callers(tmp_path, monkeypatch):
    repo = DeploymentTaskRepository(tmp_path)
    key = _create(repo)["task_id"]
    draft = repo.get(key)
    draft["iteration_name"] = "edited"
    result = repo.update(key, lambda _: draft)
    draft["items"].clear()
    result["items"].clear()
    repo.summaries()[0]["schedule"]["enabled"] = True
    live = repo.get(key, runtime_only=True)
    assert "execution_runs" not in live and "logs" not in live
    live["items"].clear()
    assert repo.get(key)["items"]
    assert not repo.get(key)["schedule"].get("enabled")

    def denied(*args):
        raise PermissionError

    monkeypatch.setattr(repo._store, "write", denied)
    with pytest.raises(PermissionError):
        repo.trash(key)
    assert repo.list() == DeploymentTaskRepository(tmp_path).list()
    assert not repo.get(key)["trashed"]


@pytest.mark.parametrize("content", ["{", "[]", "{}", '{"tasks":[1]}', '{"tasks":{}}'])
def test_unreadable_history_cannot_be_overwritten(tmp_path, content):
    repo = DeploymentTaskRepository(tmp_path)
    _create(repo)
    repo._store.path.write_text(content, encoding="utf-8")
    assert not repo.summaries()
    with pytest.raises(ValueError):
        _create(repo)
    assert repo._store.path.read_text(encoding="utf-8") == content


def test_legacy_summary_and_inactive_task_are_safe(tmp_path, monkeypatch):
    repo = DeploymentTaskRepository(tmp_path)
    old = _create(repo)
    old.pop("total_steps")
    repo._store.write({"schema_version": 2, "tasks": [old]})
    assert repo.summaries()[0]["total_steps"] == 1
    runner = DeploymentTaskRunner(repo, lambda: pytest.fail("不得提交未启动的任务"))
    runner._execute(old["task_id"])
    repo.update(old["task_id"], lambda row: dict(row, status="queued"))
    assert runner._next_task()["task_id"] == old["task_id"]
    with monkeypatch.context() as patch:
        patch.setattr(repo, "_file_stamp", lambda: (_ for _ in ()).throw(PermissionError()))
        assert runner._next_task() is None
    repo.update(old["task_id"], lambda row: dict(row, status="stopped"))
    runner._execute(old["task_id"])


def test_unchanged_generation_snapshot_skips_log_merge_and_write(tmp_path, monkeypatch):
    key = "20261214120000"
    TaskManager(object(), tmp_path)._repository.save([dict(task_id=key, status="completed")])
    manager = TaskManager(object(), tmp_path)
    manager._run_tokens[key] = "current"
    state = {"status": "running", "logs": ["one", "two"], "result": {"value": [1]}}
    manager._apply_backend_snapshot(key, "current", state)
    summary = manager.list_task_summaries()[0]
    assert not {"logs", "log_entries", "result"} & summary.keys()
    summary["name"] = "edited"
    manager.get_task(key)["result"]["value"].clear()
    assert manager.get_task(key)["result"] == state["result"]
    assert manager.get_task(key)["name"] != "edited"
    with monkeypatch.context() as patch:
        patch.setattr(manager, "_merge_log_entries", lambda *a: pytest.fail("重复合并日志"))
        patch.setattr(manager, "_persist_locked", lambda: pytest.fail("重复写入"))
        manager._apply_backend_snapshot(key, "current", state)
        manager._apply_backend_snapshot(key, "expired", {"status": "failed"})
    state["logs"].append("three")
    manager._apply_backend_snapshot(key, "current", state)
    assert [row["message"] for row in manager.get_task(key)["log_entries"]] == state["logs"]


@pytest.mark.parametrize("interruption", ["stop", "shutdown", "lost_reply"])
def test_interrupted_submission_is_never_replayed(tmp_path, interruption):
    repo = DeploymentTaskRepository(tmp_path)
    key = _create(repo)["task_id"]
    repo.update(key, lambda row: dict(row, status="queued"))
    runner = DeploymentTaskRunner(repo, lambda: client)
    task = repo.update(key, runner._mark_running)

    def project_details(name):
        if interruption == "stop":
            repo.update(key, lambda row: dict(row, status="stopping", stop_requested=True))
        elif interruption == "shutdown":
            runner.stop()
        return SimpleNamespace(environments=["local"], target_branches=["sample"])

    client = SimpleNamespace(
        project_details=project_details,
        trigger_build=lambda *a, **kw: pytest.fail("不允许重复提交或在停止后提交"),
    )
    if interruption == "lost_reply":
        assert runner._reserve_submission(key, 0, task["items"][0])
        runner = DeploymentTaskRunner(DeploymentTaskRepository(tmp_path), lambda: client)
    runner._execute(key)
    if interruption == "stop":
        # 下一次调度收尾已停止的项目，不触发新的远端构建。
        runner._execute(key)
    result = repo.get(key)
    assert result["status"] == {"stop": "stopped", "shutdown": "running", "lost_reply": "failed"}[interruption]
    if interruption == "lost_reply":
        assert "Jenkins" in result["items"][0]["error"]


def test_interrupted_iteration_does_not_start_monitoring(tmp_path, monkeypatch):
    repo = DeploymentTaskRepository(tmp_path)
    key = _create(repo)["task_id"]
    repo.update(key, lambda row: dict(row, status="queued"))
    runner = DeploymentTaskRunner(repo, object)
    repo.update(key, runner._mark_running)
    with monkeypatch.context() as patch:
        patch.setattr(repo, "get", lambda *a, **kw: None)
        assert not runner._submit_pending_items(key, object())
    assert not repo.get(key)["submission_finished"]
    assert runner._next_task()["task_id"] == key


def test_old_worker_cannot_remove_retried_backend_id(tmp_path):
    key = "20261214120000"

    def delayed_status(_backend_id):
        # 用同步回调固定交错点，模拟旧轮询请求还未返回时新任务已经启动。
        manager._run_tokens[key] = "new"
        manager._backend_task_ids[key] = "new-backend"
        return {"status": "completed"}

    service = SimpleNamespace(start_generation=lambda url: "old-backend", task_status=delayed_status)
    manager = TaskManager(service, tmp_path)
    manager._run_tokens[key] = "old"
    manager._run_task(key, "old", "link", "https://example.invalid/")
    assert manager._backend_task_ids[key] == "new-backend"
    assert manager._run_tokens[key] == "new"
