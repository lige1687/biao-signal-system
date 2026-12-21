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
from lei_signal.copilot.decision_packet import digest, prepare, require, verify  # noqa: E402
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


def render(display, *, still=False):
    require(
        display and (still or display.get("chart")),
        "本题没有选用可解释操作的原曲线，保留文字即可。",
    )
    script = "render-ndx-figure.mjs" if still else "render-decision.mjs"
    if not still and "assessment" in display:
        # The single-curve exporter has a narrower public schema, with no cross-market labels.
        display = {k: value for k, value in display.items() if k != "assessment"}
    process = subprocess.run(
        ["node", str(ROOT / "web/scripts" / script)],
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
    parser.add_argument(
        "mode", choices=("prepare", "lead", "counter", "bind", "compose", "html", "png")
    )
    mode = parser.parse_args().mode
    try:
        limit = 32_768 if mode == "prepare" else 524_288
        raw = sys.stdin.buffer.read(limit + 1)
        require(len(raw) <= limit, "本次输入过长，请只保留单一公开问题。")
        request = read_question_object(raw)
        illustration = request.pop("illustration", None) if mode == "png" else None
        result = execute(mode, request)
        if mode == "png":
            from lei_signal.copilot.decision_figure import photograph, public_figure

            still = illustration is not None
            figure = (
                public_figure(result, request["packet"], illustration)
                if still
                else result.get("display")
            )
            shot = photograph(render(figure, still=still), still=still)
            verify(request["packet"])
            sys.stdout.buffer.write(shot)
            return 0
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
            file=sys.stderr if mode in ("html", "png") else sys.stdout,
        )
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
