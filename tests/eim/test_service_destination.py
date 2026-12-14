"""EIM 目标结构刷新与幂等字段绑定回归。"""

from __future__ import annotations

import hashlib
import json
import sqlite3
import zipfile
from types import SimpleNamespace

import pytest

from backend.eim.models import (
    ConnectionState,
    DestinationType,
    EIMConnection,
    EIMDSL,
    EIMDestination,
    EIMTask,
)
from backend.eim.repository import EIMRepository
from backend.eim.service import EIMApplicationService


def _service(tmp_path) -> tuple[EIMApplicationService, EIMTask]:
    service = EIMApplicationService.__new__(EIMApplicationService)
    service.repository = EIMRepository(tmp_path / "eim.db")
    service.runtime = SimpleNamespace()
    connection = service.repository.save_connection(
        EIMConnection(
            config_dir_ref="isolated",
            profile="corp:user",
            connection_state=ConnectionState.CONNECTED,
        )
    )
    destination = service.repository.save_destination(
        EIMDestination(
            connection_id=connection.connection_id,
            destination_type=DestinationType.DINGTALK_AITABLE,
            url="https://alidocs.dingtalk.com/i/nodes/example",
            stable_ids={"base_id": "base-1", "table_id": "table-1"},
            schema_snapshot={
                "writable_fields": [
                    {"fieldId": "field-body", "fieldName": "消息内容", "type": "text"}
                ]
            },
        )
    )
    task = service.repository.create_task(
        EIMTask(
            name="目标结构测试",
            connection_id=connection.connection_id,
            source_id="cid-test",
            source_name="测试群",
            destination_id=destination.destination_id,
        )
    )
    service.builder = SimpleNamespace(
        load_draft=lambda _task_id: EIMDSL(
            mappings={"field-body": "message.text"},
            destination_action="upsert",
        )
    )
    return service, task


def test_refresh_destination_updates_schema_without_changing_binding(
    tmp_path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    service, task = _service(tmp_path)
    inspected = {
        "fields": [
            {"fieldId": "field-body", "fieldName": "消息内容", "type": "text"},
            {"fieldId": "field-event", "fieldName": "EIM 事件 ID", "type": "text"},
        ],
        "writable_fields": [
            {"fieldId": "field-body", "fieldName": "消息内容", "type": "text"},
            {"fieldId": "field-event", "fieldName": "EIM 事件 ID", "type": "text"},
        ],
    }
    monkeypatch.setattr(
        "backend.eim.service.destination_adapter",
        lambda *_args: SimpleNamespace(inspect_schema=lambda: inspected),
    )

    detail = service.refresh_destination(task.task_id)

    assert detail["destination"]["schema_snapshot"] == inspected
    assert detail["destination"]["stable_ids"] == {
        "base_id": "base-1",
        "table_id": "table-1",
    }


def test_event_id_binding_rejects_a_business_field_already_in_mapping(tmp_path) -> None:
    service, task = _service(tmp_path)

    with pytest.raises(ValueError, match="专用文本字段"):
        service.configure_destination(
            task.task_id,
            {"event_key_field_id": "field-body"},
        )


def _import_target(tmp_path, fields, *, base="other-base", table="other-table"):
    """用本地新库和只读 DWS 响应模拟另一台设备，真实调用服务、解析器与仓储。"""

    service, task = _service(tmp_path)
    group = {"id": "new-group", "name": "新群"}
    service.connector = SimpleNamespace(list_groups=lambda _connection_id: [group])
    drafts = {}
    service.builder = SimpleNamespace(load_draft=drafts.__getitem__, save_draft=drafts.__setitem__)

    def run_json(args, **_kwargs):
        if args[:2] == ["aitable", "+url-resolve"]:
            return {"baseId": base, "tableId": table}
        assert args[:3] == ["aitable", "table", "get"]
        return {"tables": [{"tableId": table, "fields": fields}]}

    service.runtime = SimpleNamespace(config_dir=lambda _: tmp_path, run_json=run_json)
    return service, {
        "connection_id": task.connection_id,
        "source_id": group["id"],
        "source_name": group["name"],
        "destination_url": "https://alidocs.dingtalk.com/i/nodes/rebound",
    }


def _bound_archive(tmp_path):
    service, task = _service(tmp_path / "old")
    destination = service.repository.get_destination(task.destination_id)
    destination.stable_ids["event_key_field_id"] = "private-key-field"
    destination.schema_snapshot["writable_fields"].append(
        {"fieldId": "private-key-field", "fieldName": "自定义流水号", "type": "text"}
    )
    service.repository.save_destination(destination)
    # 模拟旧版默认的冗余映射，导出时应一并移除样例中的同一键，保留原始草稿。
    draft = service.builder.load_draft(task.task_id)
    draft.mappings["private-key-field"] = "event.id"
    service.builder.load_draft = lambda _: draft
    service.repository.add_sample(
        task.task_id, {"text": "示例正文"}, {"private-key-field": "event-1", "field-body": "示例正文"},
    )
    path = service.export_task(task.task_id, str(tmp_path / "task.eim.zip"))
    assert draft.mappings["private-key-field"] == "event.id"
    assert "private-key-field" in service.repository.list_samples(task.task_id)[0]["expected"]
    with zipfile.ZipFile(path) as archive:
        manifest = json.loads(archive.read("manifest.json"))
        assert manifest["format"] == "fortest-eim/v1"
        assert set(manifest["event_key_hint"]) == {"field_sha256", "name_sha256"}
        packed = b"\n".join(archive.read(name) for name in archive.namelist())
        for value in [
            destination.url, task.source_id, task.connection_id, task.destination_id,
            *destination.stable_ids.values(), "自定义流水号",
        ]:
            assert value.encode() not in packed
    return path


@pytest.mark.parametrize(
    ("base", "table", "field_id", "name"),
    [
        ("base-1", "table-1", "private-key-field", "原列已重命名"),
        ("other-base", "other-table", "fresh-key", "自定义　流水号"),
    ],
)
def test_import_restores_custom_binding_from_the_rebound_schema(
    tmp_path, base, table, field_id, name,
) -> None:
    archive = _bound_archive(tmp_path)
    target, params = _import_target(
        tmp_path / "new",
        [
            {"fieldId": "field-body", "fieldName": "正文", "type": "text"},
            {"fieldId": "decoy", "fieldName": "EIM 事件 ID", "type": "text"},
            {"field_id": field_id, "field_name": name, "fieldType": "string"},
        ],
        base=base,
        table=table,
    )
    detail = target.import_task(archive, **params)
    assert detail["destination"]["stable_ids"] == {
        "base_id": base, "table_id": table, "event_key_field_id": field_id,
    }
    assert detail["task"]["observed_state"] == "stopped"
    assert detail["task"]["source_id"] == "new-group"
    assert detail["dsl"]["mappings"] == {"field-body": "message.text"}
    assert detail["samples"][0]["expected"] == {"field-body": "<redacted>"}


@pytest.mark.parametrize(
    "name", ["EIM 事件 ID", "Ｅｉｍ　事件 ｉＤ", "ForTest 事件 id", "EIM Event ID", "_eim_event_id"],
)
def test_legacy_archive_and_new_task_recognize_event_key_aliases(tmp_path, name) -> None:
    old, task = _service(tmp_path / "old")
    archive = old.export_task(task.task_id, str(tmp_path / "legacy.eim.zip"))
    with zipfile.ZipFile(archive) as package:
        assert "event_key_hint" not in json.loads(package.read("manifest.json"))
    target, params = _import_target(
        tmp_path / "new",
        [
            {"field_id": "key", "field_name": name, "fieldType": 1},
            {"fieldId": "field-body", "fieldName": "正文", "type": "text"},
        ],
    )
    imported = target.import_task(archive, **params)
    created = target.create_task(name="创建任务", **params)
    for detail in (imported, created):
        assert detail["destination"]["stable_ids"]["event_key_field_id"] == "key"
        assert detail["dsl"]["mappings"] == {"field-body": "message.text"}


@pytest.mark.parametrize(
    "fields",
    [
        [{"fieldId": "wrong", "fieldName": "自定义流水号", "type": "number"}],
        [{"fieldId": "locked", "fieldName": "自定义流水号", "type": "text", "readOnly": True}],
        [{"fieldId": "field-body", "fieldName": "自定义流水号", "type": "text"}],
        [{"fieldId": "private-key-field", "fieldName": "其他业务列", "type": "text"}],
        [{"fieldId": "other", "fieldName": "EIM 事件 ID", "type": "text"}],
        [
            {"fieldId": "first", "fieldName": "自定义流水号", "type": "text"},
            {"fieldId": "second", "fieldName": "自定义 流水号", "type": "text"},
        ],
    ],
)
def test_invalid_or_ambiguous_hint_never_guesses_a_business_field(tmp_path, fields) -> None:
    target, params = _import_target(tmp_path / "new", fields)
    imported = target.import_task(_bound_archive(tmp_path), **params)
    assert "event_key_field_id" not in imported["destination"]["stable_ids"]
    assert imported["dsl"]["mappings"] == {"field-body": "message.text"}


def test_import_respects_existing_binding_and_isolates_later_edits(tmp_path) -> None:
    fields = [
        {"fieldId": "existing", "fieldName": "本地指定", "type": "text"},
        {"fieldId": "custom", "fieldName": "自定义流水号", "type": "text"},
    ]
    target, params = _import_target(tmp_path / "new", fields, base="base-1", table="table-1")
    original = target.repository.get_destination(target.repository.list_tasks()[0].destination_id)
    original.stable_ids["event_key_field_id"] = "existing"
    target.repository.save_destination(original)
    imported = target.import_task(
        _bound_archive(tmp_path), destination_id=original.destination_id, **params,
    )
    assert imported["destination"]["destination_id"] != original.destination_id
    assert imported["destination"]["stable_ids"]["event_key_field_id"] == "existing"
    target.configure_destination(imported["task"]["task_id"], {"event_key_field_id": "custom"})
    assert target.repository.get_destination(original.destination_id) == original


def test_import_rejects_malformed_binding_even_with_recomputed_digest(tmp_path) -> None:
    path = _bound_archive(tmp_path)
    with zipfile.ZipFile(path) as archive:
        raw = {name: archive.read(name) for name in archive.namelist()}
    manifest = json.loads(raw["manifest.json"])
    manifest["event_key_hint"] = {"field_sha256": "not-a-digest"}
    raw["manifest.json"] = json.dumps(manifest).encode()
    hashes = json.loads(raw["hashes.json"])
    hashes["manifest.json"] = "sha256:" + hashlib.sha256(raw["manifest.json"]).hexdigest()
    raw["hashes.json"] = json.dumps(hashes).encode()
    with zipfile.ZipFile(path, "w") as archive:
        for name, data in raw.items():
            archive.writestr(name, data)
    target, params = _import_target(tmp_path / "new", [])
    before = target.repository.list_tasks()
    with pytest.raises(ValueError, match="manifest.json"):
        target.import_task(path, **params)
    assert target.repository.list_tasks() == before


def test_shutdown_closes_idle_and_inflight_handles_even_if_stop_fails(tmp_path) -> None:
    service, _ = _service(tmp_path)

    def stop_all(*, app_exit):
        assert app_exit
        raise RuntimeError("模拟停止失败")

    service.supervisor = SimpleNamespace(stop_all=stop_all)
    with service.repository._connect() as active:
        with service.repository._connect() as idle:
            assert idle is not active
        with service.repository._connect() as reused:
            assert reused is idle
        with pytest.raises(RuntimeError, match="停止失败"):
            service.shutdown()
        with pytest.raises(sqlite3.ProgrammingError):
            idle.execute("SELECT 1")
        # 关停不能提前关闭仍由工作线程独占的连接。
        assert active.execute("SELECT 1").fetchone()[0] == 1
    with pytest.raises(sqlite3.ProgrammingError):
        active.execute("SELECT 1")
    service.repository.close()
