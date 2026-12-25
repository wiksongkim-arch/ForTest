from __future__ import annotations

import base64
from copy import deepcopy
import json
from pathlib import Path
from time import monotonic
from typing import Any

from backend.ai.endpoint import normalize_https_base_url

import requests
import httpx

from backend.ai.base import ProviderResponseError, ProviderUnavailableError
from backend.ai.http_provider import HTTPProvider
from backend.ai.types import (
    CASE_OUTPUT_SCHEMA,
    COMPONENT_OUTPUT_SCHEMA,
    IMAGE_OUTPUT_SCHEMA,
    ProviderHealth,
    SectionAIRequest,
    SectionAIResult,
    StageEvidence,
)
from backend.settings.models import (
    OpenAICompatiblePreset,
    OpenAICompatibleSettings,
    ProviderName,
    ResponseFormatMode,
)
from backend.ai.section_prompts import SectionPrompts, filter_components
from backend.ai.structured_schema import validate_schema as _validate_against_schema


_IMAGE_MIME_TYPES = {
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".webp": "image/webp",
}


class _StructuredOutputError(ValueError):
    """The service response could not satisfy the local output schema."""


def _schema_example(schema: dict[str, Any]) -> Any:
    schema_type = schema.get("type")
    if schema_type == "object":
        properties = schema.get("properties", {})
        return {
            name: _schema_example(properties[name])
            for name in schema.get("required", [])
        }
    if schema_type == "array":
        item_schema = schema.get("items", {})
        if item_schema.get("type") == "object":
            return [_schema_example(item_schema)]
        return []
    if schema_type == "string":
        return "example"
    raise ValueError("unsupported schema")


def _schema_instruction(schema: dict[str, Any]) -> str:
    example = _schema_example(schema)
    _validate_against_schema(example, schema)
    return (
        "Return JSON matching this schema: "
        + json.dumps(schema, ensure_ascii=False, separators=(",", ":"))
        + "\nExample JSON output: "
        + json.dumps(example, ensure_ascii=False, separators=(",", ":"))
    )


def _schema_instruction_key(schema: dict[str, Any]) -> str:
    """按实际序列化文本生成缓存键，保证字段顺序不同的等价结构不会被缓存串用。"""

    return json.dumps(schema, ensure_ascii=False, separators=(",", ":"))


# 仅复用内置公开结构生成的说明文字；调用者传入的任意结构都不写入缓存。
_PUBLIC_INSTRUCTIONS = {
    _schema_instruction_key(schema): _schema_instruction(schema)
    for schema in (CASE_OUTPUT_SCHEMA, COMPONENT_OUTPUT_SCHEMA, IMAGE_OUTPUT_SCHEMA)
}


def _append_instruction(messages: list[dict[str, Any]], instruction: str) -> None:
    """只在本次请求的副本上追加说明，图片与文字混排时找到最后一个用户轮次。"""

    for message in reversed(messages):
        if not isinstance(message, dict) or message.get("role") != "user":
            continue
        content = message.get("content")
        if isinstance(content, str):
            message["content"] = f"{content}\n\n{instruction}"
            return
        if isinstance(content, list):
            for part in content:
                if isinstance(part, dict) and part.get("type") == "text":
                    part["text"] = f"{part.get('text', '')}\n\n{instruction}"
                    return
        break
    raise ValueError("a user text prompt is required")


def _is_retryable_stage_error(error: Exception) -> bool:
    if isinstance(error, _StructuredOutputError):
        return True
    if isinstance(error, requests.HTTPError):
        status_code = getattr(error.response, "status_code", None)
        return type(status_code) is int and (
            status_code in (408, 429) or 500 <= status_code <= 599
        )
    if isinstance(error, httpx.HTTPStatusError):
        status_code = error.response.status_code
        return status_code in (408, 429) or 500 <= status_code <= 599
    return isinstance(
        error,
        (
            requests.Timeout,
            requests.ConnectionError,
            httpx.TimeoutException,
            httpx.NetworkError,
            TimeoutError,
            ConnectionError,
        ),
    )


class OpenAICompatibleProvider(HTTPProvider):
    name = ProviderName.openai_compatible

    def __init__(
        self,
        settings: OpenAICompatibleSettings,
        api_key: str | None,
        *,
        session: Any | None = None,
        request_options: dict[str, object] | None = None,
    ):
        normalized_base_url = normalize_https_base_url(settings.base_url)
        self._base_url = normalized_base_url or ""
        self._base_url_valid = normalized_base_url is not None
        self._model = settings.model
        self._timeout_seconds = settings.timeout_seconds
        self._vision_enabled = settings.vision_enabled
        self._preset = settings.preset
        self._response_format_mode = settings.response_format_mode
        # 仅接收能力目录生成的白名单参数，调用方不能覆盖模型、消息或响应格式。
        self._request_options = {
            key: deepcopy(value)
            for key, value in dict(request_options or {}).items()
            if key
            in {
                "enable_thinking",
                "reasoning_effort",
                "service_tier",
                "thinking",
            }
        }
        self._api_key = (
            api_key
            if isinstance(api_key, str) and api_key.strip()
            else None
        )
        super().__init__(session)

    def _require_ready(self) -> None:
        """在本地准备和每次网络请求前复查取消标志与凭据。"""

        if self._closed or self._cancelled:
            raise ProviderUnavailableError(f"{self.name.value} provider is closed.")
        if not self._api_key:
            raise ProviderUnavailableError(f"{self.name.value} API credential is not configured.")
        if not self._base_url_valid:
            raise ProviderUnavailableError(f"{self.name.value} base URL is invalid.")

    def health_check(self) -> ProviderHealth:
        def health(detail: str, ok: bool = False) -> ProviderHealth:
            return ProviderHealth(ok=ok, provider=self.name, detail=detail, runtime_mode=self.runtime_mode)

        if self._closed:
            return health("Provider is closed.")
        if not self._api_key:
            return health("API credential is not configured.")
        if not self._base_url_valid:
            return health("Provider base URL is invalid.")
        if self._has_unsupported_capability_selection():
            return health("Provider response format is not supported.")
        try:
            response = self._post(
                self._payload(
                    "component_matching",
                    [
                        {
                            "role": "system",
                            "content": (
                                "Return a minimal structured JSON health "
                                "response."
                            ),
                        },
                        {
                            "role": "user",
                            "content": (
                                "Return an empty matched_components array."
                            ),
                        },
                    ],
                    COMPONENT_OUTPUT_SCHEMA,
                )
            )
            self._extract_data(response, COMPONENT_OUTPUT_SCHEMA)
        except Exception:
            return health("Provider health probe failed.")
        return health("Provider health probe succeeded.", ok=True)

    def process_section(self, request: SectionAIRequest) -> SectionAIResult:
        self._require_ready()
        if self._has_unsupported_capability_selection():
            raise ProviderUnavailableError(
                f"{self.name.value} response format is not supported."
            )
        prompts = SectionPrompts(request, provider=self.name.value)
        image_prompt = prompts.image()
        image_findings: list[str] = []
        evidence: list[StageEvidence] = []
        skip_detail = self._vision_skip_detail(request)
        if skip_detail is not None:
            evidence.append(self._skipped_image_evidence(skip_detail))
        else:
            try:
                image_messages = self._image_messages(
                    image_prompt,
                    request.images,
                )
            except Exception:
                raise ProviderResponseError(
                    f"{self.name.value} image preparation failed."
                ) from None
            image_data, image_evidence = self._run_messages(
                "image_analysis",
                image_messages,
                IMAGE_OUTPUT_SCHEMA,
            )
            image_findings = image_data["image_findings"]
            evidence.append(image_evidence)

        component_prompt = prompts.components(image_findings)
        component_data, component_evidence = self._run_stage(
            "component_matching",
            "You must return structured JSON.",
            component_prompt,
            COMPONENT_OUTPUT_SCHEMA,
        )
        evidence.append(component_evidence)
        matched_components = filter_components(
            component_data.get("matched_components", []), request.component_names,
        )
        system_prompt, user_prompt = prompts.cases(image_findings, matched_components)
        case_data, case_evidence = self._run_stage(
            "case_generation",
            system_prompt,
            user_prompt,
            CASE_OUTPUT_SCHEMA,
        )
        evidence.append(case_evidence)
        duration_ms = sum(item.duration_ms for item in evidence)
        return SectionAIResult(
            provider=self.name,
            runtime_mode=self.runtime_mode,
            model=self._model,
            duration_ms=duration_ms,
            retry_count=sum(item.retry_count for item in evidence),
            output_valid=all(item.output_valid for item in evidence),
            image_findings=image_findings,
            matched_components=matched_components,
            test_cases=case_data.get("test_cases", []),
            evidence=evidence,
        )

    def run_structured_stage(
        self,
        stage: str,
        system_prompt: str,
        user_prompt: str,
        schema: dict[str, Any],
        *,
        images: tuple[Path, ...] = (),
    ) -> tuple[dict[str, Any], StageEvidence]:
        """供能力路由器执行一个真实步骤，避免重复运行整段流水线。"""

        self._require_ready()
        # 与整段流水线保持同一保护：DeepSeek 仅支持 json_object，且始终按纯文本处理。
        if self._has_unsupported_capability_selection():
            raise ProviderUnavailableError(
                f"{self.name.value} response format is not supported."
            )
        if images:
            if not self._vision_enabled or self._preset == OpenAICompatiblePreset.deepseek:
                raise ProviderUnavailableError(
                    f"{self.name.value} vision is disabled."
                )
            messages = self._image_messages(user_prompt, images)
            if system_prompt:
                messages.insert(0, {"role": "system", "content": system_prompt})
            return self._run_messages(stage, messages, schema)
        return self._run_stage(stage, system_prompt, user_prompt, schema)

    def _run_stage(
        self,
        stage: str,
        system_prompt: str,
        user_prompt: str,
        schema: dict[str, Any],
    ) -> tuple[dict[str, Any], StageEvidence]:
        return self._run_messages(
            stage,
            [
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": user_prompt},
            ],
            schema,
        )

    def _run_messages(
        self,
        stage: str,
        messages: list[dict[str, Any]],
        schema: dict[str, Any],
    ) -> tuple[dict[str, Any], StageEvidence]:
        started = monotonic()
        payload = self._payload(stage, messages, schema)
        for retry_count in range(2):
            try:
                response = self._post(payload)
                data = self._extract_data(response, schema)
                return data, StageEvidence(
                    stage=stage,
                    provider=self.name,
                    runtime_mode=self.runtime_mode,
                    model=self._model,
                    duration_ms=max(
                        0, int((monotonic() - started) * 1000)
                    ),
                    retry_count=retry_count,
                    output_valid=True,
                    detail=self._stage_detail(),
                )
            except Exception as exc:
                if (
                    retry_count == 1
                    or not _is_retryable_stage_error(exc)
                ):
                    raise ProviderResponseError(
                        f"{self.name.value} {stage} request failed."
                    ) from None
                if isinstance(exc, _StructuredOutputError):
                    payload = self._structured_retry_payload(payload)
        raise AssertionError("unreachable")

    @staticmethod
    def _structured_retry_payload(payload: dict[str, Any]) -> dict[str, Any]:
        retry_payload = deepcopy(payload)
        instruction = (
            "Correction: Return exactly one single bare JSON object as the "
            "entire response. Do not include reasoning, explanations, prose, "
            "Markdown, code fences, or any text before or after the JSON. "
            "The object must strictly satisfy the requested JSON Schema: "
            "include every required field, include no additional fields, "
            "and preserve every declared type. Every field declared as "
            "string must contain a JSON string."
        )
        try:
            _append_instruction(retry_payload["messages"], instruction)
        except (KeyError, TypeError, ValueError):
            raise ProviderResponseError("Provider structured retry could not be prepared.") from None
        return retry_payload

    def _endpoint(self) -> str:
        return f"{self._base_url}/chat/completions"

    def _post(self, payload: dict[str, Any]):
        self._require_ready()
        return self._post_json(
            self._endpoint(), payload,
            {"Content-Type": "application/json", "Authorization": f"Bearer {self._api_key}"},
            self._timeout_seconds,
            redirect_error="Provider refused a credential-bearing redirect.",
        )

    @staticmethod
    def _extract_data(
        response: Any,
        schema: dict[str, Any],
    ) -> dict[str, Any]:
        try:
            content = response.json()["choices"][0]["message"]["content"]
            if type(content) is not str or not content.strip():
                raise _StructuredOutputError("structured response is empty")
            data = json.loads(content)
            _validate_against_schema(data, schema)
            return data
        except _StructuredOutputError:
            raise
        except (KeyError, IndexError, TypeError, ValueError):
            raise _StructuredOutputError(
                "structured response is invalid"
            ) from None

    def _stage_detail(self) -> str:
        return ""

    def _has_unsupported_capability_selection(self) -> bool:
        return (
            self._preset == OpenAICompatiblePreset.deepseek
            and self._response_format_mode != ResponseFormatMode.json_object
        )

    def _vision_skip_detail(
        self,
        request: SectionAIRequest,
    ) -> str | None:
        if self._preset == OpenAICompatiblePreset.deepseek:
            return "skipped: provider preset is text-only"
        if not self._vision_enabled:
            return "skipped: vision disabled"
        if not request.images:
            return "skipped: no images"
        return None

    def _skipped_image_evidence(self, detail: str) -> StageEvidence:
        return StageEvidence(
            stage="image_analysis",
            provider=self.name,
            runtime_mode=self.runtime_mode,
            model=self._model,
            duration_ms=0,
            retry_count=0,
            output_valid=True,
            detail=detail,
        )

    @staticmethod
    def _image_messages(
        prompt: str,
        images: tuple[Path, ...],
    ) -> list[dict[str, Any]]:
        content: list[dict[str, Any]] = [
            {"type": "text", "text": prompt}
        ]
        for image in images:
            if not isinstance(image, Path):
                raise TypeError("image input must be a local Path")
            mime_type = _IMAGE_MIME_TYPES.get(image.suffix.lower())
            if mime_type is None:
                raise ValueError("unsupported image type")
            encoded = base64.b64encode(image.read_bytes()).decode("ascii")
            content.append(
                {
                    "type": "image_url",
                    "image_url": {
                        "url": f"data:{mime_type};base64,{encoded}"
                    },
                }
            )
        return [{"role": "user", "content": content}]

    @staticmethod
    def _messages_with_schema_instruction(
        messages: list[dict[str, Any]],
        schema: dict[str, Any],
    ) -> list[dict[str, Any]]:
        prepared = deepcopy(messages)
        # 仅在序列化文本与内置结构完全一致时复用，连字段顺序也保持与非 Fast 版一致。
        instruction = _PUBLIC_INSTRUCTIONS.get(_schema_instruction_key(schema))
        if instruction is None:
            instruction = _schema_instruction(schema)
        _append_instruction(prepared, instruction)
        return prepared

    def _payload(
        self,
        stage: str,
        messages: list[dict[str, Any]],
        schema: dict[str, Any],
    ) -> dict[str, Any]:
        if self._response_format_mode == ResponseFormatMode.json_object:
            response_format: dict[str, Any] = {"type": "json_object"}
            messages = self._messages_with_schema_instruction(
                messages,
                schema,
            )
        else:
            messages = deepcopy(messages)
            response_format = {
                "type": "json_schema",
                "json_schema": {
                    "name": (
                        "prd_test_cases"
                        if stage == "case_generation"
                        else f"prd_{stage}"
                    ),
                    "strict": True,
                    "schema": schema,
                },
            }
        payload = {
            "model": self._model,
            "messages": messages,
            "response_format": response_format,
        }
        payload.update(deepcopy(self._request_options))
        return payload
