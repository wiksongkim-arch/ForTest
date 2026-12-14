"""EIM DSL 样例与回归模拟器。"""

from __future__ import annotations

from typing import Any

from backend.eim.builder.compiler import CompiledDSL, compile_dsl
from backend.eim.models import CanonicalEvent, EIMDSL


def simulate(
    dsl: EIMDSL,
    event: CanonicalEvent | dict[str, Any],
    *,
    expected: dict[str, Any] | None = None,
    target_fields: set[str] | None = None,
) -> dict[str, Any]:
    """返回结构化证据，调用方可直接展示失败字段。"""

    sample = {"input": event, "expected": expected}
    return run_samples(dsl, [sample], target_fields=target_fields)["results"][0]


def _compare(output: dict | None, expected: dict | None) -> dict[str, Any]:
    differences: dict[str, dict[str, Any]] = {}
    if expected is not None:
        actual = output or {}
        for key in sorted(set(actual) | set(expected)):
            if actual.get(key) != expected.get(key):
                differences[key] = {"expected": expected.get(key), "actual": actual.get(key)}
    return {
        "matched": output is not None,
        "output": output,
        "passed": expected is None or not differences,
        "differences": differences,
    }


def run_samples(
    dsl: EIMDSL | CompiledDSL,
    samples: list[dict[str, Any]],
    *,
    target_fields: set[str] | None = None,
) -> dict[str, Any]:
    # 空样例仍直接返回。先校验首个事件，再编译一次，保留错误优先顺序和每条差异证据。
    compiled = dsl if isinstance(dsl, CompiledDSL) else None
    results = []
    for sample in samples:
        event = CanonicalEvent.model_validate(sample["input"])
        if compiled is None:
            compiled = compile_dsl(dsl, target_fields=target_fields)
        results.append(_compare(compiled.execute(event), sample.get("expected")))
    failed = sum(not item["passed"] for item in results)
    return {
        "passed": not failed,
        "total": len(results),
        "failed": failed,
        "results": results,
    }
