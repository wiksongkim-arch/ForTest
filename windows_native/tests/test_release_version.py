"""日期迭代版本、旧版升级排序与 Windows 资源兼容回归。"""

import json
import subprocess
import sys
from pathlib import Path

import pytest

from windows_native.release_version import parse_release_version


@pytest.mark.parametrize("version,parts", [
    ("0.2.18", (0, 2, 18, 0)),
    ("v0.2.18.261204003", (0, 2, 18, 3)),
    ("0.2.18.261205001", (0, 2, 18, 1)),
    ("0.2.18.280229999", (0, 2, 18, 999)),
])
def test_release_version_preserves_full_version_and_maps_windows_parts(version, parts):
    parsed = parse_release_version(version)
    assert parsed.normalized == version.removeprefix("v")
    assert parsed.windows_parts == parts
    assert all(0 <= part <= 65535 for part in parts)


@pytest.mark.parametrize("older,newer", [
    ("0.2.18", "0.2.18.261204001"),
    ("0.2.18.261204003", "0.2.18.261204004"),
    ("0.2.18.261204999", "0.2.18.261205001"),
    ("0.2.18.261231999", "0.2.18.270101001"),
    ("0.2.18.261205999", "0.2.19"),
    ("0.2.18-beta.9", "0.2.18-beta.10"),
    ("0.2.18.261204003-beta.2", "0.2.18.261204003"),
])
def test_release_sort_uses_full_date_and_iteration(older, newer):
    assert parse_release_version(older).sort_key < parse_release_version(newer).sort_key


@pytest.mark.parametrize("version", [
    "0.2.18.261204000", "0.2.18.261332001", "0.2.18.260229001",
    "0.2.18.26120403", "0.2.18.2612040003", "0.2.18.3", "0.2.18.261204003.1",
    "0.2.18-beta..1", "65536.2.18", "0.2", "not-a-version",
])
def test_invalid_dates_iterations_and_native_components_are_rejected(version):
    with pytest.raises(ValueError):
        parse_release_version(version)


def test_build_metadata_cli_retains_exact_product_version():
    script = Path(__file__).resolve().parents[1] / "release_version.py"
    result = subprocess.run(
        [sys.executable, str(script), "0.2.18.261204003"],
        check=True, capture_output=True, text=True, timeout=10,
    )
    assert json.loads(result.stdout) == {
        "version": "0.2.18.261204003", "windows_parts": [0, 2, 18, 3],
        "windows_version": "0.2.18.3",
    }
