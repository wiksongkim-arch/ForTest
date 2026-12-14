"""Task-scoped PRD-to-test-case generation orchestration."""

from __future__ import annotations

import re
from collections.abc import Container
from dataclasses import asdict
from datetime import datetime
from pathlib import Path
from typing import Any, Callable, Mapping

from backend.ai.base import AIProvider
from backend.ai.images import ImageWorkspace
from backend.ai.types import (
    CASE_OUTPUT_SCHEMA,
    TEST_CASE_FIELDS,
    ProviderUsage,
    SectionAIRequest,
    SectionAIResult,
    StageEvidence,
)
from backend.security.redaction import redact_text
from backend.settings.models import ProviderName, SettingsSnapshot
from services.dingtalk_mcp import DingTalkMCPService
from services.dingtalk_output import (
    DingTalkOutputWriter,
    LocalOutputError,
    OutputWriteResult,
    OutputWriteError,
)
from services.requirement_documents import (
    DingTalkRequirementDocumentReader,
    RequirementDocumentGateway,
    RequirementDocumentReader,
    RequirementDocumentSource,
)
from utils.template_loader import TemplateLoader


ProgressCallback = Callable[[str], None]
DocumentNameCallback = Callable[[str], None]
CompletedBlockCallback = Callable[[int, int], None]
CancellationCheck = Callable[[], bool]
_MARKDOWN_IMAGE = re.compile(
    r"!\[(?P<alt>[^\]]*)\]\(\s*"
    r"(?:<(?P<angle>[^>\r\n]+)>|(?P<plain>[^\s)\r\n]+))"
    r"(?:\s+(?:\"[^\"\r\n]*\"|'[^'\r\n]*'|\([^\)\r\n]*\)))?"
    r"\s*\)"
)
_HTML_IMAGE = re.compile(
    r'<img[^>]+src=["\']([^"\']+)["\']',
    re.IGNORECASE,
)
_HTML_IMAGE_TAG = re.compile(r"<img\b[^>]*>", re.IGNORECASE)
_SECTION_GROUP_MAX_CHARS = 12_000
_SECTION_GROUP_MAX_IMAGES = 5
_SECTION_GROUP_MAX_REQUIREMENT_LINES = 24
_REQUIREMENT_CHARACTER = re.compile(r"[^\s|:#*`_-]")
_CASE_FIELDS = frozenset(TEST_CASE_FIELDS)


class GenerationCancelledError(RuntimeError):
    """任务被用户主动停止时使用的内部控制流异常。"""


class TestCaseGenerator:
    """Generate cases using only immutable task state and injected services."""

    def __init__(
        self,
        snapshot: SettingsSnapshot,
        provider: AIProvider,
        template_loader: TemplateLoader,
        document_service: DingTalkMCPService | None,
        image_workspace: ImageWorkspace,
        output_writer: Any,
        requirement_reader: RequirementDocumentReader | None = None,
    ) -> None:
        self.snapshot = snapshot
        self.provider = provider
        self.template_loader = template_loader
        self.document_service = document_service
        if requirement_reader is None:
            if document_service is None:
                raise ValueError("需求文档读取能力不能为空")
            requirement_reader = RequirementDocumentGateway(
                {"link": DingTalkRequirementDocumentReader(document_service)}
            )
        self.requirement_reader = requirement_reader
        self.image_workspace = image_workspace
        self.output_writer = output_writer
        self.log_messages: list[str] = []
        self.provider_evidence: list[StageEvidence] = []
        self.fallback_count = 0
        self.ai_case_count = 0
        self.total_sections = 0
        self._duration_ms = 0
        self._retry_count = 0
        self._runtime_mode, self._model = self._provider_defaults()
        self._closed = False
        self._cancellation_check: CancellationCheck = lambda: False

    def add_log(self, message: str) -> None:
        timestamp = datetime.now().strftime("%H:%M:%S")
        self.log_messages.append(f"[{timestamp}] {redact_text(message)}")

    def get_logs(self) -> list[str]:
        return list(self.log_messages)

    def clear_logs(self) -> None:
        self.log_messages.clear()

    def close(self) -> None:
        """Release only generator-owned image state; worker owns Provider."""
        if self._closed:
            return
        self._closed = True
        try:
            self.image_workspace.close()
        except Exception:
            pass

    def generate(
        self,
        document_source: RequirementDocumentSource | str,
        progress_callback: ProgressCallback | None = None,
        document_name_callback: DocumentNameCallback | None = None,
        completed_block_callback: CompletedBlockCallback | None = None,
        cancellation_check: CancellationCheck | None = None,
    ) -> dict[str, Any]:
        self._reset_run_state()
        self._cancellation_check = cancellation_check or (lambda: False)
        test_cases: list[dict[str, str]] = []
        try:
            self._raise_if_cancelled()
            self.add_log("开始生成测试用例")
            # 生成器只调用统一读取能力，不再区分本地文件或具体在线文档平台。
            document = self.requirement_reader.read(document_source)
            document_name = document.name
            for warning in document.warnings:
                self.add_log(warning)
            self._raise_if_cancelled()
            self._notify(document_name_callback, document_name)
            template = self._load_template()
            self._raise_if_cancelled()
            prepared_sections = self._prepare_sections(
                document.text,
                document_name,
                document.images,
            )
            if not prepared_sections:
                empty = {"title": document_name or "通用模块", "content": document.text, "level": 0}
                prepared_sections = [(empty, self._section_image_urls(empty, ()))]
            for index, (section, section_images) in enumerate(
                prepared_sections,
                start=1,
            ):
                self._raise_if_cancelled()
                self.total_sections += 1
                progress = f"[{index}/{len(prepared_sections)}] 区块: {section['title'][:30]}"
                self.add_log(progress)
                self._notify(progress_callback, progress)
                generated = self._process_section(
                    section,
                    section_images,
                    template,
                )
                self._raise_if_cancelled()
                test_cases.extend(generated)
                # 区块处理完成后再发布完成数；开始日志继续保持原有时机和格式。
                self._notify_completed(
                    completed_block_callback,
                    index,
                    len(prepared_sections),
                )

            test_cases = self._normalize_and_number(test_cases)
            self._raise_if_cancelled()
            if (
                isinstance(document_source, RequirementDocumentSource)
                and document_source.source_type == "file"
            ):
                output_path = DingTalkOutputWriter._local_output_path(
                    self.snapshot.settings.document.local_output_dir,
                    DingTalkOutputWriter._safe_output_title(document_name),
                )
                if output_path == Path(document_source.location).resolve():
                    # 输入 XLSX 与默认结果同名时必须失败关闭，绝不覆盖用户原件。
                    raise LocalOutputError(
                        None,
                        None,
                        "本地输出路径不能覆盖需求文档",
                    )
            output = self.output_writer.write(
                document_name,
                test_cases,
                self.snapshot.settings.document.local_output_dir,
            )
            return self._success_result(output, test_cases)
        except GenerationCancelledError:
            self.add_log("任务已停止")
            raise
        except OutputWriteError as exc:
            self.add_log("输出未完成")
            return self._failure_result(
                test_case_count=len(test_cases),
                error=exc.redacted_detail,
                node_id=exc.node_id,
                doc_url=exc.doc_url,
            )
        except Exception as exc:
            self.add_log(f"生成失败（{type(exc).__name__}）")
            return self._failure_result(
                test_case_count=len(test_cases),
                error=f"生成失败（{type(exc).__name__}）",
            )

    def _reset_run_state(self) -> None:
        self.clear_logs()
        self.provider_evidence.clear()
        self.fallback_count = 0
        self.ai_case_count = 0
        self.total_sections = 0
        self._duration_ms = 0
        self._retry_count = 0
        self._runtime_mode, self._model = self._provider_defaults()

    def _load_template(self) -> dict[str, Any]:
        try:
            loaded = self.template_loader.load_template(force_refresh=True)
            if not isinstance(loaded, dict):
                raise TypeError("template")
            field_specs = loaded.get("field_specs")
            components = loaded.get("components")
            if not isinstance(field_specs, dict) or not isinstance(
                components, dict
            ):
                raise TypeError("template")
            return {
                "field_specs": dict(field_specs),
                "components": {
                    name: [item for item in items if isinstance(item, dict)]
                    for name, items in components.items()
                    if isinstance(name, str) and isinstance(items, list)
                },
            }
        except Exception:
            self.add_log("模板加载失败，将按区块使用安全降级")
            return {"field_specs": {}, "components": {}}

    def _process_section(
        self,
        section: dict[str, Any],
        image_urls: tuple[str, ...],
        template: dict[str, Any],
    ) -> list[dict[str, Any]]:
        local_images: tuple[Path, ...] = ()
        if image_urls:
            try:
                local_images = tuple(self.image_workspace.download_many(image_urls))
            except Exception:
                self._raise_if_cancelled()
                self.add_log("区块图片下载失败，继续处理文本需求")
            else:
                if len(local_images) < len(image_urls):
                    self.add_log(
                        "区块图片部分下载失败"
                        f"（成功 {len(local_images)}/{len(image_urls)}），"
                        "继续处理可用图片与文本需求"
                    )

        self._raise_if_cancelled()

        prompts = self.snapshot.settings.prompts.model_dump(mode="python")
        components = template["components"]
        request = SectionAIRequest(
            section_title=str(section.get("title", "")),
            section_content=str(section.get("content", "")),
            images=local_images,
            component_names=tuple(components),
            # SectionAIRequest 会深度冻结输入，避免在每个区块创建两份模板副本。
            field_specs=template["field_specs"],
            component_templates=components,
            prompts=prompts,
            output_schema=CASE_OUTPUT_SCHEMA,
        )

        try:
            result = self.provider.process_section(request)
        except Exception as exc:
            self._raise_if_cancelled()
            safe_detail = redact_text(str(exc)).strip()
            reason = f"AI Provider 调用失败（{type(exc).__name__}）"
            if safe_detail:
                reason = f"{reason}：{safe_detail[:200]}"
            return self._fallback_for_section(section, reason)

        self._raise_if_cancelled()

        reason = self._invalid_result_reason(result, components.keys())
        if reason:
            return self._fallback_for_section(section, reason)

        valid_cases = [
            case for case in result.test_cases if self._is_valid_case(case)
        ]
        if not valid_cases:
            return self._fallback_for_section(
                section,
                "AI Provider 未生成有效用例",
            )

        self._duration_ms += max(0, int(result.duration_ms))
        self._retry_count += max(0, int(result.retry_count))
        self._runtime_mode = str(result.runtime_mode)
        self._model = str(result.model)
        accepted: list[dict[str, Any]] = []
        for case in valid_cases:
            copied = dict(case)
            if not self._to_text(copied.get("module")):
                copied["module"] = str(section.get("title", ""))[:50]
            accepted.append(copied)
        self.provider_evidence.extend(result.evidence)
        self.ai_case_count += len(accepted)
        return accepted

    def _raise_if_cancelled(self) -> None:
        """在安全边界检查停止请求，避免停止后继续生成或写出结果。"""

        try:
            cancelled = bool(self._cancellation_check())
        except Exception:
            cancelled = False
        if cancelled:
            raise GenerationCancelledError("任务已停止")

    def _invalid_result_reason(
        self,
        result: object,
        known_components: Container[str],
    ) -> str | None:
        if not isinstance(result, SectionAIResult):
            return "AI Provider 返回类型无效"
        if result.provider != self.provider.name:
            return "AI Provider 身份不匹配"
        if result.output_valid is not True:
            return "AI Provider 输出校验失败"
        if (
            type(result.duration_ms) is not int
            or result.duration_ms < 0
            or type(result.retry_count) is not int
            or result.retry_count < 0
            or not isinstance(result.runtime_mode, str)
            or not result.runtime_mode
            or not isinstance(result.model, str)
            or not result.model
        ):
            return "AI Provider 元数据无效"
        if not isinstance(result.matched_components, list) or not (
            result.matched_components
        ):
            return "未匹配到已知组件"
        if not any(
            isinstance(name, str) and name in known_components
            for name in result.matched_components
        ):
            return "未匹配到已知组件"
        if not isinstance(result.test_cases, list) or not result.test_cases:
            return "AI Provider 未生成有效用例"
        if not isinstance(result.evidence, list) or not all(
            self._is_valid_evidence(item, result)
            for item in result.evidence
        ):
            return "AI Provider 证据格式无效"
        return None

    @staticmethod
    def _is_valid_evidence(
        item: object,
        result: SectionAIResult,
    ) -> bool:
        mixed = result.provider == ProviderName.mixed
        return (
            isinstance(item, StageEvidence)
            and (
                (mixed and item.provider != ProviderName.mixed)
                or item.provider == result.provider
            )
            and isinstance(item.stage, str)
            and bool(item.stage)
            and isinstance(item.runtime_mode, str)
            and bool(item.runtime_mode)
            and (mixed or item.runtime_mode == result.runtime_mode)
            and isinstance(item.model, str)
            and bool(item.model)
            and (mixed or item.model == result.model)
            and type(item.duration_ms) is int
            and item.duration_ms >= 0
            and type(item.retry_count) is int
            and item.retry_count >= 0
            and type(item.output_valid) is bool
        )

    @staticmethod
    def _is_valid_case(case: object) -> bool:
        return (
            isinstance(case, Mapping)
            and set(case) == _CASE_FIELDS
            and all(
                value is None
                or isinstance(value, (str, int, float, bool))
                for value in case.values()
            )
        )

    def _fallback_for_section(
        self,
        section: dict[str, Any],
        reason: str,
    ) -> list[dict[str, Any]]:
        self.fallback_count += 1
        self.add_log(f"区块使用兜底逻辑：{reason}")
        cases = self._fallback_section_cases(section)
        if not cases:
            cases = self._fallback_generate_cases(
                str(section.get("content", "")),
                str(section.get("title", "")),
            )
        if not cases:
            cases = [self._create_default_test_case(str(section.get("title", "")))]
        return cases

    def _normalize_and_number(
        self,
        cases: list[dict[str, Any]],
    ) -> list[dict[str, str]]:
        normalized: list[dict[str, str]] = []
        for index, case in enumerate(cases, start=1):
            row = {
                field: self._to_text(case.get(field))
                for field in TEST_CASE_FIELDS
            }
            row["case_id"] = f"TC-{index:03d}"
            normalized.append(row)
        if not normalized:
            fallback = self._create_default_test_case("通用功能")
            fallback["case_id"] = "TC-001"
            normalized.append(fallback)
        return normalized

    def _success_result(
        self,
        output: OutputWriteResult,
        cases: list[dict[str, str]],
    ) -> dict[str, Any]:
        partial = bool(output.partial_failure or self.fallback_count)
        if output.partial_failure:
            error = output.local_error
        elif self.fallback_count:
            error = f"{self.fallback_count} 个区块使用了兜底逻辑"
        else:
            error = None
        return {
            "success": not partial,
            "partial_failure": partial,
            "dingtalk_doc_url": output.dingtalk_doc_url,
            "node_id": output.node_id,
            "output_file_path": output.output_file_path,
            "test_cases_count": len(cases),
            "provider_usage": self._usage_dict(),
            "logs": self.get_logs(),
            "error": error,
        }

    def _failure_result(
        self,
        test_case_count: int,
        error: str,
        node_id: str | None = None,
        doc_url: str | None = None,
    ) -> dict[str, Any]:
        return {
            "success": False,
            "partial_failure": False,
            "dingtalk_doc_url": doc_url,
            "node_id": node_id,
            "output_file_path": None,
            "test_cases_count": test_case_count,
            "provider_usage": self._usage_dict(),
            "logs": self.get_logs(),
            "error": redact_text(error),
        }

    def _usage_dict(self) -> dict[str, Any]:
        usage = ProviderUsage(
            provider=self.provider.name,
            runtime_mode=self._runtime_mode,
            model=self._model,
            total_sections=self.total_sections,
            ai_case_count=self.ai_case_count,
            fallback_count=self.fallback_count,
            duration_ms=self._duration_ms,
            retry_count=self._retry_count,
        )
        payload = asdict(usage)
        payload["provider"] = usage.provider.value
        return payload

    def _provider_defaults(self) -> tuple[str, str]:
        name = self.provider.name
        ai = self.snapshot.settings.ai
        if name is ProviderName.codex:
            return ai.codex.runtime.value, ai.codex.model
        if name is ProviderName.minimax:
            return "http", ai.minimax.model
        if name is ProviderName.openai_compatible:
            return "http", ai.openai_compatible.model
        if name is ProviderName.mixed:
            return "capability-router", "configured-order"
        return "", ""

    @staticmethod
    def _to_text(value: object) -> str:
        if value is None:
            return ""
        return value if isinstance(value, str) else str(value)

    @staticmethod
    def _notify(callback: ProgressCallback | None, message: str) -> None:
        if callback is None:
            return
        try:
            callback(message)
        except Exception:
            pass

    @staticmethod
    def _notify_completed(
        callback: CompletedBlockCallback | None,
        completed: int,
        total: int,
    ) -> None:
        """发布准确完成数；展示层故障不得中断业务生成。"""

        if callback is None:
            return
        try:
            callback(completed, total)
        except Exception:
            pass

    @classmethod
    def _extract_images_from_text(cls, text: str) -> list[str]:
        if "![" not in text and "<" not in text:
            return []
        markdown = [
            match.group("angle") or match.group("plain")
            for match in _MARKDOWN_IMAGE.finditer(text)
        ]
        found = [*markdown, *_HTML_IMAGE.findall(text)]
        return list(dict.fromkeys(found))

    @classmethod
    def _section_image_urls(
        cls,
        section: Mapping[str, Any],
        document_images: tuple[str, ...],
    ) -> tuple[str, ...]:
        inline = cls._extract_images_from_text(
            f"{section.get('title', '')}\n{section.get('content', '')}"
        )
        heading_images = section.get("_heading_images", ())
        if not isinstance(heading_images, (list, tuple)):
            heading_images = ()
        combined = [
            *(item for item in heading_images if isinstance(item, str)),
            *inline,
            *document_images,
        ]
        unique = tuple(dict.fromkeys(combined))
        if len(unique) > _SECTION_GROUP_MAX_IMAGES:
            raise ValueError("AI section image limit exceeded")
        return unique

    @classmethod
    def _sections_for_document(
        cls,
        text: str,
        document_name: str,
        document_images: tuple[str, ...] = (),
    ) -> list[dict[str, Any]]:
        """保留原有区块字典接口，不把图片地址写入正文。"""

        return [section for section, _ in cls._prepare_sections(text, document_name, document_images)]

    @classmethod
    def _prepare_sections(
        cls, text: str, document_name: str, document_images: tuple[str, ...],
    ) -> list[tuple[dict[str, Any], tuple[str, ...]]]:
        """每个区块只提取一次内联图片，发起首个模型请求前先验证完整文档。"""

        preamble, sections = cls._split_lossless_by_headers(text)
        if sections:
            groups = cls._split_heading_sections(sections, preamble)
        elif preamble:
            groups = cls._chunk_lines(document_name or "通用模块", preamble, 0)
        else:
            groups = []
        prepared = [(group, cls._section_image_urls(group, ())) for group in groups]
        if not document_images:
            return prepared

        inline = {url for _, urls in prepared for url in urls}
        pending = tuple(dict.fromkeys(
            url for url in document_images if isinstance(url, str) and url and url not in inline
        ))
        cursor = 0
        for index, (group, urls) in enumerate(prepared):
            if cursor == len(pending):
                break
            extra = pending[cursor:cursor + _SECTION_GROUP_MAX_IMAGES - len(urls)]
            if extra:
                group["_document_images"] = extra
                prepared[index] = (group, urls + extra)
                cursor += len(extra)
        for start in range(cursor, len(pending), _SECTION_GROUP_MAX_IMAGES):
            extra = pending[start:start + _SECTION_GROUP_MAX_IMAGES]
            group = {"title": "补充图片", "content": "", "level": 0, "_document_images": extra}
            prepared.append((group, extra))
        return prepared

    @staticmethod
    def _split_lossless_by_headers(
        text: str,
        min_level: int = 1,
        max_level: int = 6,
    ) -> tuple[str, list[dict[str, Any]]]:
        # 保留标题前的内容和空标题区块，连续行仅在区块结束时合并。
        sections = []
        lines = preamble = []
        for line in text.splitlines():
            stripped = line.strip()
            match = re.match(r"^(#{1,6})\s+(.+)$", stripped) if stripped.startswith("#") else None
            if match and min_level <= len(match[1]) <= max_level:
                if sections:
                    sections[-1]["content"] = "\n".join(lines).strip()
                sections.append({"title": match[2].strip(), "level": len(match[1])})
                lines = []
            else:
                lines.append(line)
        if sections:
            sections[-1]["content"] = "\n".join(lines).strip()
        return "\n".join(preamble).strip(), sections

    @classmethod
    def _clean_heading(cls, title: str) -> str:
        readable = _MARKDOWN_IMAGE.sub("", title)
        readable = _HTML_IMAGE_TAG.sub("", readable)
        readable = re.sub(r"<[^>]+>", "", readable)
        readable = readable.replace("**", "").replace("__", "")
        readable = readable.replace("`", "").replace("\\+", "+")
        readable = re.sub(r"\\([|#*_{}\[\]()<>])", r"\1", readable)
        readable = re.sub(r"\s+", " ", readable).strip()
        return readable or "未命名区块"

    @classmethod
    def _split_heading_sections(
        cls,
        sections: list[dict[str, Any]],
        preamble: str = "",
    ) -> list[dict[str, Any]]:
        """保留标题层级、开头说明和标题中的图片，每个标题都独立生成。"""

        groups = []
        stack: list[tuple[int, str]] = []
        for section in sections:
            title = str(section.get("title", ""))
            level = max(1, min(6, int(section.get("level", 1))))
            while stack and stack[-1][0] >= level:
                stack.pop()
            stack.append((level, cls._clean_heading(title)))
            path = " > ".join(name for _, name in stack)
            content = str(section.get("content", ""))
            if preamble:
                content = f"{preamble}\n\n{content}" if content else preamble
                preamble = ""
            groups.extend(cls._chunk_lines(path, content, level, tuple(cls._extract_images_from_text(title))))
        return groups

    @classmethod
    def _chunk_lines(
        cls, title: str, content: str, level: int, heading_images: tuple[str, ...] = (),
    ) -> list[dict[str, Any]]:
        """按整行检查字符和图片预算。无标题文档沿用原来的空白及不限需求行数的规则。"""

        groups = []
        chunk_title = title
        images = set(heading_images if level else cls._extract_images_from_text(title))
        if len(title) > _SECTION_GROUP_MAX_CHARS or len(images) > _SECTION_GROUP_MAX_IMAGES:
            raise ValueError("AI section heading exceeds safe limits")
        lines = []
        raw_size = trimmed_size = requirements = 0

        def emit() -> None:
            body = "\n".join(lines)
            group = {"title": chunk_title, "content": body.strip() if level else body, "level": level}
            if not groups and heading_images:
                group["_heading_images"] = heading_images
            groups.append(group)

        for line in content.splitlines():
            # 有标题时尾部空行不增加已用预算，只有下一行非空时才计入正文长度。
            if level and not line:
                lines.append(line)
                if raw_size:
                    raw_size += 1
                continue
            line_images = ()
            visible = line
            if "![" in line or "<" in line:
                line_images = cls._extract_images_from_text(line)
                if level:
                    visible = _HTML_IMAGE_TAG.sub("", _MARKDOWN_IMAGE.sub("", line))
            requirement = bool(level and _REQUIREMENT_CHARACTER.search(visible))
            # 有标题的区块按 join 后再 strip 的长度判断。只记录首个非空字符到末尾
            # 的原长和去掉尾空白的长度，避免对每一行复制、拼接、扫描整个前缀。
            for attempt in range(2):
                if not level:
                    size = trimmed = raw_size + bool(lines) + len(line)
                elif not raw_size:
                    left = line.lstrip()
                    size, trimmed = len(left), len(left.rstrip())
                else:
                    size = raw_size + 1 + len(line)
                    right = line.rstrip()
                    trimmed = raw_size + 1 + len(right) if right else trimmed_size
                if (
                    len(chunk_title) + (not level or bool(trimmed)) + trimmed <= _SECTION_GROUP_MAX_CHARS
                    and requirements + requirement <= _SECTION_GROUP_MAX_REQUIREMENT_LINES
                    and (not line_images or len(images.union(line_images)) <= _SECTION_GROUP_MAX_IMAGES)
                ):
                    break
                if attempt or (level and not lines):
                    raise ValueError("AI section line exceeds safe limits")
                emit()
                chunk_title = cls._continuation_title(title)
                images = set() if level else set(cls._extract_images_from_text(chunk_title))
                lines = []
                raw_size = trimmed_size = requirements = 0
            lines.append(line)
            raw_size, trimmed_size = size, trimmed
            images.update(line_images)
            requirements += requirement
        emit()
        return groups

    @classmethod
    def _continuation_title(cls, title: str) -> str:
        readable = _MARKDOWN_IMAGE.sub(
            lambda match: match.group("alt").strip(),
            title,
        )
        readable = _HTML_IMAGE_TAG.sub("", readable)
        readable = re.sub(r"\s+", " ", readable).strip()
        return f"{readable or 'Continuation'}（续）"

    @staticmethod
    def _group_char_count(title: str, content: str, has_lines: bool) -> int:
        return len(title) + (1 if has_lines else 0) + len(content)

    @classmethod
    def _split_by_headers(
        cls, text: str, min_level: int = 1, max_level: int = 6,
    ) -> list[dict[str, Any]]:
        """旧入口忽略开头说明和空区块，标题只去掉 HTML 标签。"""

        _, sections = cls._split_lossless_by_headers(text, min_level, max_level)
        for section in sections:
            section["title"] = re.sub(r"<[^>]+>", "", section["title"]).strip()
        return [section for section in sections if section["title"] and section["content"]]

    @staticmethod
    def _fallback_generate_cases(text: str, module: str) -> list[dict[str, str]]:
        candidates = re.findall(r"[\u4e00-\u9fff]{4,50}", text)
        cases: list[dict[str, str]] = []
        for candidate in candidates[:10]:
            if any(word in candidate for word in ("规则", "限制", "说明", "标注")):
                continue
            cases.append(
                TestCaseGenerator._case(
                    module=module or "通用模块",
                    name=candidate[:50],
                    steps=f"1. 进入对应功能页面\n2. 验证{candidate}功能",
                    expected=f"{candidate}功能正常",
                )
            )
        return cases

    @staticmethod
    def _fallback_section_cases(section: Mapping[str, Any]) -> list[dict[str, str]]:
        title = str(section.get("title", ""))
        content = re.sub(r"<[^>]+>", "", str(section.get("content", "")))
        features: list[str] = []
        for raw_line in content.splitlines():
            line = raw_line.strip()
            if re.match(r"^[-*]\s+", line):
                feature = re.sub(r"^[-*]\s+", "", line).strip()
            elif re.match(r"^\d+[.、]\s*", line):
                feature = re.sub(r"^\d+[.、]\s*", "", line).strip()
            else:
                continue
            if len(feature) > 2:
                features.append(feature)
        return [
            TestCaseGenerator._case(
                module=title,
                name=f"【{title}】- {feature[:30]}",
                steps=(
                    f"1. 进入【{title}】页面\n"
                    f"2. 执行操作：{feature}"
                ),
                expected=f"{feature}执行成功",
            )
            for feature in features
        ]

    @staticmethod
    def _case(
        module: str,
        name: str,
        steps: str,
        expected: str,
    ) -> dict[str, str]:
        return {
            "module": module[:50],
            "case_name": name,
            "prerequisite": "系统正常启动，相关配置已设置",
            "test_steps": steps,
            "expected_result": expected,
            "priority": "中",
            "case_type": "功能测试",
            "applicable_phase": "系统测试",
            "remark": "自动生成",
            "case_id": "",
            "execution": "未执行",
        }

    @staticmethod
    def _create_default_test_case(module: str) -> dict[str, str]:
        return TestCaseGenerator._case(
            module=module or "通用功能",
            name="基础功能验证",
            steps="1. 进入对应功能页面\n2. 验证页面元素\n3. 执行基本操作",
            expected="功能正常运行",
        )
