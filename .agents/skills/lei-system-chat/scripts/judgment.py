"""Single-case public evidence and editorial review. No implicit dispatch or file writes."""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[4]
sys.path.insert(0, str(ROOT / "src"))

from lei_signal.copilot.assistant_inputs import read_question_object  # noqa: E402
from lei_signal.copilot.decision_packet import digest, prepare, require  # noqa: E402
from lei_signal.copilot.decision_review import MODELS, assignment, compose  # noqa: E402


def execute(mode, request):
    if mode == "prepare":
        return prepare(request)
    if mode in MODELS:
        return assignment(request, mode)
    if mode == "bind":
        # The controller supplies the actual input and reply, not a renamed older response.
        require(
            set(request) == {"assignment", "reply", "execution"}
            and isinstance(request["execution"], dict)
            and set(request["execution"]) == {"model", "run_id", "status", "isolated"},
            "请从独立运行的实际记录绑定原题、原答和执行信息。",
        )
        return {
            "reply": request["reply"],
            "receipt": {
                **request["execution"],
                "assignment_digest": digest(request["assignment"]),
                "reply_digest": digest(request["reply"]),
            },
        }
    return compose(request)


def render(display):
    require(display and display.get("chart"), "本题没有选用可解释操作的原曲线，保留文字即可。")
    process = subprocess.run(
        ["node", str(ROOT / "web/scripts/render-decision.mjs")],
        cwd=ROOT / "web",
        input=json.dumps(display, ensure_ascii=False, allow_nan=False),
        text=True,
        capture_output=True,
        timeout=45,
        check=False,
    )
    require(
        process.returncode == 0 and process.stdout.startswith("<!doctype html>"),
        "本次系统图未生成，请保留已核正文。",
    )
    return process.stdout


def main():
    parser = argparse.ArgumentParser(description="核对一笔操作的公开证据，按需输出单图。")
    parser.add_argument("mode", choices=("prepare", "lead", "counter", "bind", "compose", "html"))
    mode = parser.parse_args().mode
    try:
        limit = 32_768 if mode == "prepare" else 524_288
        raw = sys.stdin.buffer.read(limit + 1)
        require(len(raw) <= limit, "本次输入过长，请只保留单一公开问题。")
        result = execute(mode, read_question_object(raw))
        if mode == "html":
            print(render(result.get("display")))
        else:
            print(json.dumps(result, ensure_ascii=False, allow_nan=False))
    except (
        OSError,
        ValueError,
        LookupError,
        TypeError,
        AttributeError,
        RuntimeError,
        ArithmeticError,
        subprocess.SubprocessError,
        ImportError,
    ) as exc:
        reason = (
            str(exc)[:180]
            if type(exc) is ValueError and str(exc)[:1] and "\u4e00" <= str(exc)[0] <= "\u9fff"
            else "本次资料、运行记录或输入格式未核清。"
        )
        print(
            json.dumps({"status": "blocked", "reason": reason}, ensure_ascii=False),
            file=sys.stderr if mode == "html" else sys.stdout,
        )
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
