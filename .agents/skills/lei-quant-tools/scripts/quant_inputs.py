"""Reject ambiguous input before looking at prices, predictions or comparison results."""
from __future__ import annotations

import argparse
import json
import math
import sys


class ResearchParser(argparse.ArgumentParser):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **{**kwargs, "allow_abbrev": False})

    def parse_args(self, args=None, namespace=None):
        words = list(sys.argv[1:] if args is None else args)
        labels = [word.partition("=")[0] for word in words if word.startswith("--")]
        if len(set(labels)) != len(labels):
            self.error("同一条件填写多次。请明确一个日期、计算范围和对照。")
        return super().parse_args(words, namespace)


def _object(pairs):
    obj = {}
    for key, value in pairs:
        if key in obj:
            raise ValueError("同一项出现多个值，无法确认原始记录。")
        obj[key] = value
    return obj


def _finite(raw):
    value = float(raw)
    if not math.isfinite(value):
        raise ValueError("输入数值无效。")
    return value


def read_record(raw: str | bytes) -> dict:
    try:
        obj = json.loads(raw, object_pairs_hook=_object, parse_float=_finite, parse_constant=_finite)
    except (RecursionError, OverflowError):
        raise ValueError("资料层数或数值超出可核对范围。") from None
    if not isinstance(obj, dict):
        raise ValueError("输入需要一份完整记录。")
    return obj
