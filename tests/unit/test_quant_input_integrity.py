"""The AI research tools must reject ambiguous examples before loading research results."""

import json
from pathlib import Path
import subprocess
import sys

import pytest

SCRIPTS = Path(__file__).resolve().parents[2] / ".agents/skills/lei-quant-tools/scripts"


def cli(command, *args):
    return subprocess.run(
        [sys.executable, "-B", str(SCRIPTS / command), *map(str, args)],
        text=True, capture_output=True, check=False, timeout=20,
    )


@pytest.mark.parametrize(
    "script,action",
    [("multiple_comparison.py", "compare-losses"), ("quant_tools.py", "mean-hac")],
)
@pytest.mark.parametrize(
    "body,reason",
    [
        ('{"a": {"value": 2, "v\\u0061lue": 3}}', "多个值"),
        ('{"observations": [{"x":3}, {"x": 2, "x": 2}]}', "多个值"),
        ('{"missing": NaN}', "输入数值无效"),
        ('{"x": 9e9999}', "输入数值无效"),
        ("[]", "一份完整记录"),
    ],
)
def test_no_last_key_wins_or_nonfinite_quantities(tmp_path, script, action, body, reason):
    source = tmp_path / "data.json"
    source.write_text(body)
    result = cli(script, action, source)
    assert result.returncode == 2 and "Traceback" not in result.stderr
    if action == "mean-hac":
        assert not result.stdout and reason in result.stderr
    else:
        response = json.loads(result.stdout)
        assert response["status"] == "rejected" and reason in response["reason"]
    assert source.read_text() == body


@pytest.mark.parametrize(
    "script,args",
    [
        ("quant_tools.py", ["candidate-preview", "absent", "--as-of", "2026-06-30", "--as-of=2026-07-01"]),
        ("quant_tools.py", ["workflow-check", "absent", "--baseline=B0", "--baseline", "B1"]),
        ("multiple_comparison.py", ["compare-workflows", "absent", "--start=2026-01-01", "--start=2026-04-01"]),
    ],
)
def test_duplicate_scope_is_rejected_before_reading_an_archive(script, args):
    result = cli(script, *args)
    assert result.returncode == 2
    assert "同一条件填写多次" in result.stderr and "Traceback" not in result.stderr
    assert not result.stdout


def test_abbreviated_date_is_not_a_distinct_second_scope():
    result = cli("quant_tools.py", "candidate-preview", "absent", "--as", "2026-06-30", "--as-of=2026-07-01")
    assert result.returncode == 2 and "--as " in result.stderr
    assert not result.stdout
