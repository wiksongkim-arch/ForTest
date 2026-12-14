"""统一校验本地支持的结构化输出子集，拒绝缺字段、多余字段和类型漂移。"""

from typing import Any


def validate_schema(value: Any, schema: dict[str, Any]) -> None:
    expected_type = schema.get("type")
    if expected_type == "object":
        if type(value) is not dict:
            raise ValueError("expected object")
        properties = schema.get("properties", {})
        required = schema.get("required", [])
        if any(name not in value for name in required):
            raise ValueError("missing required property")
        if schema.get("additionalProperties") is False:
            if any(name not in properties for name in value):
                raise ValueError("unexpected property")
        for name, nested in value.items():
            property_schema = properties.get(name)
            if property_schema is not None:
                validate_schema(nested, property_schema)
        return
    if expected_type == "array":
        if type(value) is not list:
            raise ValueError("expected array")
        item_schema = schema.get("items")
        if item_schema is not None:
            # 多行用例都是固定列的字符串对象。对整批只分析一次字段约束，
            # 仅在严格等价时走快速校验；异常输入仍由下面的递归分支按原顺序报错。
            if len(value) > 1 and item_schema.get("type") == "object":
                fields = item_schema.get("properties") or {}
                if (
                    item_schema.get("additionalProperties") is False
                    and fields.keys() == set(item_schema.get("required") or ())
                    and all(isinstance(spec, dict) and spec.get("type") == "string" for spec in fields.values())
                    and all(
                        type(row) is dict and row.keys() == fields.keys()
                        and all(type(text) is str for text in row.values())
                        for row in value
                    )
                ):
                    return
            for item in value:
                validate_schema(item, item_schema)
        return
    if expected_type == "string":
        if type(value) is not str:
            raise ValueError("expected string")
        return
    raise ValueError("unsupported schema")
