"""按业务步骤选择并回退 AI 配置的能力路由 Provider。"""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import replace
from pathlib import Path
from threading import RLock
from typing import Any, Callable

from backend.ai.base import ProviderUnavailableError
from backend.ai.codex_provider import CodexProvider
from backend.ai.openai_compatible_provider import OpenAICompatibleProvider
from backend.ai.provider_specs import (
    PROVIDER_SPEC_BY_ID,
    normalize_ai_configuration,
    openai_compatible_preset,
    openai_compatible_request_options,
)
from backend.ai.structured_clients import (
    AnthropicStructuredClient,
    GeminiStructuredClient,
)
from backend.ai.types import (
    CASE_OUTPUT_SCHEMA,
    COMPONENT_OUTPUT_SCHEMA,
    IMAGE_OUTPUT_SCHEMA,
    ProviderHealth,
    SectionAIRequest,
    SectionAIResult,
    StageEvidence,
)
from backend.security.redaction import redact_text
from backend.settings.models import (
    AIConfiguration,
    AIConfigurationProvider,
    AIProtocol,
    CodexCLISource,
    CodexRuntime,
    CodexSettings,
    ModelSelectionMode,
    OpenAICompatibleSettings,
    ProviderName,
    SettingsSnapshot,
)
from backend.ai.section_prompts import SectionPrompts, filter_components


CodexPathResolver = Callable[[str], Path | None]
ClientFactory = Callable[[AIConfiguration, str | None], Any]


class CapabilityRouterProvider:
    """一个任务内按三条策略路由，可由不同厂商共同完成一个区块。"""

    name = ProviderName.mixed
    runtime_mode = "capability-router"

    def __init__(
        self,
        snapshot: SettingsSnapshot,
        *,
        codex_path_resolver: CodexPathResolver | None = None,
        client_factory: ClientFactory | None = None,
    ) -> None:
        self.snapshot = snapshot
        # 任务只持有一个不可变配置快照。预先建立有序索引，按需检查回退项，
        # 避免每个区块、每个步骤都探测不会被用到的本地 CLI 路径。
        self._active = {
            item.id: item for item in snapshot.settings.ai.configurations if item.deleted_at is None
        }
        self.codex_path_resolver = codex_path_resolver
        self.client_factory = client_factory
        self._clients: dict[str, Any] = {}
        self._lock = RLock()
        self._closed = False
        self._cancelled = False

    def health_check(self) -> ProviderHealth:
        usable = any(
            self._configuration_usable(item, require_vision=False)
            for item in self._active.values()
        )
        return ProviderHealth(
            ok=usable,
            provider=self.name,
            detail=(
                "AI capability configurations are ready."
                if usable
                else "No complete AI capability configuration is available."
            ),
            runtime_mode=self.runtime_mode,
        )

    def process_section(self, request: SectionAIRequest) -> SectionAIResult:
        if self._closed or self._cancelled:
            raise ProviderUnavailableError("AI 能力路由器已关闭")
        prompts = SectionPrompts(request)
        evidence: list[StageEvidence] = []
        image_findings: list[str] = []

        if request.images:
            image_prompt = prompts.image()
            image_data, image_evidence = self._run_with_fallback(
                policy_stage="image_understanding",
                evidence_stage="image_analysis",
                system_prompt="只返回符合指定结构的 JSON。",
                user_prompt=image_prompt,
                schema=IMAGE_OUTPUT_SCHEMA,
                images=request.images,
            )
            image_findings = list(image_data.get("image_findings") or [])
            evidence.append(image_evidence)

        component_prompt = prompts.components(image_findings)
        component_data, component_evidence = self._run_with_fallback(
            policy_stage="component_matching",
            evidence_stage="component_matching",
            system_prompt="只返回符合指定结构的 JSON。",
            user_prompt=component_prompt,
            schema=COMPONENT_OUTPUT_SCHEMA,
        )
        evidence.append(component_evidence)
        matched_components = filter_components(
            component_data.get("matched_components") or [], request.component_names,
        )
        system_prompt, user_prompt = prompts.cases(image_findings, matched_components)
        minimum_cases = CodexProvider._minimum_case_count(
            request,
            matched_components,
        )
        user_prompt = (
            f"{user_prompt}\n\n"
            f"{CodexProvider._coverage_instruction(minimum_cases)}"
        )
        case_data, case_evidence = self._run_with_fallback(
            policy_stage="case_generation",
            evidence_stage="case_generation",
            system_prompt=system_prompt,
            user_prompt=user_prompt,
            schema=CASE_OUTPUT_SCHEMA,
        )
        evidence.append(case_evidence)

        models = list(dict.fromkeys(item.model for item in evidence))
        return SectionAIResult(
            provider=self.name,
            runtime_mode=self.runtime_mode,
            model=" → ".join(models) or "configured-order",
            duration_ms=sum(item.duration_ms for item in evidence),
            retry_count=sum(item.retry_count for item in evidence),
            output_valid=all(item.output_valid for item in evidence),
            image_findings=image_findings,
            matched_components=matched_components,
            test_cases=list(case_data.get("test_cases") or []),
            evidence=evidence,
        )

    def _ordered_configurations(self, stage: str) -> Iterator[AIConfiguration]:
        policy = getattr(self.snapshot.settings.ai.test_case_policies, stage)
        ids = self._active if policy.mode == ModelSelectionMode.ordered else policy.configuration_ids
        for key in ids:
            item = self._active.get(key)
            if item is not None and self._configuration_usable(
                item, require_vision=stage == "image_understanding",
            ):
                yield item

    def _configuration_usable(
        self,
        configuration: AIConfiguration,
        *,
        require_vision: bool,
    ) -> bool:
        # 文本专用厂商模型（如 DeepSeek）即使旧配置残留图片开关也不能进入图片步骤。
        if require_vision and (
            not configuration.vision_enabled
            or not PROVIDER_SPEC_BY_ID[configuration.provider].vision_enabled
        ):
            return False
        if configuration.requires_api_key() and not self.snapshot.secrets.reveal_ai_configuration(configuration.id):
            return False
        if configuration.provider == AIConfigurationProvider.codex:
            if configuration.codex_cli_source == CodexCLISource.custom:
                return bool(
                    configuration.codex_cli_path
                    and Path(configuration.codex_cli_path).expanduser().is_file()
                )
            if self.codex_path_resolver is not None:
                try:
                    return self.codex_path_resolver(
                        configuration.codex_cli_version
                    ) is not None
                except Exception:
                    return False
            return True
        return bool(configuration.base_url)

    def _run_with_fallback(
        self,
        *,
        policy_stage: str,
        evidence_stage: str,
        system_prompt: str,
        user_prompt: str,
        schema: dict[str, Any],
        images: tuple[Path, ...] = (),
    ) -> tuple[dict[str, Any], StageEvidence]:
        configurations = self._ordered_configurations(policy_stage)
        failures: list[str] = []
        for index, configuration in enumerate(configurations):
            if self._cancelled:
                raise ProviderUnavailableError("AI 能力路由器已取消")
            client = self._client(configuration)
            try:
                data, evidence = client.run_structured_stage(
                    evidence_stage,
                    system_prompt,
                    user_prompt,
                    schema,
                    images=images,
                )
                detail_parts = [evidence.detail] if evidence.detail else []
                if index:
                    detail_parts.append(f"按配置顺序回退 {index} 次")
                return data, replace(
                    evidence,
                    detail="；".join(detail_parts),
                    configuration_id=configuration.id,
                    configuration_name=configuration.name,
                )
            except Exception as exc:
                failures.append(type(exc).__name__)
                self._discard_client(configuration.id)
        if not failures:
            raise ProviderUnavailableError(f"步骤 {policy_stage} 没有可用的 AI 配置")
        types = "、".join(dict.fromkeys(failures))
        raise ProviderUnavailableError(
            redact_text(
                f"步骤 {policy_stage} 的 {len(failures)} 条 AI 配置均调用失败"
                + (f"（{types}）" if types else "")
            )
        )

    def _client(self, configuration: AIConfiguration):
        with self._lock:
            existing = self._clients.get(configuration.id)
            if existing is not None:
                return existing
            key = (
                self.snapshot.secrets.reveal_ai_configuration(configuration.id)
                if configuration.requires_api_key()
                else None
            )
            client = (
                self.client_factory(configuration, key)
                if self.client_factory is not None
                else self._create_client(configuration, key)
            )
            self._clients[configuration.id] = client
            return client

    def run_configuration_stage(
        self,
        configuration_id: str,
        *,
        stage: str,
        system_prompt: str,
        user_prompt: str,
        schema: dict[str, Any],
        images: tuple[Path, ...] = (),
    ) -> tuple[dict[str, Any], StageEvidence]:
        """按明确配置执行通用结构化步骤，供 EIM 等非用例业务安全复用。"""

        configuration = self._active.get(configuration_id)
        if configuration is None or not self._configuration_usable(
            configuration,
            require_vision=bool(images),
        ):
            raise ProviderUnavailableError("指定 AI 配置不存在或不可用")
        data, evidence = self._client(configuration).run_structured_stage(
            stage,
            system_prompt,
            user_prompt,
            schema,
            images=images,
        )
        return data, replace(
            evidence,
            configuration_id=configuration.id,
            configuration_name=configuration.name,
        )

    def _create_client(
        self,
        configuration: AIConfiguration,
        api_key: str | None,
    ):
        if configuration.protocol == AIProtocol.codex:
            if configuration.codex_cli_source == CodexCLISource.custom:
                cli_path = configuration.codex_cli_path
            elif self.codex_path_resolver is not None:
                resolved = self.codex_path_resolver(
                    configuration.codex_cli_version
                )
                cli_path = str(resolved) if resolved is not None else None
            else:
                cli_path = None
            return CodexProvider(
                CodexSettings(
                    runtime=CodexRuntime.auto,
                    model=configuration.model,
                    reasoning_effort=configuration.reasoning_effort,
                    inference_speed=configuration.inference_speed,
                    timeout_seconds=configuration.timeout_seconds,
                    max_concurrency=configuration.max_concurrency,
                    cli_path=cli_path,
                    use_dedicated_api_key=False,
                ),
                api_key=None,
            )
        if configuration.protocol == AIProtocol.anthropic:
            return AnthropicStructuredClient(configuration, api_key)
        if configuration.protocol == AIProtocol.gemini:
            return GeminiStructuredClient(configuration, api_key)
        # 兼容旧版迁移遗留的 JSON Schema 或图片开关，确保发送给厂商的参数与官方能力一致。
        effective = normalize_ai_configuration(configuration)
        provider = OpenAICompatibleProvider(
            OpenAICompatibleSettings(
                preset=openai_compatible_preset(effective.provider),
                base_url=effective.base_url,
                model=effective.model,
                response_format_mode=effective.response_format_mode,
                timeout_seconds=min(effective.timeout_seconds, 900),
                vision_enabled=effective.vision_enabled,
            ),
            api_key,
            request_options=openai_compatible_request_options(effective),
        )
        provider.name = ProviderName(effective.provider.value)
        return provider

    def _discard_client(self, configuration_id: str) -> None:
        with self._lock:
            client = self._clients.pop(configuration_id, None)
        if client is not None:
            try:
                client.close()
            except Exception:
                pass

    def cancel(self) -> None:
        self._cancelled = True
        with self._lock:
            clients = list(self._clients.values())
        for client in clients:
            try:
                client.cancel()
            except Exception:
                pass

    def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        with self._lock:
            clients = list(self._clients.values())
            self._clients.clear()
        for client in clients:
            try:
                client.close()
            except Exception:
                pass
