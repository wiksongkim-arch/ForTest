"""EIM 数据层的事务、状态机、去重与恢复回归测试。"""

from __future__ import annotations

import json
import os
import sqlite3
import zipfile
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from pathlib import Path
from threading import Barrier

import pytest

from backend.eim.models import (
    BuildState,
    CanonicalEvent,
    ConnectionState,
    DeliveryState,
    DesiredState,
    DestinationType,
    EIMConnection,
    EIMDSL,
    EIMDestination,
    EIMTask,
    EIMTaskVersion,
    EventType,
    MessageKind,
    ObservedState,
)
from backend.eim.repository import EIMRepository
from backend.eim.runtime.media import MediaManager
from backend.eim.runtime.dispatcher import OutboxDispatcher
from backend.eim.runtime.pipeline import EIMPipeline
from backend.eim.service import _csv_cell
from backend.eim.import_export import export_task, import_task


def _repository(tmp_path: Path) -> tuple[EIMRepository, EIMTask]:
    repository = EIMRepository(tmp_path / "eim.db")
    connection = repository.save_connection(
        EIMConnection(
            config_dir_ref="connections/demo",
            profile="default",
            account_name="测试账号",
            connection_state=ConnectionState.CONNECTED,
        )
    )
    destination = repository.save_destination(
        EIMDestination(
            connection_id=connection.connection_id,
            destination_type=DestinationType.DINGTALK_DOC,
            url="https://alidocs.dingtalk.com/i/nodes/demo",
        )
    )
    task = repository.create_task(
        EIMTask(
            name="客户群归档",
            connection_id=connection.connection_id,
            source_id="cid-demo",
            source_name="客户群",
            destination_id=destination.destination_id,
        )
    )
    return repository, task


def _event(connection_id: str, event_id: str = "event-1") -> CanonicalEvent:
    return CanonicalEvent(
        connection_id=connection_id,
        event_id=event_id,
        event_type=EventType.MESSAGE,
        message_id="message-1",
        conversation_id="cid-demo",
        sender_id="user-1",
        occurred_at="2026-09-01T00:00:00+00:00",
        message_kind=MessageKind.TEXT,
        text="hello",
    )


def _publish(repository: EIMRepository, task: EIMTask, content_hash: str) -> EIMTaskVersion:
    repository.transition_build(task.task_id, BuildState.BUILDING)
    repository.transition_build(task.task_id, BuildState.VALIDATING)
    version = EIMTaskVersion(
        task_id=task.task_id,
        manifest={"name": task.name},
        dsl={"schema_version": "eim-dsl/v1"},
        bundle_path=f"bundles/{content_hash}",
        content_hash=content_hash,
    )
    repository.publish_version(version, expected_draft_revision=task.draft_revision)
    return version


def test_repository_state_version_dedupe_and_recovery(tmp_path: Path) -> None:
    repository, task = _repository(tmp_path)

    with sqlite3.connect(repository.database_path) as database:
        assert database.execute("PRAGMA journal_mode").fetchone()[0] == "wal"
        assert database.execute("SELECT version FROM eim_schema_version").fetchone()[0] == 5

    with pytest.raises(ValueError, match="非法构建状态转换"):
        repository.transition_build(task.task_id, BuildState.READY)

    first = _publish(repository, task, "hash-1")
    edited = repository.update_task_draft(
        task.task_id,
        name="客户群归档 v2",
        event_types=[EventType.MESSAGE],
    )
    assert edited.event_types == [EventType.MESSAGE]
    repository.transition_build(task.task_id, BuildState.BUILDING)
    repository.transition_build(task.task_id, BuildState.VALIDATING)
    stale = EIMTaskVersion(
        task_id=task.task_id,
        manifest={},
        dsl={},
        bundle_path="bundles/stale",
        content_hash="hash-stale",
    )
    with pytest.raises(ValueError, match="草稿已被"):
        repository.publish_version(stale, expected_draft_revision=task.draft_revision)
    assert repository.get_task(task.task_id).active_version_id == first.version_id

    second = EIMTaskVersion(
        task_id=task.task_id,
        manifest={},
        dsl={},
        bundle_path="bundles/hash-2",
        content_hash="hash-2",
    )
    repository.publish_version(second, expected_draft_revision=edited.draft_revision)
    versions = repository.list_versions(task.task_id)
    assert [version.status for version in versions] == ["ready", "superseded"]

    event = _event(task.connection_id)
    assert repository.insert_event(task.task_id, event) is True
    assert repository.insert_event(task.task_id, event) is False
    assert repository.claim_events() == []
    repository.transition_observed(
        task.task_id,
        ObservedState.STARTING,
        desired=DesiredState.RUNNING,
    )
    repository.transition_observed(task.task_id, ObservedState.RUNNING)
    claimed_events = repository.claim_events()
    assert [item["event_id"] for item in claimed_events] == [event.event_id]
    assert repository.claim_events() == []
    delivery = repository.enqueue_delivery(
        task_id=task.task_id,
        version_id=second.version_id,
        event_id=event.event_id,
        destination_id=task.destination_id,
        action_name="append",
        payload={"text": event.text},
    )
    assert delivery == repository.enqueue_delivery(
        task_id=task.task_id,
        version_id=second.version_id,
        event_id=event.event_id,
        destination_id=task.destination_id,
        action_name="append",
        payload={"text": "不会覆盖第一次载荷"},
    )
    claimed_deliveries = repository.claim_due_deliveries()
    assert [item["delivery_id"] for item in claimed_deliveries] == [delivery]
    assert claimed_deliveries[0]["previous_state"] == "pending"
    assert repository.claim_due_deliveries() == []

    with pytest.raises(ValueError, match="必须先停止"):
        repository.update_task_draft(task.task_id, name="运行中不可编辑")

    # 重新打开仓储模拟应用崩溃后的启动恢复。
    recovered = EIMRepository(repository.database_path).get_task(task.task_id)
    assert recovered.observed_state is ObservedState.STOPPED_APP_EXIT
    assert recovered.desired_state is DesiredState.RUNNING


def test_copy_delete_retention_and_trust_boundaries(tmp_path: Path) -> None:
    repository, task = _repository(tmp_path)
    copied = repository.copy_task(task.task_id)
    assert copied.task_id != task.task_id
    assert copied.active_version_id is None
    assert copied.observed_state is ObservedState.STOPPED
    assert repository.list_versions(copied.task_id) == []

    deleted = repository.soft_delete_task(copied.task_id)
    assert deleted.deleted_at
    assert all(item.task_id != copied.task_id for item in repository.list_tasks())
    assert repository.restore_task(copied.task_id).deleted_at is None

    repository.append_log(task_id=task.task_id, stage="receive", result="ok")
    event = _event(task.connection_id, "old-event")
    event.received_at = "2026-01-01T00:00:00+00:00"
    repository.insert_event(task.task_id, event)
    repository.set_event_state(task.task_id, event.event_id, "completed")
    result = repository.cleanup_retention(
        logs_before="9999-01-01T00:00:00+00:00",
        completed_payloads_before="9999-01-01T00:00:00+00:00",
        failed_payloads_before="9999-01-01T00:00:00+00:00",
    )
    assert result == {
        "logs": 1,
        "completed_payloads": 1,
        "failed_payloads": 0,
        "expired_event_metadata": 1,
        "completed_delivery_payloads": 0,
        "expired_dead_letters": 0,
    }

    with pytest.raises(ValueError, match="HTTPS"):
        EIMDestination(
            connection_id=task.connection_id,
            destination_type=DestinationType.DINGTALK_DOC,
            url="http://unsafe.example",
        )
    with pytest.raises(ValueError, match="不允许导出"):
        repository.export_rows("sqlite_master")


def test_export_import_is_verified_rebound_and_secret_free(tmp_path: Path) -> None:
    repository, task = _repository(tmp_path)
    repository.add_sample(
        task.task_id,
        {
            "text": "普通链接 https://example.test/path，联系 13800138000",
            "email": "tester@example.test",
            "api_key": "sample-secret",
        },
        {"title": "保留"},
    )
    stored_sample = repository.list_samples(task.task_id)[0]
    assert "13800138000" not in str(stored_sample)
    assert "tester@example.test" not in str(stored_sample)
    archive = export_task(repository, task.task_id, tmp_path / "task.eim.zip", draft_dsl=EIMDSL())
    with zipfile.ZipFile(archive) as package:
        packed = b"\n".join(package.read(name) for name in package.namelist())
        manifest = json.loads(package.read("manifest.json"))
    assert b"sample-secret" not in packed
    assert task.connection_id.encode() not in packed
    assert task.destination_id.encode() not in packed
    assert b"https://example.test/path" not in packed
    assert "普通链接".encode("utf-8") not in packed
    assert "source_name" not in manifest["task"]

    imported, dsl = import_task(
        repository,
        archive,
        connection_id=task.connection_id,
        source_id="cid-rebound",
        source_name="重新绑定的群",
        destination_id=task.destination_id,
    )
    assert imported.task_id != task.task_id
    assert imported.source_id == "cid-rebound"
    assert imported.desired_state is DesiredState.STOPPED
    assert imported.observed_state is ObservedState.STOPPED
    assert imported.active_version_id is None
    assert dsl.schema_version == "eim-dsl/v1"

    unsafe = tmp_path / "unsafe.eim.zip"
    with zipfile.ZipFile(unsafe, "w") as package:
        package.writestr("../manifest.json", "{}")
    with pytest.raises(ValueError, match="文件清单"):
        import_task(
            repository,
            unsafe,
            connection_id=task.connection_id,
            source_id="cid-demo",
            source_name="客户群",
            destination_id=task.destination_id,
        )


def test_csv_export_cells_cannot_start_spreadsheet_formulas() -> None:
    assert _csv_cell("=WEBSERVICE(\"https://example.test\")").startswith("'=")
    assert _csv_cell("@SUM(1,2)").startswith("'@")
    assert _csv_cell("普通预览") == "普通预览"


def test_media_retention_distinguishes_completed_and_incomplete_delivery(tmp_path: Path) -> None:
    repository, task = _repository(tmp_path)
    version = _publish(repository, task, "media-retention")
    event = _event(task.connection_id, "media-event")
    assert repository.insert_event(task.task_id, event)
    assert repository.list_media_retention_events(task.task_id) == [
        {"event_id": "media-event", "has_incomplete_delivery": False}
    ]
    delivery_id = repository.enqueue_delivery(
        task_id=task.task_id,
        version_id=version.version_id,
        event_id=event.event_id,
        destination_id=task.destination_id,
        action_name="append",
        payload={"values": {"body": "message"}},
    )
    assert repository.list_media_retention_events(task.task_id)[0][
        "has_incomplete_delivery"
    ] is True
    repository.update_delivery(delivery_id, DeliveryState.COMPLETED)
    assert repository.list_media_retention_events(task.task_id)[0][
        "has_incomplete_delivery"
    ] is False
    repository.set_event_state(task.task_id, event.event_id, "completed")
    scrubbed = repository.cleanup_retention(
        logs_before="2000-01-01T00:00:00+00:00",
        completed_payloads_before="9999-01-01T00:00:00+00:00",
        failed_payloads_before="2000-01-01T00:00:00+00:00",
    )
    assert scrubbed["completed_payloads"] == 1
    assert scrubbed["expired_event_metadata"] == 0
    assert repository.insert_event(task.task_id, event) is False

    manager = MediaManager(tmp_path, runtime=None)
    event_root = manager._event_directory(task.task_id, event.event_id)
    event_root.mkdir(parents=True)
    old_media = event_root / "old.bin"
    old_media.write_bytes(b"media")
    old_timestamp = (datetime.now(UTC) - timedelta(days=2)).timestamp()
    old_media.touch()
    os.utime(old_media, (old_timestamp, old_timestamp))
    assert manager.cleanup_event(
        task.task_id,
        event.event_id,
        before=datetime.now(UTC) - timedelta(days=1),
    ) == 1

    failed_event = _event(task.connection_id, "failed-media-event")
    assert repository.insert_event(task.task_id, failed_event)
    failed_delivery = repository.enqueue_delivery(
        task_id=task.task_id,
        version_id=version.version_id,
        event_id=failed_event.event_id,
        destination_id=task.destination_id,
        action_name="append",
        payload={"values": {"body": "keep for retry"}},
    )
    repository.update_delivery(failed_delivery, DeliveryState.DEAD_LETTER)
    repository.cleanup_retention(
        logs_before="2000-01-01T00:00:00+00:00",
        completed_payloads_before="9999-01-01T00:00:00+00:00",
        failed_payloads_before="2000-01-01T00:00:00+00:00",
    )
    assert repository.list_dead_letters(task_id=task.task_id)
    result = repository.cleanup_retention(
        logs_before="9999-01-01T00:00:00+00:00",
        completed_payloads_before="9999-01-01T00:00:00+00:00",
        failed_payloads_before="9999-01-01T00:00:00+00:00",
    )
    assert result["failed_payloads"] == 1
    assert result["expired_dead_letters"] == 1
    assert repository.list_dead_letters(task_id=task.task_id) == []


def test_event_retry_is_delayed_bounded_and_manually_recoverable(tmp_path: Path) -> None:
    repository, task = _repository(tmp_path)
    repository.transition_observed(
        task.task_id,
        ObservedState.STARTING,
        desired=DesiredState.RUNNING,
    )
    repository.transition_observed(task.task_id, ObservedState.RUNNING)
    event = _event(task.connection_id, "retry-event")
    assert repository.insert_event(task.task_id, event)
    assert len(repository.claim_events()) == 1
    assert repository.schedule_event_retry(
        task.task_id,
        event.event_id,
        "api_key=must-not-leak",
    ) == "received"
    with sqlite3.connect(repository.database_path) as database:
        stored_error = database.execute(
            "SELECT last_error FROM eim_event_inbox WHERE event_id=?",
            (event.event_id,),
        ).fetchone()[0]
    assert "must-not-leak" not in stored_error
    assert repository.claim_events() == []

    for attempt in (2, 3):
        with sqlite3.connect(repository.database_path) as database:
            database.execute(
                "UPDATE eim_event_inbox SET next_retry_at='2000-01-01T00:00:00+00:00' WHERE event_id=?",
                (event.event_id,),
            )
        assert len(repository.claim_events()) == 1
        state = repository.schedule_event_retry(task.task_id, event.event_id, "暂时失败")
        assert state == ("dead_letter" if attempt == 3 else "received")

    dead = repository.list_dead_events(task_id=task.task_id)
    assert len(dead) == 1
    assert "must-not-leak" not in str(dead)
    assert repository.retry_dead_event(dead[0]["inbox_id"])
    assert len(repository.claim_events()) == 1


def test_same_platform_event_fans_out_once_per_task(tmp_path: Path) -> None:
    repository, first = _repository(tmp_path)
    second = repository.copy_task(first.task_id)
    event = _event(first.connection_id, "shared-event")

    assert repository.insert_event(first.task_id, event)
    assert repository.insert_event(second.task_id, event)
    assert not repository.insert_event(first.task_id, event)


def test_stop_race_returns_claimed_event_and_delivery_to_their_queues(tmp_path: Path) -> None:
    repository, task = _repository(tmp_path)
    version = _publish(repository, task, "stop-fence")
    repository.transition_observed(
        task.task_id,
        ObservedState.STARTING,
        desired=DesiredState.RUNNING,
    )
    repository.transition_observed(task.task_id, ObservedState.RUNNING)
    event = _event(task.connection_id, "stop-race")
    assert repository.insert_event(task.task_id, event)
    claimed_event = repository.claim_events()[0]
    delivery_id = repository.enqueue_delivery(
        task_id=task.task_id,
        version_id=version.version_id,
        event_id=event.event_id,
        destination_id=task.destination_id,
        action_name="append",
        payload={"values": {"body": "待归档"}},
    )
    claimed_delivery = repository.claim_due_deliveries()[0]

    repository.transition_observed(
        task.task_id,
        ObservedState.STOPPING,
        desired=DesiredState.STOPPED,
    )
    repository.transition_observed(task.task_id, ObservedState.STOPPED)
    EIMPipeline(repository, object(), media_manager=object()).process_claimed(claimed_event)
    OutboxDispatcher(repository, object())._deliver(claimed_delivery)

    with repository._connect() as database:
        assert database.execute(
            "SELECT processing_state FROM eim_event_inbox WHERE event_id=?",
            (event.event_id,),
        ).fetchone()[0] == "received"
        assert database.execute(
            "SELECT state FROM eim_delivery_outbox WHERE delivery_id=?",
            (delivery_id,),
        ).fetchone()[0] == "pending"
    assert repository.claim_events() == []
    assert repository.claim_due_deliveries() == []


def test_v5_upgrade_indexes_only_today_and_preserves_existing_rows(tmp_path, monkeypatch) -> None:
    # 在 UTC 午夜两侧创建历史、成功、失败和仅排队任务，覆盖原来的全部统计口径。
    repo, first = _repository(tmp_path)
    second = repo.copy_task(first.task_id)
    first_version = _publish(repo, first, "first")
    second_version = _publish(repo, second, "second")

    def insert(task, version, event_id, timestamp, state):
        monkeypatch.setattr("backend.eim.repository.utc_now", lambda: timestamp)
        event = _event(task.connection_id, event_id)
        event.received_at = timestamp
        assert repo.insert_event(task.task_id, event)
        delivery = repo.enqueue_delivery(
            task_id=task.task_id, version_id=version.version_id, event_id=event_id,
            destination_id=task.destination_id, action_name="append", payload={},
        )
        repo.update_delivery(delivery, state)

    today = "2026-01-02T00:00:00.000+00:00"
    insert(first, first_version, "old", "2026-01-01T23:59:59.999+00:00", DeliveryState.COMPLETED)
    insert(first, first_version, "ok", today, DeliveryState.COMPLETED)
    insert(first, first_version, "error", today, DeliveryState.DEAD_LETTER)
    insert(second, second_version, "pending", today, DeliveryState.PENDING)
    # 还原普通版 v5 的索引集合，模拟已有数据的首次启动。
    with repo._connect() as db:
        db.executescript('''
            DROP INDEX idx_eim_inbox_received;
            DROP INDEX idx_eim_outbox_daily;
            DROP INDEX idx_eim_inbox_event;
            DROP INDEX idx_eim_outbox_event;
            DROP INDEX idx_eim_logs_task_id;
            DROP INDEX idx_eim_samples_task_time;
        ''')
    repo.close()
    upgraded = EIMRepository(repo.database_path)
    queries = []
    with upgraded._connect() as db:
        db.set_trace_callback(queries.append)
    assert upgraded.count_overview() == {
        "running": 0, "stopped": 2, "degraded": 0,
        "received_today": 3, "archived_today": 1, "failed_today": 1,
    }
    assert upgraded.task_counts_today() == {
        first.task_id: {"archived_today": 1, "failed_today": 1},
        second.task_id: {"archived_today": 0, "failed_today": 0},
    }
    with upgraded._connect() as db:
        db.set_trace_callback(None)
        assert db.execute("SELECT version FROM eim_schema_version").fetchone()[0] == 5
        assert db.execute("SELECT COUNT(*) FROM eim_event_inbox").fetchone()[0] == 4
        assert db.execute("SELECT COUNT(*) FROM eim_delivery_outbox").fetchone()[0] == 4
        for table, order in (("eim_logs", "log_id DESC"), ("eim_samples", "created_at")):
            # 旧库首次启动后，任务详情不再对全部历史记录建临时排序表。
            plan = db.execute(
                f"EXPLAIN QUERY PLAN SELECT * FROM {table} WHERE task_id=? ORDER BY {order} LIMIT 200",
                (first.task_id,),
            ).fetchall()
            assert not any("TEMP B-TREE" in row["detail"] for row in plan)
            assert any("SEARCH" in row["detail"] for row in plan)
        # 固定执行计划的关键属性，避免机器负载引起耗时断言抖动。
        metrics = [sql for sql in queries if "eim_delivery_outbox" in sql or "eim_event_inbox" in sql]
        assert len(metrics) == 3
        for sql in metrics:
            plan = [row["detail"] for row in db.execute("EXPLAIN QUERY PLAN " + sql)]
            assert any("SEARCH" in step and "COVERING INDEX" in step for step in plan), plan
    upgraded.close()


def test_failed_edit_rolls_back_after_nested_lookup_and_releases_write_lock(
    tmp_path, monkeypatch,
) -> None:
    repo, task = _repository(tmp_path)

    def fail_audit(connection, **_):
        assert connection.in_transaction
        assert repo._required_task(connection, task.task_id).name == "未提交"
        assert repo.get_task(task.task_id).name == task.name
        raise RuntimeError("模拟写入审计失败")

    with monkeypatch.context() as scope:
        scope.setattr(repo, "_append_audit_row", fail_audit)
        with pytest.raises(RuntimeError, match="审计失败"):
            repo.update_task_draft(task.task_id, name="未提交", destination_id=task.destination_id)
    assert repo.get_task(task.task_id) == task
    assert repo.update_task_draft(task.task_id, name="已提交").draft_revision == 2
    repo.close()


def test_parallel_leases_and_claims_are_exclusive(tmp_path) -> None:
    repo, task = _repository(tmp_path)
    repo.transition_observed(task.task_id, ObservedState.STARTING, desired=DesiredState.RUNNING)
    repo.transition_observed(task.task_id, ObservedState.RUNNING)
    barrier = Barrier(6, timeout=20)
    event = _event(task.connection_id)

    def work(_):
        # 所有线程同时持有连接，随后争抢插入和领取同一事件。
        with repo._connect() as db:
            barrier.wait()
            assert db.execute("PRAGMA foreign_keys").fetchone()[0] == 1
            assert db.execute("PRAGMA busy_timeout").fetchone()[0] == 15000
        inserted = repo.insert_event(task.task_id, event)
        return id(db), inserted, len(repo.claim_events())

    with ThreadPoolExecutor(max_workers=6) as workers:
        results = list(workers.map(work, range(6)))
    assert len({item[0] for item in results}) == 6
    assert sum(item[1] for item in results) == sum(item[2] for item in results) == 1
    assert len(repo._idle) <= 4
    repo.close()


def test_event_write_batch_is_atomic_and_reusable_after_failure(tmp_path: Path) -> None:
    repo, task = _repository(tmp_path)
    event = _event(task.connection_id)
    # 模拟入箱、状态和日志之间失败；并行读者必须看到此前已提交的快照。
    with pytest.raises(RuntimeError, match="中断"), repo.write_batch():
        assert repo.insert_event(task.task_id, event)
        repo.touch_task(task.task_id, event.occurred_at)
        repo.append_log(task_id=task.task_id, stage="receive", result="received")
        with ThreadPoolExecutor(max_workers=1) as worker:
            assert worker.submit(repo.get_task, task.task_id).result(timeout=5) == task
        raise RuntimeError("写入中断")
    assert not repo.list_logs(task_id=task.task_id)
    assert repo.get_task(task.task_id) == task
    with repo.write_batch():
        assert repo.insert_event(task.task_id, event)
        repo.touch_task(task.task_id, event.occurred_at)
    assert repo.get_task(task.task_id).last_activity_at == event.occurred_at
    repo.close()


def test_failed_bulk_sample_rolls_back_new_destination_task_and_audit(tmp_path: Path) -> None:
    repo, task = _repository(tmp_path)
    target = repo.get_destination(task.destination_id).model_copy(update={"destination_id": "new-target"})
    imported = EIMTask(
        name="导入任务", connection_id=task.connection_id, destination_id=target.destination_id,
        source_id=task.source_id, source_name=task.source_name,
    )
    # 第二行模拟数据库拒绝写入，首行、目标及任务也不能残留。
    with repo._connect() as db:
        db.execute(
            """CREATE TRIGGER fail_sample BEFORE INSERT ON eim_samples WHEN NEW.source='bad'
               BEGIN SELECT RAISE(ABORT,'bad sample'); END"""
        )
    samples = [{"input": {}, "expected": {}, "source": label} for label in ("ok", "bad")]
    with pytest.raises(sqlite3.IntegrityError, match="bad sample"):
        repo.create_task(imported, destination=target, samples=samples)
    assert repo.get_destination(target.destination_id) is None
    assert repo.list_tasks() == [task]
    assert not repo.list_samples(imported.task_id)
    assert len(list(repo.export_rows("eim_audit_log"))) == 1
    repo.close()


def test_claim_decode_failure_restores_whole_batch(tmp_path: Path) -> None:
    repo, task = _repository(tmp_path)
    repo.transition_observed(task.task_id, ObservedState.STARTING, desired=DesiredState.RUNNING)
    for key in ("first", "last"):
        assert repo.insert_event(task.task_id, _event(task.connection_id, key))
    repo._write("UPDATE eim_event_inbox SET payload_json=? WHERE event_id='last'", ("{",))
    with pytest.raises(json.JSONDecodeError):
        repo.claim_events()
    rows = repo._rows("SELECT processing_state FROM eim_event_inbox")
    assert [row[0] for row in rows] == ["received", "received"]
    repo.close()


def test_noncontiguous_claim_leaves_deferred_and_stopped_tasks_untouched(tmp_path: Path) -> None:
    repo, task = _repository(tmp_path)
    stopped = repo.copy_task(task.task_id)
    repo.transition_observed(task.task_id, ObservedState.STARTING, desired=DesiredState.RUNNING)
    # 领取范围中间的事件仍不能处理，主键范围优化不得越过暂停任务和重试门禁。
    for item, key in ((task, "first"), (stopped, "stopped"), (task, "deferred"), (task, "last")):
        assert repo.insert_event(item.task_id, _event(item.connection_id, key))
    repo._write(
        "UPDATE eim_event_inbox SET next_retry_at=? WHERE event_id='deferred'",
        ("2999-01-01T00:00:00+00:00",),
    )
    assert [item["event_id"] for item in repo.claim_events()] == ["first", "last"]
    rows = repo._rows("SELECT event_id FROM eim_event_inbox WHERE processing_state='received'")
    assert {row[0] for row in rows} == {"stopped", "deferred"}
    repo.close()
