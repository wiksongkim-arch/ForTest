"""EIM 任务的无凭证、可校验 ZIP 导入导出。"""

from __future__ import annotations

import hashlib
import json
import os
import re
import tempfile
import unicodedata
import zipfile
from collections.abc import Iterable
from pathlib import Path
from typing import Any

from backend.eim.models import (
    DestinationType,
    EIMDSL,
    EIMDestination,
    EIMTask,
    EventType,
    new_ulid,
    utc_now,
)
from backend.eim.redaction import sanitize_payload
from backend.eim.repository import EIMRepository


FORMAT_VERSION = "fortest-eim/v1"
_FILES = frozenset({"manifest.json", "dsl.json", "samples.json", "hashes.json"})
_MAX_ARCHIVE_BYTES = 10 * 1024 * 1024
_MAX_MEMBER_BYTES = 5 * 1024 * 1024
_SAFE_SAMPLE_STRINGS = {
    "platform",
    "event_type",
    "message_kind",
    "mime_type",
    "occurred_at",
    "received_at",
}


def _encode(value: Any) -> bytes:
    return (json.dumps(value, ensure_ascii=False, indent=2, sort_keys=True) + "\n").encode(
        "utf-8"
    )


def _digest(value: bytes) -> str:
    return hashlib.sha256(value).hexdigest()


def _text_fields(schema: dict[str, Any]) -> list[tuple[str, str]]:
    """仅在目标实际返回的可写文本字段中匹配，兼容不同 DWS 字段拼写。"""

    fields = []
    for item in schema.get("writable_fields") or []:
        if not isinstance(item, dict):
            continue
        field_id = str(item.get("fieldId") or item.get("field_id") or "").strip()
        kind = str(item.get("type") or item.get("fieldType") or "").casefold()
        if not field_id or kind not in {"text", "string", "1"}:
            continue
        name = str(item.get("fieldName") or item.get("field_name") or "")
        # 帮助示例带空格，用户还可能使用全角字母、全角空格和不同大小写。
        normalized = "".join(unicodedata.normalize("NFKC", name).casefold().split())
        fields.append((field_id, normalized))
    return fields


def _field_digest(stable_ids: dict[str, str], field_id: str) -> str:
    # 不同表的字段 ID 可能相同，稳定标识只能在同一个数据表内使用。
    return _digest(_encode([stable_ids.get("base_id"), stable_ids.get("table_id"), field_id]))


def _event_key_hint(destination: EIMDestination) -> dict[str, str] | None:
    selected = destination.stable_ids.get("event_key_field_id")
    if destination.destination_type is not DestinationType.DINGTALK_AITABLE or not selected:
        return None
    # 不携带可直接写入的目标标识、原始列名、URL 或完整结构。复制表后按列名摘要复核。
    hint = {"field_sha256": _field_digest(destination.stable_ids, selected)}
    for field_id, name in _text_fields(destination.schema_snapshot):
        if field_id == selected and name:
            hint["name_sha256"] = _digest(name.encode("utf-8"))
            break
    return hint


def _matching_event_field(
    schema: dict[str, Any],
    *,
    stable_ids: dict[str, str] | None = None,
    hint: dict[str, str] | None = None,
) -> str:
    """保留本地明确绑定，其次比对同表字段和唯一同名字段。旧包只识别约定名称。"""

    fields = _text_fields(schema)
    stable_ids = stable_ids or {}
    selected = stable_ids.get("event_key_field_id")
    if selected:
        matches = [key for key, _ in fields if key == selected]
    elif hint is not None:
        matches = [
            key for key, _ in fields if _field_digest(stable_ids, key) == hint["field_sha256"]
        ]
        if not matches:
            matches = [
                key for key, name in fields
                if name and _digest(name.encode("utf-8")) == hint.get("name_sha256")
            ]
    else:
        aliases = {"_eim_event_id", "fortest事件id", "eim事件id", "eimeventid"}
        matches = [key for key, name in fields if name in aliases]
    # 同名、冲突或已删除时保持未绑定，让用户在工作台确认，不猜测业务字段。
    return matches[0] if len(matches) == 1 else ""


def _without_duplicate_event_key(
    dsl: EIMDSL, selected: str, expected_rows: Iterable[dict[str, Any]],
) -> EIMDSL:
    """旧默认草稿把系统写入的事件键重复放进业务映射，迁移时同步调整样例期望。"""

    if not selected or dsl.mappings.get(selected) != "event.id" or len(dsl.mappings) < 2:
        return dsl
    # 只修改待导入或导出的副本，不能更改来源工作台的草稿或样例。
    updated = dsl.model_copy(deep=True)
    del updated.mappings[selected]
    for expected in expected_rows:
        expected.pop(selected, None)
    return updated


def export_task(
    repository: EIMRepository,
    task_id: str,
    output_path: Path,
    *,
    draft_dsl: EIMDSL | None = None,
) -> Path:
    """导出允许字段；连接 ID、目标链接、正文、日志和本机路径均不进入包。"""

    task = repository.get_task(task_id)
    if task is None:
        raise KeyError(f"EIM 任务不存在：{task_id}")
    version = repository.get_version(task.active_version_id) if task.active_version_id else None
    dsl = draft_dsl or (EIMDSL.model_validate(version.dsl) if version else EIMDSL())
    manifest = {
        "format": FORMAT_VERSION,
        "exported_at": utc_now(),
        "task": {
            "name": task.name,
            "platform": task.platform,
            "event_types": [str(item) for item in task.event_types],
        },
    }
    samples = [
        {
            "source": "exported",
            "input": _sample_without_content(sample["input"]),
            "expected": _sample_without_content(sample["expected"]),
        }
        for sample in repository.list_samples(task_id)
    ]
    destination = repository.get_destination(task.destination_id)
    if destination and (hint := _event_key_hint(destination)):
        # 保持 v1 文件清单不变，旧版读取器可忽略这项可选提示。
        manifest["event_key_hint"] = hint
        dsl = _without_duplicate_event_key(
            dsl, destination.stable_ids["event_key_field_id"], (s["expected"] for s in samples),
        )
    payloads = {
        "manifest.json": _encode(manifest),
        "dsl.json": _encode(sanitize_payload(dsl.model_dump(mode="json"))),
        "samples.json": _encode(samples),
    }
    payloads["hashes.json"] = _encode(
        {name: f"sha256:{_digest(value)}" for name, value in payloads.items()}
    )

    target = Path(output_path)
    target.parent.mkdir(parents=True, exist_ok=True)
    handle, temporary_name = tempfile.mkstemp(
        prefix=f".{target.name}.", suffix=".tmp", dir=str(target.parent)
    )
    os.close(handle)
    temporary = Path(temporary_name)
    try:
        with zipfile.ZipFile(temporary, "w", zipfile.ZIP_DEFLATED) as archive:
            for name, value in payloads.items():
                archive.writestr(name, value)
        os.replace(temporary, target)
    finally:
        temporary.unlink(missing_ok=True)
    return target


def _sample_without_content(value: Any, *, key: str = "") -> Any:
    """保留样例结构和枚举，移除正文、个人名称、ID、链接及任意字符串输出。"""

    sanitized = sanitize_payload(value)
    if isinstance(sanitized, dict):
        return {
            str(item_key): _sample_without_content(item_value, key=str(item_key))
            for item_key, item_value in sanitized.items()
        }
    if isinstance(sanitized, list):
        return [_sample_without_content(item, key=key) for item in sanitized]
    if isinstance(sanitized, str):
        return sanitized if key in _SAFE_SAMPLE_STRINGS else "<redacted>"
    return sanitized


def import_task(
    repository: EIMRepository,
    archive_path: Path,
    *,
    connection_id: str,
    source_id: str,
    source_name: str,
    destination_id: str | None = None,
    destination: EIMDestination | None = None,
) -> tuple[EIMTask, EIMDSL]:
    """校验整个包后创建全新停止草稿，并强制使用调用方重新绑定的对象。"""

    path = Path(archive_path)
    if not path.is_file() or path.stat().st_size > _MAX_ARCHIVE_BYTES:
        raise ValueError("EIM 导入包不存在或超过 10 MiB")
    try:
        with zipfile.ZipFile(path) as archive:
            infos = archive.infolist()
            names = [item.filename for item in infos]
            if len(names) != len(set(names)) or set(names) != _FILES:
                raise ValueError("EIM 导入包文件清单不合法")
            for info in infos:
                # 不解压到磁盘，同时拒绝目录、绝对路径、符号链接和超大成员。
                mode = info.external_attr >> 16
                if (
                    info.is_dir()
                    or Path(info.filename).is_absolute()
                    or ".." in Path(info.filename).parts
                    or (mode & 0o170000) == 0o120000
                    or info.file_size > _MAX_MEMBER_BYTES
                ):
                    raise ValueError("EIM 导入包包含不安全成员")
            raw = {name: archive.read(name) for name in _FILES}
    except (OSError, zipfile.BadZipFile, RuntimeError) as exc:
        raise ValueError("EIM 导入包无法读取") from exc

    hashes = _load_object(raw["hashes.json"], "哈希清单")
    for name in _FILES - {"hashes.json"}:
        if hashes.get(name) != f"sha256:{_digest(raw[name])}":
            raise ValueError(f"EIM 导入包校验失败：{name}")
    manifest = _load_object(raw["manifest.json"], "清单")
    if manifest.get("format") != FORMAT_VERSION or not isinstance(manifest.get("task"), dict):
        raise ValueError("不支持的 EIM 导入包版本")
    template = manifest["task"]
    hint = manifest.get("event_key_hint")
    if hint is not None and (
        not isinstance(hint, dict)
        or set(hint) not in ({"field_sha256"}, {"field_sha256", "name_sha256"})
        or any(not isinstance(v, str) or not re.fullmatch(r"[0-9a-f]{64}", v) for v in hint.values())
    ):
        raise ValueError("EIM 导入包校验失败：manifest.json")
    dsl = EIMDSL.model_validate(_load_object(raw["dsl.json"], "DSL"))
    samples = _load_array(raw["samples.json"], "样例")
    validated_samples: list[tuple[dict[str, Any], dict[str, Any], str]] = []
    for sample in samples:
        if not isinstance(sample, dict):
            raise ValueError("EIM 样例格式不合法")
        input_value = sample.get("input")
        expected = sample.get("expected")
        if not isinstance(input_value, dict) or not isinstance(expected, dict):
            raise ValueError("EIM 样例必须是对象")
        validated_samples.append(
            (input_value, expected, str(sample.get("source") or "imported")[:40])
        )

    if destination is None and destination_id:
        destination = repository.get_destination(destination_id)
    if destination is None or destination.connection_id != connection_id:
        raise ValueError("导入绑定的归档目标无效")
    if destination.destination_type is DestinationType.DINGTALK_AITABLE:
        # 旧目标可能由其他运行中的任务共用。导入及后续手动调整均使用独立副本。
        destination = destination.model_copy(deep=True, update={"destination_id": new_ulid()})
        selected = _matching_event_field(
            destination.schema_snapshot, stable_ids=destination.stable_ids, hint=hint,
        )
        destination.stable_ids.pop("event_key_field_id", None)
        dsl = _without_duplicate_event_key(
            dsl, selected, (expected for _, expected, _ in validated_samples),
        )
        if selected and selected not in dsl.mappings:
            destination.stable_ids["event_key_field_id"] = selected

    task = EIMTask(
        name=str(template.get("name") or "导入的 EIM 任务"),
        connection_id=connection_id,
        source_id=source_id,
        source_name=source_name,
        destination_id=destination.destination_id,
        event_types=[EventType(item) for item in template.get("event_types", [])],
    )
    repository.save_destination(destination)
    task = repository.create_task(task)
    try:
        for input_value, expected, source in validated_samples:
            repository.add_sample(task.task_id, input_value, expected, source=source)
    except Exception:
        repository.soft_delete_task(task.task_id)
        repository.purge_task(task.task_id)
        raise
    return task, dsl


def _load_object(value: bytes, label: str) -> dict[str, Any]:
    parsed = _load_json(value, label)
    if not isinstance(parsed, dict):
        raise ValueError(f"EIM {label}必须是对象")
    return parsed


def _load_array(value: bytes, label: str) -> list[Any]:
    parsed = _load_json(value, label)
    if not isinstance(parsed, list) or len(parsed) > 1_000:
        raise ValueError(f"EIM {label}必须是至多 1000 项的数组")
    return parsed


def _load_json(value: bytes, label: str) -> Any:
    try:
        return json.loads(value.decode("utf-8"))
    except (UnicodeError, json.JSONDecodeError) as exc:
        raise ValueError(f"EIM {label}不是有效 JSON") from exc
