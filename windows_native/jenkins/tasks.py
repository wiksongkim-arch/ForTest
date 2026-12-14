"""迭代部署任务的本地持久化模型。"""

from __future__ import annotations

import copy
import threading
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

from windows_native.jenkins.scheduling import normalize_schedule
from windows_native.jenkins.errors import JenkinsError
from windows_native.json_store import AtomicJsonStore, retry_io


SELECTION_FIELDS = ("environment", "project_full_name", "project_name", "description", "branch")
_ACTIVE_STATUSES = frozenset({"queued", "scheduled", "running", "stopping"})


def validated_selection(client, item: dict) -> dict:
    """重试和真正提交前都校验最新选项，避免缓存分支过期。"""
    values = {key: str(item.get(key) or "") for key in SELECTION_FIELDS}
    name, env, branch = (values[k] for k in ("project_full_name", "environment", "branch"))
    project = client.project_details(name)
    if env not in project.environments:
        raise JenkinsError(f"项目 {name} 已不再支持环境 {env}", code="environment_changed")
    if branch not in project.target_branches:
        raise JenkinsError(f"项目 {name} 的分支已不存在：{branch}", code="branch_changed")
    return values


class DeploymentTaskRepository:
    """保存部署计划与 Jenkins 关联信息，删除操作只设置回收站标记。"""

    def __init__(self, data_root: Path, *, clock=None):
        self._store = AtomicJsonStore(
            Path(data_root) / "data" / "jenkins_deployment_tasks.json"
        )
        self._clock = clock or (lambda: datetime.now().astimezone())
        self._lock = threading.RLock()
        self._stamp = None
        self._cached: list[dict] = []

    def create(
        self,
        iteration_name: str,
        selections: list[dict[str, Any]],
        *,
        deployment_type: str = "iteration",
        schedule: dict[str, Any] | None = None,
        start_immediately: bool = True,
    ) -> dict:
        name = str(iteration_name or "").strip()
        if not name:
            raise ValueError("请输入迭代名称")
        normalized = self._normalize_selections(selections)
        if not normalized:
            raise ValueError("请至少选择一个环境、项目和分支")
        normalized_type = str(deployment_type or "iteration").strip().casefold()
        if normalized_type not in {"iteration", "single"}:
            raise ValueError("部署任务类型无效")
        if normalized_type == "single" and len(normalized) != 1:
            raise ValueError("单点部署只能选择一个环境、项目和分支")
        with self._lock, self._store.lock:
            tasks = list(self._read_tasks(strict=True))
            task_id = self._next_task_id(tasks)
            now_value = self._clock()
            now = now_value.isoformat(timespec="seconds")
            normalized_schedule = normalize_schedule(schedule, now=now_value)
            scheduled = bool(normalized_schedule.get("enabled"))
            if not start_immediately:
                creation_message = f"部署任务已保存，共 {len(normalized)} 个子任务，尚未触发部署"
            elif scheduled:
                creation_message = (
                    f"定时部署任务已创建，共 {len(normalized)} 个子任务；"
                    f"首次执行时间 {normalized_schedule['next_run_at']}"
                )
            else:
                creation_message = f"部署任务已创建，共 {len(normalized)} 个子任务"
            task = {
                "task_id": task_id,
                "iteration_name": name,
                "deployment_type": normalized_type,
                "status": "saved" if not start_immediately else "scheduled" if scheduled else "queued",
                "created_at": now,
                "updated_at": now,
                "trashed": False,
                "schedule": normalized_schedule,
                "execution_number": 0,
                "execution_runs": [],
                "logs": [creation_message],
                "log_entries": [{"timestamp": now, "message": creation_message}],
            }
            self.prepare_items(task, normalized, 1)
            tasks.append(task)
            self._write_tasks(tasks)
            return copy.deepcopy(task)

    def redeploy(
        self,
        task_id: str,
        selections: list[dict[str, Any]],
    ) -> dict:
        """在原任务上启动下一批部署，任务 ID 和所有已归档批次保持不变。"""

        normalized = self._normalize_selections(selections)
        if not normalized:
            raise ValueError("请至少选择一个环境、项目和分支")

        def mutate(task: dict) -> dict:
            previous_status = str(task.get("status") or "")
            if previous_status in _ACTIVE_STATUSES:
                raise ValueError("进行中的任务不能重新部署")

            # 兼容升级前没有 execution_runs 的已结束任务，覆盖运行态前先归档快照。
            runs = [item for item in task.get("execution_runs") or [] if isinstance(item, dict)]
            if not runs and task.get("items") and (task.get("started_at") or task.get("execution_number")):
                runs.append(self._legacy_run(task))
            execution_number = max(
                int(value.get("execution_number") or 0) for value in [task, *runs]
            )

            schedule = task.get("schedule") or {}
            if previous_status == "saved" and bool(schedule.get("enabled")):
                # 仅保存的定时任务首次点击“部署”时才正式激活计划。
                schedule = normalize_schedule(schedule, now=self._clock())
                next_status = "scheduled"
            else:
                schedule = normalize_schedule(None, now=self._clock())
                next_status = "queued"

            next_execution = execution_number + 1
            now = self._clock().isoformat(timespec="seconds")
            self.prepare_items(task, normalized, next_execution)
            task.update(status=next_status, execution_number=execution_number,
                        execution_runs=runs, schedule=schedule, submission_finished=False)
            task.pop("active_run_log_start", None)
            message = (
                f"已触发首次部署，任务 ID 保持不变"
                if execution_number == 0
                else f"已请求第 {next_execution} 次部署，历史部署记录已保留"
            )
            task.setdefault("logs", []).append(message)
            task.setdefault("log_entries", []).append(
                {"timestamp": now, "message": message}
            )
            return task

        return self.update(task_id, mutate)

    def list(self, *, trashed: bool = False) -> list[dict]:
        """完整兼容接口，详情和回收站调用方可以独立修改快照。"""
        with self._lock:
            selected = [t for t in self._read_tasks() if bool(t.get("trashed")) == bool(trashed)]
        return sorted(copy.deepcopy(selected), key=lambda t: str(t.get("task_id") or ""), reverse=True)

    def summaries(self, *, active_only: bool = False) -> list[dict]:
        """按用途提取字段，空闲调度无需读取历史批次与日志。"""
        with self._lock:
            rows = self._read_tasks()
        result = []
        for task in rows:
            if task.get("trashed") or (active_only and task.get("status") not in _ACTIVE_STATUSES):
                continue
            row = {key: task.get(key) for key in (
                "task_id", "iteration_name", "status", "current_step", "progress_percent",
                "duration_seconds", "started_at", "finished_at", "deployment_type",
            )}
            row["schedule"] = task.get("schedule") or {}
            row["total_steps"] = task.get("total_steps") or len(task.get("items") or [])
            result.append(row)
        return sorted(copy.deepcopy(result), key=lambda t: str(t["task_id"] or ""), reverse=not active_only)

    def get(self, task_id: str, *, runtime_only: bool = False) -> dict | None:
        normalized = str(task_id or "").strip()
        with self._lock:
            task = next((t for t in self._read_tasks() if str(t.get("task_id") or "") == normalized), None)
        if task and runtime_only:
            # 每个远端调用前只需本轮子任务和停止标记，历史批次可能有数万行。
            task = {key: task.get(key) for key in ("task_id", "status", "stop_requested", "items")}
        return copy.deepcopy(task)

    def update(self, task_id: str, mutator) -> dict:
        normalized = str(task_id or "").strip()
        with self._lock, self._store.lock:
            tasks = list(self._read_tasks(strict=True))
            for index, task in enumerate(tasks):
                if str(task.get("task_id") or "") != normalized:
                    continue
                candidate = mutator(copy.deepcopy(task))
                if not isinstance(candidate, dict):
                    raise TypeError("任务更新函数必须返回字典")
                if candidate == task:
                    return copy.deepcopy(task)
                candidate["updated_at"] = self._clock().isoformat(timespec="seconds")
                # 回调可能保留可变对象，提交前必须断开对已发布快照的引用。
                tasks[index] = copy.deepcopy(candidate)
                self._write_tasks(tasks)
                return copy.deepcopy(candidate)
        raise KeyError("部署任务不存在")

    def trash(self, task_id: str) -> dict:
        def mutate(task: dict) -> dict:
            if str(task.get("status")) in _ACTIVE_STATUSES:
                raise ValueError("进行中的部署任务不能删除，请先停止任务")
            task["trashed"] = True
            return task

        return self.update(task_id, mutate)

    def restore(self, task_id: str) -> dict:
        return self.update(
            task_id,
            lambda task: {**task, "trashed": False},
        )

    def counts(self) -> dict[str, int]:
        rows = self.summaries(active_only=True)
        return {
            "active": len(rows),
            "queued": sum(t["status"] == "queued" for t in rows),
            "scheduled": sum(
                t["status"] in {"scheduled", "running", "stopping"}
                and bool(t["schedule"].get("enabled"))
                and t["schedule"].get("state") in {"waiting", "running"}
                for t in rows
            ),
        }

    def active_count(self) -> int:
        return self.counts()["active"]

    def queued_count(self) -> int:
        return self.counts()["queued"]

    def scheduled_count(self) -> int:
        return self.counts()["scheduled"]

    def _file_stamp(self):
        try:
            info = retry_io(self._store.path.stat)
        except FileNotFoundError:
            return None
        return info.st_ino, info.st_mtime_ns, info.st_ctime_ns, info.st_size

    def _read_tasks(self, *, strict: bool = False) -> list[dict]:
        # 已发布的数据只读。其他实例的原子替换、删除和重建都会使缓存失效。
        try:
            stamp = self._file_stamp()
        except OSError:
            if strict:
                raise
            # 无法确认是否已停止任务时，不沿用可能过期的调度状态。
            return []
        if stamp is None:
            self._stamp, self._cached = None, []
        elif stamp != self._stamp:
            with self._store.lock:
                value = self._store.read(strict=strict)
                rows = value.get("tasks")
                if not isinstance(rows, list) or not all(isinstance(row, dict) for row in rows):
                    if strict:
                        raise ValueError("部署任务文件格式无效")
                    # 可读的旧记录仍供用户查看，不缓存部分结果，任何修改都须完整校验。
                    return [row for row in rows if isinstance(row, dict)] if isinstance(rows, list) else []
                # 保存读取前的指纹。并发替换至多导致下一次重新读取，不会把旧数据标成新版本。
                self._stamp, self._cached = stamp, rows
        return self._cached

    def _write_tasks(self, tasks: list[dict]) -> None:
        self._store.write({"schema_version": 3, "tasks": tasks})
        self._cached = tasks
        try:
            self._stamp = self._file_stamp()
        except OSError:
            # 原子替换已成功，不向调用方误报失败导致重复提交。
            self._stamp = None

    @classmethod
    def prepare_items(cls, task: dict, template: list[dict], number: int) -> None:
        """首次创建、重试、定时触发统一重置当前批次，保留已归档记录。"""
        task.update(
            schema_version=3, orchestration_mode="direct_parallel_subtasks",
            template_items=copy.deepcopy(template), active_run_id="",
            items=cls.runtime_items(str(task["task_id"]), template, execution_number=number),
            current_step=0, total_steps=len(template), progress_percent=0,
            started_at="", finished_at="", duration_seconds=0, error="", stop_requested=False,
        )

    def _next_task_id(self, tasks: list[dict]) -> str:
        candidate_time = self._clock().replace(microsecond=0)
        existing = {str(item.get("task_id") or "") for item in tasks}
        while candidate_time.strftime("%Y%m%d%H%M%S") in existing:
            candidate_time += timedelta(seconds=1)
        return candidate_time.strftime("%Y%m%d%H%M%S")

    @staticmethod
    def _normalize_selections(values: list[dict[str, Any]]) -> list[dict[str, str]]:
        normalized: list[dict[str, str]] = []
        seen: set[tuple[str, str]] = set()
        for value in values or []:
            if not isinstance(value, dict):
                continue
            environment = str(value.get("environment") or "").strip()
            full_name = str(value.get("project_full_name") or "").strip()
            branch = str(value.get("branch") or "").strip()
            if not environment or not full_name or not branch:
                raise ValueError("每一行都必须选择环境、项目和分支")
            key = (environment.casefold(), full_name.casefold())
            if key in seen:
                raise ValueError(f"同一环境下不能重复选择项目：{full_name}")
            seen.add(key)
            normalized.append(
                {
                    "environment": environment,
                    "project_full_name": full_name,
                    "project_name": str(value.get("project_name") or full_name.rsplit("/", 1)[-1]),
                    "description": str(value.get("description") or "").strip(),
                    "branch": branch,
                }
            )
        return normalized

    @staticmethod
    def runtime_items(
        task_id: str,
        selections: list[dict[str, Any]],
        *,
        execution_number: int,
    ) -> list[dict[str, Any]]:
        """为每次真实部署创建全新运行态，同时保留稳定的项目选择模板。"""

        run_suffix = "" if execution_number <= 1 else f"-r{execution_number:03d}"
        return [
            {
                **copy.deepcopy(item),
                # 子任务标识独立于项目名和执行批次，防止多次部署关联错 Jenkins 构建。
                "subtask_id": f"{task_id}{run_suffix}-{index:03d}",
                "status": "pending",
                "queue_id": None,
                "queue_url": "",
                "queue_reason": "",
                "build_number": None,
                "build_url": "",
                "started_at": "",
                "finished_at": "",
                "duration_seconds": 0,
                "error": "",
            }
            for index, item in enumerate(selections, start=1)
        ]

    @staticmethod
    def _legacy_run(task: dict) -> dict:
        """仅在旧任务首次重试时补齐归档；传入任务已经是隔离副本。"""
        return {
            "run_id": f"{task.get('task_id')}-run-001",
            "execution_number": 1,
            "scheduled_for": "",
            "started_at": str(task.get("started_at") or ""),
            "finished_at": str(task.get("finished_at") or ""),
            "duration_seconds": int(task.get("duration_seconds") or 0),
            "status": str(task.get("status") or "unknown"),
            "items": task["items"],
        }
