"""fast 与非 Fast 版（main 52b00ec / ForTest 0.2.19.261214001）生成逻辑一致性回归。

以下黄金期望均由 main 分支（非 Fast 版）算法在同一输入上生成并人工复核，
用于锁死分段拆分、图片分配、提示词与请求、结构化校验、重试降级、模板解析和
Excel 输出行为；fast 仅允许在不改变这些结果的前提下保留性能优化。
"""

from __future__ import annotations

import asyncio
import base64
import copy
import hashlib
import json
from pathlib import Path
from types import SimpleNamespace

import pytest
import requests
from openpyxl import load_workbook

from backend.ai.codex_provider import CodexProvider
from backend.ai.openai_compatible_provider import OpenAICompatibleProvider
from backend.ai.section_prompts import SectionPrompts, filter_components
from backend.ai.structured_clients import _validate_schema as validate_client_schema
from backend.ai.structured_schema import validate_schema
from backend.ai.types import (
    CASE_OUTPUT_SCHEMA,
    COMPONENT_OUTPUT_SCHEMA,
    IMAGE_OUTPUT_SCHEMA,
    SectionAIRequest,
    StageEvidence,
    TEST_CASE_FIELDS,
)
from backend.core.generator import TestCaseGenerator as CaseGenerator
from backend.settings.defaults import DEFAULT_PROMPTS, default_settings
from backend.settings.models import (
    AIConfiguration,
    AIConfigurationProvider,
    CodexInferenceSpeed,
    CodexRuntime,
    CodexSettings,
    OpenAICompatiblePreset,
    OpenAICompatibleSettings,
    ProviderName,
    ReasoningEffort,
    ResolvedSecrets,
    ResponseFormatMode,
    SettingsSnapshot,
)
from utils.excel_writer import CASE_COLUMNS, ExcelWriter
from utils.template_loader import TemplateLoader

_PNG_BYTES = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg=="
)
_JPEG_BYTES = b"fakejpegdata"
_CASE = dict(
    zip(
        TEST_CASE_FIELDS,
        ["模块", "用例", "前置", "1. 步骤", "结果", "P0", "功能测试", "回归", "", "TC-1", "未执行"],
    )
)


def _sha(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _golden_request(tmp_path: Path, *, images: tuple[Path, ...] | None = None) -> SectionAIRequest:
    first = tmp_path / "sample.png"
    second = tmp_path / "sample.jpg"
    first.write_bytes(_PNG_BYTES)
    second.write_bytes(_JPEG_BYTES)
    return SectionAIRequest(
        section_title="2）需求说明 > 消费逻辑调整",
        section_content="需求正文\n- 规则一\n- 规则二\n![图](https://img.example/x.png)",
        images=(first, second) if images is None else images,
        component_names=("按钮", "输入框", "弹窗"),
        field_specs={"所属模块": "模块规范", "用例名称": "名称规范"},
        component_templates={
            "按钮": [{"用例步骤": "点击", "预期结果": "生效"}],
            "输入框": [{"用例步骤": "输入", "预期结果": "显示"}],
            "弹窗": [],
        },
        prompts=copy.deepcopy(DEFAULT_PROMPTS),
    )


# ---------- 标题拆分与图片分配（黄金输出来自 main） ----------


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        (
            "前言第一行\n\n# 1）背景\n背景内容\n## 1.1 细节\n- 规则一\n- 规则二\n"
            "# 2）需求说明\n正文\n# \n### 空标题后\n### 再往后\n结束",
            [
                {"title": "1）背景", "level": 1, "content": "前言第一行\n\n背景内容"},
                {"title": "1）背景 > 1.1 细节", "level": 2, "content": "- 规则一\n- 规则二"},
                {"title": "2）需求说明", "level": 1, "content": "正文\n#"},
                {"title": "2）需求说明 > 空标题后", "level": 3, "content": ""},
                {"title": "2）需求说明 > 再往后", "level": 3, "content": "结束"},
            ],
        ),
        (
            "# 代码示例\n```python\n# 不是标题\nx=1\n```\n# 表格\n"
            "| 字段 | 说明 |\n|---|---|\n| a | b |\n"
            "# 图片 ![标题图](https://img.example/t.png)\n"
            "正文![正文图](https://img.example/b.png)\n<img src=\"https://img.example/h.png\">",
            [
                {"title": "代码示例", "level": 1, "content": "```python"},
                {"title": "不是标题", "level": 1, "content": "x=1\n```"},
                {"title": "表格", "level": 1, "content": "| 字段 | 说明 |\n|---|---|\n| a | b |"},
                {
                    "title": "图片",
                    "level": 1,
                    "content": (
                        "正文![正文图](https://img.example/b.png)\n"
                        "<img src=\"https://img.example/h.png\">"
                    ),
                    "_heading_images": ("https://img.example/t.png",),
                },
            ],
        ),
        (
            "说明\n# 一级\n内容\n## 二级A\n内容A\n### 三级\n内容3\n"
            "## 二级B\n内容B\n# 一级二\n### 三级跳\n内容跳",
            [
                {"title": "一级", "level": 1, "content": "说明\n\n内容"},
                {"title": "一级 > 二级A", "level": 2, "content": "内容A"},
                {"title": "一级 > 二级A > 三级", "level": 3, "content": "内容3"},
                {"title": "一级 > 二级B", "level": 2, "content": "内容B"},
                {"title": "一级二", "level": 1, "content": ""},
                {"title": "一级二 > 三级跳", "level": 3, "content": "内容跳"},
            ],
        ),
        (
            "# 多图\n" + "\n".join(f"![i{i}](https://img.example/{i}.png)" for i in range(7)),
            [
                {
                    "title": "多图",
                    "level": 1,
                    "content": "\n".join(f"![i{i}](https://img.example/{i}.png)" for i in range(5)),
                },
                {
                    "title": "多图（续）",
                    "level": 1,
                    "content": "\n".join(f"![i{i}](https://img.example/{i}.png)" for i in range(5, 7)),
                },
            ],
        ),
        (
            "# 长块\n" + "\n".join(f"第{i}行需求说明" for i in range(26)),
            [
                {
                    "title": "长块",
                    "level": 1,
                    "content": "\n".join(f"第{i}行需求说明" for i in range(24)),
                },
                {
                    "title": "长块（续）",
                    "level": 1,
                    "content": "第24行需求说明\n第25行需求说明",
                },
            ],
        ),
        (
            "开头  空格  \n第二行\n\n第三行",
            [
                {
                    "title": "文档名",
                    "level": 0,
                    "content": "开头  空格  \n第二行\n\n第三行",
                }
            ],
        ),
    ],
)
def test_section_splitting_matches_main_golden(text, expected):
    assert CaseGenerator._sections_for_document(text, "文档名", ()) == expected


def test_document_image_allocation_matches_main_golden():
    text = (
        "# A ![h](https://img.example/head.png)\n"
        "![m](https://img.example/text.png)\n"
        "## B\n![m](https://img.example/other.png)"
    )
    document_images = (
        "https://img.example/head.png",
        "https://img.example/other.png",
        "https://img.example/a.png",
        "https://img.example/b.png",
        "https://img.example/a.png",
        "https://img.example/c.png",
        "https://img.example/d.png",
        "https://img.example/e.png",
        "https://img.example/f.png",
        "https://img.example/g.png",
    )
    assert CaseGenerator._sections_for_document(text, "doc", document_images) == [
        {
            "title": "A",
            "level": 1,
            "content": "![m](https://img.example/text.png)",
            "_heading_images": ("https://img.example/head.png",),
            "_document_images": (
                "https://img.example/a.png",
                "https://img.example/b.png",
                "https://img.example/c.png",
            ),
        },
        {
            "title": "A > B",
            "level": 2,
            "content": "![m](https://img.example/other.png)",
            "_document_images": (
                "https://img.example/d.png",
                "https://img.example/e.png",
                "https://img.example/f.png",
                "https://img.example/g.png",
            ),
        },
    ]
    prepared = CaseGenerator._prepare_sections(text, "doc", document_images)
    assert [(group["title"], urls) for group, urls in prepared] == [
        (
            "A",
            (
                "https://img.example/head.png",
                "https://img.example/text.png",
                "https://img.example/a.png",
                "https://img.example/b.png",
                "https://img.example/c.png",
            ),
        ),
        (
            "A > B",
            (
                "https://img.example/other.png",
                "https://img.example/d.png",
                "https://img.example/e.png",
                "https://img.example/f.png",
                "https://img.example/g.png",
            ),
        ),
    ]


# ---------- 提示词与请求负载（哈希黄金来自 main） ----------


def test_rendered_prompts_and_coverage_match_main_golden(tmp_path):
    request = _golden_request(tmp_path)
    prompts = SectionPrompts(request)
    findings = ["发现一", "发现二"]
    assert _sha(prompts.image()) == "70c53d62d05d4d067b10bda2a4b59e1c20ef8c10ffc70126c0459a3a83dab5f7"
    assert _sha(prompts.components(findings)) == "fc5b28854d143494abb0be8d4731dd169a2a1ea9cda641d79a75138c6b4272c8"
    system_prompt, user_prompt = prompts.cases(findings, ["按钮", "输入框"])
    assert _sha(system_prompt) == "86677283f422606c5e2aec5dab942e411d9444e0b25f0273213d505b16a9f28f"
    assert _sha(user_prompt) == "a4bc190626770eda917442207958b498940afdbf1dae88de2160ceac227c856a"

    codex = CodexProvider(
        CodexSettings(
            runtime=CodexRuntime.sdk,
            model="gpt-5.6-luna",
            reasoning_effort=ReasoningEffort.max,
            inference_speed=CodexInferenceSpeed.fast,
            timeout_seconds=600,
            max_concurrency=1,
        ),
        api_key=None,
    )
    prepared = SectionPrompts(request, provider="Codex")
    composite = codex._composite_cli_prompt(request, prepared)
    assert _sha(composite) == "ed5dc006ffaad4dca15547651231daf888313b9cb7a586223f3bc0ddb133c901"
    assert len(composite) == 1740
    assert [codex._minimum_case_count(request, matched) for matched in ([], ["按钮"], ["按钮", "输入框", "弹窗"])] == [6, 6, 6]
    assert [_sha(codex._coverage_instruction(n)) for n in (3, 10, 55)] == [
        "b50f33426e6c27ab927321356f3505b35fa623a8133e017b63e48d6c78f8b01f",
        "4e9869e2f6ceb6d2dc6aee4e16e952c649c796a272deff6c81d2f880d481e208",
        "cd4062978186552bc0b5a3676a60a8f69af51da5d03e863bfcfa04e47b7d0432",
    ]
    assert filter_components(["按钮", "未知", "按钮", "输入框"], ("按钮", "输入框")) == ["按钮", "输入框"]


def test_codex_sdk_three_turn_prompts_match_main_golden(tmp_path):
    request = _golden_request(tmp_path)
    codex = CodexProvider(
        CodexSettings(
            runtime=CodexRuntime.sdk,
            model="gpt-5.6-luna",
            reasoning_effort=ReasoningEffort.max,
            inference_speed=CodexInferenceSpeed.fast,
            timeout_seconds=600,
            max_concurrency=1,
        ),
        api_key=None,
    )
    captured: dict[str, object] = {}

    async def fake_establish(self, codex):
        return object()

    async def fake_stage(self, thread, prompt, schema, stage, state, close_client, **kwargs):
        if isinstance(prompt, list):
            captured[stage] = {
                "texts": [getattr(item, "text", str(item)) for item in prompt],
                "schema": schema,
            }
            data = {"image_findings": ["发现一", "发现二"]}
        else:
            captured[stage] = {"prompt": prompt, "schema": schema}
            data = (
                {"matched_components": ["按钮", "未知", "按钮", "输入框"]}
                if stage == "component_matching"
                else {"test_cases": [_CASE]}
            )
        return data, StageEvidence(
            stage=stage,
            provider=self.name,
            runtime_mode="sdk",
            model=self.effective_model,
            duration_ms=1,
            retry_count=0,
            output_valid=True,
        )

    codex._establish_sdk_thread = fake_establish.__get__(codex, CodexProvider)
    codex._run_sdk_stage = fake_stage.__get__(codex, CodexProvider)
    result = asyncio.run(
        codex._run_three_turns_with_client(
            object(),
            request,
            SectionPrompts(request, provider="Codex"),
            lambda: None,
        )
    )
    assert _sha(captured["image_analysis"]["texts"][0]) == "70c53d62d05d4d067b10bda2a4b59e1c20ef8c10ffc70126c0459a3a83dab5f7"
    assert _sha(captured["component_matching"]["prompt"]) == "fc5b28854d143494abb0be8d4731dd169a2a1ea9cda641d79a75138c6b4272c8"
    assert _sha(captured["case_generation"]["prompt"]) == "4855a593ba804043998c24e8cfcdcdfa6fbd395e534d9ed1410f57f3b3d5cc01"
    assert result.matched_components == ["按钮", "输入框"]
    assert result.test_cases == [_CASE]
    for stage in ("image_analysis", "component_matching", "case_generation"):
        assert captured[stage]["schema"]["additionalProperties"] is False


class _Response:
    def __init__(self, payload, status=200):
        self._payload = payload
        self.status_code = status
        self.headers = {}

    def json(self):
        return copy.deepcopy(self._payload)

    def raise_for_status(self):
        if self.status_code >= 400:
            error = requests.HTTPError("private details")
            error.response = SimpleNamespace(status_code=self.status_code)
            raise error


def _stage_of(payload: dict) -> str:
    response_format = payload.get("response_format", {})
    if response_format.get("type") == "json_schema":
        name = response_format.get("json_schema", {}).get("name", "")
        return "image" if "image" in name else "component" if "component" in name else "case"
    text = payload["messages"][-1]["content"]
    if isinstance(text, list):
        text = "".join(part.get("text", "") for part in text if isinstance(part, dict))
    marker = "Return JSON matching this schema: "
    schema_text = text[text.find(marker):] if marker in text else text
    if '"required":["image_findings"]' in schema_text:
        return "image"
    if '"required":["matched_components"]' in schema_text:
        return "component"
    return "case"


def _provider_run(tmp_path: Path, preset, mode, *, images, script=None):
    captured = []
    responses = {
        "image": {"image_findings": ["发现一", "发现二"]},
        "component": {"matched_components": ["按钮", "未知", "按钮", "输入框"]},
        "case": {"test_cases": [_CASE]},
    }
    queue = list(script or [])

    class Session:
        def post(self, url, **kwargs):
            payload = kwargs["json"]
            stage = _stage_of(payload)
            captured.append({"url": url, "json": copy.deepcopy(payload), "stage": stage})
            if queue:
                action = queue.pop(0)
                if isinstance(action, Exception):
                    raise action
                if callable(action):
                    return action(payload)
            return _Response(
                {
                    "choices": [
                        {
                            "message": {
                                "content": json.dumps(responses[stage], ensure_ascii=False)
                            }
                        }
                    ]
                }
            )

        def close(self):
            return None

    settings = OpenAICompatibleSettings(
        preset=preset,
        base_url="https://api.example.test/v1",
        model="model-x",
        response_format_mode=mode,
        timeout_seconds=123,
        vision_enabled=True,
    )
    provider = OpenAICompatibleProvider(settings, "sk-test-secret", session=Session())
    request = _golden_request(tmp_path, images=images)
    return provider, captured, request


def _canonical_payloads(captured) -> list[dict]:
    payloads = []
    for item in captured:
        payload = copy.deepcopy(item["json"])
        for message in payload.get("messages", []):
            content = message.get("content")
            if isinstance(content, list):
                for part in content:
                    if isinstance(part, dict) and part.get("type") == "image_url":
                        url = part["image_url"]["url"]
                        prefix, data = url.split(";base64,", 1)
                        part["image_url"]["url"] = f"{prefix};base64:<len{len(data)}>"
        payloads.append({"url": item["url"], "json": payload})
    return payloads


@pytest.mark.parametrize(
    ("preset", "mode", "image_count", "expected_stages", "expected_hash"),
    [
        (
            OpenAICompatiblePreset.openai,
            ResponseFormatMode.json_schema,
            2,
            ["image", "component", "case"],
            "fdb35ea013622bc64508850db3a1e2c955bebd92ef7637295aede5ac2f610823",
        ),
        (
            OpenAICompatiblePreset.custom,
            ResponseFormatMode.json_object,
            1,
            ["image", "component", "case"],
            "5e984c3ccbcc9e7b444e38e4d067f4d28f8af5cd75f5c58950b5934967369236",
        ),
        (
            OpenAICompatiblePreset.deepseek,
            ResponseFormatMode.json_object,
            1,
            ["component", "case"],
            "4305bd636b405af1804cccec8eb31dca88063f14302a3facc41f69ba509c3f76",
        ),
        (
            OpenAICompatiblePreset.openai,
            ResponseFormatMode.json_schema,
            0,
            ["component", "case"],
            "71b7d10bf3a6e028f1b78078c58fe8ebc07be7ae51401b32995a3cd31a98eb3e",
        ),
    ],
)
def test_openai_requests_match_main_golden(
    tmp_path, preset, mode, image_count, expected_stages, expected_hash
):
    images = tuple([tmp_path / "sample.png", tmp_path / "sample.jpg"][:image_count])
    provider, captured, request = _provider_run(
        tmp_path, preset, mode, images=images
    )
    result = provider.process_section(request)
    assert [item["stage"] for item in captured] == expected_stages
    canonical = json.dumps(
        _canonical_payloads(captured),
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    )
    assert _sha(canonical) == expected_hash
    assert result.matched_components == ["按钮", "输入框"]
    assert result.test_cases == [_CASE]


def test_json_object_schema_cache_respects_schema_key_order():
    reordered = {
        "properties": copy.deepcopy(COMPONENT_OUTPUT_SCHEMA["properties"]),
        "type": "object",
        "required": ["matched_components"],
        "additionalProperties": False,
    }
    messages = OpenAICompatibleProvider._messages_with_schema_instruction(
        [{"role": "user", "content": "hello"}],
        reordered,
    )
    assert messages[0]["content"] == (
        "hello\n\nReturn JSON matching this schema: "
        + json.dumps(reordered, ensure_ascii=False, separators=(",", ":"))
        + '\nExample JSON output: {"matched_components":[]}'
    )


def test_provider_retry_and_non_retry_contract_matches_main(tmp_path):
    def bad_json(_payload):
        return _Response({"choices": [{"message": {"content": "not json"}}]})

    # 结构化输出失败一次：只在 case_generation 阶段重试并追加纠错说明。
    provider, captured, request = _provider_run(
        tmp_path,
        OpenAICompatiblePreset.openai,
        ResponseFormatMode.json_schema,
        images=(),
        script=[None, bad_json, None],
    )
    result = provider.process_section(request)
    assert [item["stage"] for item in captured] == ["component", "case", "case"]
    assert result.retry_count == 1
    retry_user = captured[-1]["json"]["messages"][-1]["content"]
    assert "Correction: Return exactly one single bare JSON object" in retry_user
    assert captured[1]["json"]["messages"][-1]["content"] != retry_user

    # HTTP 500 允许重试一次。
    fail_500 = _Response({"error": "busy"}, status=500)
    provider, captured, request = _provider_run(
        tmp_path,
        OpenAICompatiblePreset.openai,
        ResponseFormatMode.json_schema,
        images=(),
        script=[None, lambda _payload: fail_500],
    )
    result = provider.process_section(request)
    assert [item["stage"] for item in captured] == ["component", "case", "case"]
    assert result.retry_count == 1

    # HTTP 400 不重试、不降级协议模式。
    fail_400 = _Response({"error": "bad"}, status=400)
    provider, captured, request = _provider_run(
        tmp_path,
        OpenAICompatiblePreset.openai,
        ResponseFormatMode.json_schema,
        images=(),
        script=[None, lambda _payload: fail_400],
    )
    with pytest.raises(Exception, match="request failed"):
        provider.process_section(request)
    assert [item["stage"] for item in captured] == ["component", "case"]


# ---------- 结构化校验与降级黄金 ----------


def test_structured_schema_validation_matches_main_golden():
    def valid_case(**overrides):
        case = dict(zip(TEST_CASE_FIELDS, ["v"] * len(TEST_CASE_FIELDS)))
        case.update(overrides)
        return case

    samples = [
        {"test_cases": [valid_case()]},
        {"test_cases": []},
        {"test_cases": [valid_case(), valid_case()]},
        {"test_cases": [valid_case(), {**valid_case(), "extra": "x"}]},
        {"test_cases": [{key: value for key, value in valid_case().items() if key != "module"}]},
        {"test_cases": [{**valid_case(), "module": 123}]},
        {"test_cases": [{**valid_case(), "module": None}]},
        {"test_cases": [valid_case(), "bad"]},
        {"test_cases": "bad"},
        {"test_cases": [valid_case()], "extra": True},
        {"test_cases": [valid_case()]},
        [],
        {"test_cases": tuple([valid_case()])},
        {"test_cases": [valid_case(), {**valid_case(), "case_name": True}]},
    ]
    # 与 main 的逐项校验结果一致：仅 0/1/2/10 通过。
    expected = [True, True, True, False, False, False, False, False, False, False, True, False, False, False]
    assert [not _reject(validate_schema, sample, CASE_OUTPUT_SCHEMA) for sample in samples] == expected

    # 批量快速校验不能放过后续行的类型漂移，也不能误伤单行与可选字段。
    rows = [valid_case() for _ in range(100)]
    validate_schema({"test_cases": rows}, CASE_OUTPUT_SCHEMA)
    for bad in ({"priority": 1}, {"extra": "x"}, {"remark": None}):
        with pytest.raises(ValueError):
            validate_schema({"test_cases": rows + [{**valid_case(), **bad}]}, CASE_OUTPUT_SCHEMA)
    with pytest.raises(ValueError):
        validate_schema({"test_cases": rows + [{}]}, CASE_OUTPUT_SCHEMA)
    optional_schema = {
        "type": "array",
        "items": {
            "type": "object",
            "properties": {"optional": {"type": "string"}},
            "required": [],
            "additionalProperties": False,
        },
    }
    validate_schema([{}, {"optional": "ok"}], optional_schema)

    # 配置级结构化客户端沿用同一接受/拒绝边界。
    component_samples = [
        {"matched_components": ["a"]},
        {"matched_components": []},
        {"matched_components": ["a"], "extra": 1},
        {"matched_components": None},
        {"matched_components": [1]},
        {},
        {"matched_components": ["a"]},
        {"matched_components": ["a", True]},
    ]
    expected_components = [True, True, False, False, False, False, True, False]
    assert [
        not _reject(validate_client_schema, sample, COMPONENT_OUTPUT_SCHEMA)
        for sample in component_samples
    ] == expected_components
    assert IMAGE_OUTPUT_SCHEMA["required"] == ["image_findings"]


def _reject(validator, value, schema) -> bool:
    try:
        validator(copy.deepcopy(value), schema)
        return False
    except ValueError:
        return True


def _case() -> dict[str, str]:
    return {field: f"value-{field}" for field in TEST_CASE_FIELDS}


def test_router_ordered_fallback_matches_main_golden():
    from backend.ai.capability_router import CapabilityRouterProvider

    settings = default_settings()
    configurations = (
        AIConfiguration(
            id="first",
            name="主模型",
            provider=AIConfigurationProvider.openai,
            model="gpt-5.6-luna",
            base_url="https://openai.example.test/v1",
        ),
        AIConfiguration(
            id="second",
            name="备用模型",
            provider=AIConfigurationProvider.deepseek,
            model="deepseek-flash",
            base_url="https://deepseek.example.test/v1",
        ),
    )
    snapshot = SettingsSnapshot(
        settings=settings.model_copy(
            update={
                "ai": settings.ai.model_copy(
                    update={"configurations": configurations}
                )
            }
        ),
        secrets=ResolvedSecrets(
            ai_configuration_api_keys={"first": "k1", "second": "k2"}
        ),
    )
    calls = []

    class Client:
        def __init__(self, configuration):
            self.configuration = configuration

        def run_structured_stage(self, stage, _system, _user, _schema, *, images=()):
            calls.append((self.configuration.id, stage))
            if self.configuration.id == "first" and stage == "component_matching":
                raise RuntimeError("first failed")
            data = {
                "image_analysis": {"image_findings": ["按钮"]},
                "component_matching": {"matched_components": ["按钮"]},
                "case_generation": {"test_cases": [_case()]},
            }[stage]
            return data, StageEvidence(
                stage=stage,
                provider=ProviderName(self.configuration.provider.value),
                runtime_mode="http",
                model=self.configuration.model,
                duration_ms=2,
                retry_count=1,
                output_valid=True,
            )

        def close(self):
            return None

    router = CapabilityRouterProvider(snapshot, client_factory=lambda config, _key: Client(config))
    request = SectionAIRequest(
        section_title="登录",
        section_content="点击登录",
        images=(),
        component_names=("按钮",),
        field_specs={"module": "所属模块"},
        component_templates={"按钮": []},
        prompts=copy.deepcopy(DEFAULT_PROMPTS),
    )
    result = router.process_section(request)
    router.close()
    assert calls == [
        ("first", "component_matching"),
        ("second", "component_matching"),
        ("first", "case_generation"),
    ]
    assert [item.configuration_id for item in result.evidence] == ["second", "first"]
    assert result.evidence[0].detail == "按配置顺序回退 1 次"
    assert result.model == "deepseek-flash → gpt-5.6-luna"
    assert result.test_cases == [_case()]


# ---------- 模板解析与 Excel 输出黄金 ----------


def test_template_structure_matches_main_golden():
    loader = TemplateLoader("", None)
    rows = [
        ["所属模块", "用例名称", "前置条件", "测试步骤", "预期结果", "其他"],
        ["模块说明", "名称说明", "前置说明", "步骤说明", "结果说明", "其他说明"],
        [None, None, "模块A", "用例1", "步骤1", "结果1"],
        None,
        [],
        [None, None, "模块A", "用例2", "步骤2", "结果2"],
        [None, None, "模块B", "用例3", ""],
    ]
    template = {
        key: value
        for key, value in loader._structure_template(rows).items()
        if key != "updated_at"
    }
    assert template == {
        "version": "1.0",
        "source_url": "",
        "field_specs": {
            "所属模块": "模块说明",
            "用例名称": "名称说明",
            "前置条件": "前置说明",
            "测试步骤": "步骤说明",
            "预期结果": "结果说明",
            "其他": "其他说明",
        },
        "components": {
            "模块A": [
                {"用例步骤": "步骤1", "预期结果": "结果1"},
                {"用例步骤": "步骤2", "预期结果": "结果2"},
            ],
            "模块B": [{"用例步骤": "", "预期结果": ""}],
        },
    }
    # 在线 displayValues 含 null 行时仍继续解析后续组件。
    result = {"content": [{"type": "text", "text": json.dumps({"displayValues": rows})}]}
    parsed = loader._structure_template(loader._parse_template_rows(result))
    assert parsed["components"] == template["components"]
    assert parsed["field_specs"] == template["field_specs"]


def test_excel_columns_and_values_match_main_golden(tmp_path):
    assert CASE_COLUMNS == [
        "所属模块",
        "用例名称",
        "前置条件",
        "测试步骤",
        "预期结果",
        "优先级",
        "用例类型",
        "适用阶段",
        "备注",
        "用例编号",
        "执行状态",
    ]
    cases = [
        _CASE,
        {
            **_CASE,
            "test_steps": ["1. 打开页面", "2. 提交"],
            "case_name": "列表步骤",
            "case_id": "TC-002",
        },
    ]
    path = tmp_path / "output.xlsx"
    writer = ExcelWriter()
    writer.add_test_cases(cases)
    writer.write_to_excel(str(path), sheet_name="测试用例")
    workbook = load_workbook(path)
    try:
        sheet = workbook.active
        assert sheet.title == "测试用例"
        assert [cell.value for cell in sheet[1]] == CASE_COLUMNS
        # openpyxl 将空字符串保存为空单元格，与非 Fast 版一致。
        assert [cell.value for cell in sheet[2]] == [
            _CASE[field] if _CASE[field] != "" else None for field in TEST_CASE_FIELDS
        ]
        assert sheet["D3"].value == "1. 打开页面\n2. 提交"
        assert sheet["K3"].value == "未执行"
        assert sheet["A2"].alignment.wrap_text
        assert sheet["A2"].border.left.style == "thin"
        assert sheet.column_dimensions["D"].width == 50
    finally:
        workbook.close()
