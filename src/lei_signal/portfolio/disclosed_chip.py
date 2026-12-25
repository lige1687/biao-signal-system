"""Directly disclosed chip companies and equipment. Excludes mixed and peripheral businesses."""

import re

ISSUER_CODES = {"TSM": "2330", "688981": "00981", "JP3236330001": "285A"}
_CHIP_NAMES = {
    "000660": ("海力士", "HYNIX"),
    "002371": ("北方华创", "北方華創", "NAURA"),
    "00522": ("ASMPT", "先进太平洋", "先進太平洋"),
    "00981": ("中芯国际", "中芯國際", "SMIC"),
    "09660": ("地平线", "地平線", "HORIZONROBOTICS"),
    "2330": ("台积电", "台積電", "臺積電", "積體電路製造", "TAIWANSEMICONDUCTOR", "TSMC"),
    "2454": ("联发科", "聯發科", "MEDIATEK"),
    "300567": ("精测电子", "精測電子", "PRECISIONELECTRONICS"),
    "603986": ("兆易创新", "兆易創新", "GIGADEVICE"),
    "688012": ("中微公司", "中微半导体", "AMEC"),
    "688037": ("芯源微", "KINGSEMI"),
    "688072": ("拓荆科技", "拓荊科技", "PIOTECH"),
    "688082": ("盛美上海", "盛美半导体", "ACMRESEARCH"),
    "688120": ("华海清科", "華海清科", "HWATSING"),
    "688256": ("寒武纪", "寒武紀", "CAMBRICON"),
    "688347": ("华虹", "華虹", "HUAHONG"),
    "688361": ("中科飞测", "中科飛測", "SKYVERSE"),
    "688409": ("富创精密", "富創精密", "FINECHINA"),
    "688825": ("长鑫科技", "長鑫科技", "CXMT"),
    "688981": ("中芯国际", "中芯國際", "SMIC"),
    "285A": ("铠侠", "鎧俠", "KIOXIA"),
    "ASX": ("日月光", "ASETECHNOLOGY"),
}
# Restrict this view to identified producers and equipment firms. Do not treat
# every electronics, storage hardware or optical component company as a chip maker.
_CHIPS = (
    frozenset(_CHIP_NAMES)
    | set(ISSUER_CODES)
    | {
        "NVDA",
        "INTC",
        "AMD",
        "AVGO",
        "TSEM",
        "MRVL",
        "ALAB",
        "MPWR",
        "QCOM",
        "ASML",
        "LRCX",
        "MKSI",
        "AMAT",
        "KLAC",
        "MU",
        "SNDK",
    }
)


def is_disclosed_chip(code: str, name: str) -> bool:
    """Identify listed semiconductor companies and equipment from direct stock rows."""
    ticker = code.strip().upper()
    if ticker not in _CHIPS or not name.strip():
        return False
    aliases = _CHIP_NAMES.get(ISSUER_CODES.get(ticker, ticker))
    label = re.sub(r"[\s._-]", "", name.upper())
    return aliases is None or any(alias in label for alias in aliases)
