"""SDK、单模型和多模型路由共用的区块提示词。只持有当前请求的数据。"""

from __future__ import annotations

import json

from backend.ai.base import ProviderResponseError
from backend.ai.types import SectionAIRequest
from backend.settings.prompt_library import PROMPT_NAMES
from backend.settings.prompts import PromptCatalog


def filter_components(values: list[str], allowed_names: tuple[str, ...]) -> list[str]:
    """按模型返回顺序去重，名单外的组件不能进入下一轮提示词。"""

    allowed = set(allowed_names)
    return list(dict.fromkeys(value for value in values if value in allowed))


class SectionPrompts:
    def __init__(self, request: SectionAIRequest, *, provider: str = "") -> None:
        self.request = request
        self.error = f"{provider} prompt configuration is invalid." if provider else "提示词配置无效"
        try:
            # 单模型沿用先完整试渲染再调用的约定；混合路由按阶段渲染，允许跳过图片。
            if provider:
                self.templates = request.prompts
                self.preview_image = self.image()
                self.preview_components = self.components([])
                self.cases([], [])
            else:
                self.templates = {name: str(request.prompts[name]) for name in PROMPT_NAMES}
                for name, value in self.templates.items():
                    PromptCatalog.validate(name, value)
        except Exception:
            raise ProviderResponseError(self.error) from None

    def _render(self, name: str, **values: object) -> str:
        try:
            return PromptCatalog.render(name, self.templates[name], **values)
        except Exception:
            raise ProviderResponseError(self.error) from None

    def image(self) -> str:
        return self._render(
            "image_understanding",
            section_title=self.request.section_title,
            image_count=len(self.request.images),
        )

    def components(self, findings: list[str]) -> str:
        request = self.request
        requirement = (
            f"{request.section_title}\n\n{request.section_content}\n\n"
            f"{json.dumps(findings, ensure_ascii=False)}"
        )
        return self._render(
            "component_matching", requirement=requirement,
            component_names=json.dumps(request.component_names, ensure_ascii=False),
        )

    def cases(
        self, findings: list[str], matched: list[str] | tuple[str, ...], *, composite: bool = False,
    ) -> tuple[str, str]:
        """CLI 一次提交完整白名单，分步调用只携带已经匹配的模板。"""

        request = self.request
        templates = {
            name: request.component_templates[name]
            for name in matched if name in request.component_templates
        }
        system = self._render(
            "case_generation_system",
            field_specs=json.dumps(request.field_specs, ensure_ascii=False),
        )
        user = self._render(
            "case_generation_user",
            section_title=request.section_title,
            section_content=request.section_content,
            image_findings=("Derive image_findings first from the supplied images."
                            if composite else json.dumps(findings, ensure_ascii=False)),
            matched_components=("Select only from the component allowlist above."
                                if composite else json.dumps(matched, ensure_ascii=False)),
            matched_templates=json.dumps(templates, ensure_ascii=False),
        )
        return system, user
