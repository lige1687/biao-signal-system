"""后端输出与新实验报告的大白话自动安检测试（与前端 plainLanguageGuard 配套形成全链路硬拦截）。"""
from __future__ import annotations

import io
from contextlib import redirect_stdout
from pathlib import Path

from lei_signal.strategy_lab.cli import main as strategy_lab_cli
from lei_signal.strategy_lab.plain_language_guard import (
    audit_markdown_report,
    check_no_engineering_chatter,
    check_plain_chinese,
    plain_state_label,
)


REPO_ROOT = Path(__file__).resolve().parents[2]


def test_plain_language_guard_catches_jargon_and_invented_codes() -> None:
    """安检器必须准确拦截金融黑话、量化英文缩写和自造字母数字代号。"""
    bad_samples = [
        "本轮 L1 检验显示 Rank IC 达到 0.04，HAC t=2.55。",
        "采用 G4 熊市闸门后，进攻腿的卡玛和夏普大幅提升。",
        "策略 C2_M1 已晋级 CANDIDATE，等待 SHADOW 观察期。",
    ]
    for sample in bad_samples:
        hits = check_plain_chinese(sample)
        assert len(hits) >= 2, f"未能拦截黑话样例: {sample}"

    clean_sample = "行业基金改成每月换一次仓，大盘跌破半年线时降到两成半仓位，最惨回撤明显变小，目前处于模拟跟盘观察中。"
    assert check_plain_chinese(clean_sample) == []
    url_only = "原始发布页：https://www.motir.go.kr/kor/article/ATCL3f49a5a8c 供溯源。"
    assert check_plain_chinese(url_only) == []
    assert plain_state_label("SHADOW") == "模拟跟盘观察中"


def test_new_experiment_report_passes_plain_language_guard() -> None:
    """新产出的实验报告必须包含大白话一句话结论，且全篇零黑话、零自造代号。"""
    report_path = REPO_ROOT / "docs/experiments/strategy-lab-four-campaigns-2026-11-24.md"
    audit = audit_markdown_report(report_path)
    assert audit["has_plain_oneliner_heading"] is True, "实验报告缺少『## 一句话结论（大白话）』小节"
    assert audit["violations"] == [], f"实验报告混入禁用黑话或自造代号：{audit['violations']}"


def test_cli_user_facing_outputs_pass_plain_language_guard() -> None:
    """面向用户的核心命令行输出（生命周期清单、周度复盘）不得出现英文状态名与黑话。"""
    for argv in (["lifecycle-status"], ["weekly-review"]):
        buf = io.StringIO()
        with redirect_stdout(buf):
            code = strategy_lab_cli(argv)
        assert code == 0
        out = buf.getvalue()
        hits = check_plain_chinese(out)
        assert hits == [], f"命令 {argv} 输出混入禁用黑话：{hits}\n原文：\n{out}"


def test_engineering_chatter_guard_blocks_build_test_and_code_filenames() -> None:
    """工程流水安检器必须拦下构建/测试播报和代码文件名，放行极简 3 点大白话汇报。"""
    bad_replies = [
        "已修改 BreadthComparison.tsx 并跑完 npm run build，构建通过。",
        "更新了 plain_language_guard.py，pytest 12条测试通过，类型检查通过。",
    ]
    for reply in bad_replies:
        hits = check_no_engineering_chatter(reply)
        assert len(hits) >= 2, f"未能拦截工程流水样例: {reply}"

    clean_reply = (
        "1. 关键动作：把图表拖动流畅度调顺了，并加上了快速跳回最新日期的按钮。\n"
        "2. 使用变化：现在触控板横向滑动更跟手，一键就能回到最右边最新一天。"
    )
    assert check_no_engineering_chatter(clean_reply) == []


def test_agents_md_stays_under_truncation_cap_and_keeps_core_rule() -> None:
    """项目根层 AGENTS.md 必须控制在 20 KB 红线内，避免超长被助手静默截断。"""
    raw = (REPO_ROOT / "AGENTS.md").read_bytes()
    assert len(raw) <= 20_000, f"AGENTS.md 体积 {len(raw)} 字节超过 20 KB 红线"
    text = raw.decode("utf-8")
    assert "零工程流水铁律" in text
    assert "清爽自然汇报" in text


def test_plain_language_guard_catches_new_jargon_and_backtick_blind_spots(tmp_path: Path) -> None:
    """新增黑话与反引号内部黑话/自造暗号/代码文件名必须被拦截，同时放行合法指针与基金代码。"""
    for term in (
        "指标出现钝化。",
        "出现期限倒挂。",
        "没有赔率垫。",
        "正在杠杆去化。",
        "收益呈右偏厚尾。",
        "用六把尺子验收。",
        "数据底座正常。",
        "情绪温度计偏高。",
        "触发门闸拦截。",
        "靠神灯找抓手。",
        "research_proxy 研究代理。",
    ):
        hits = check_plain_chinese(term)
        assert hits, f"未能拦截新增黑话或抽象比喻：{term}"

    bt_sample = (
        "## 一句话结论（大白话）\n\n"
        "本方案 `Sharpe=2.0` `L1` `SHADOW` `CAGR` `样本内` `validation.py` `PB_DD5|VC_TermNorm|to3m` 已通过。\n"
    )
    bt_hits = check_plain_chinese(bt_sample)
    matched_terms = {h["term"] for h in bt_hits}
    assert {"Sharpe", "L1", "SHADOW", "CAGR", "样本内", "validation.py", "PB_DD5|VC_TermNorm|to3m"} <= matched_terms

    md = tmp_path / "bt_bad.md"
    md.write_text(bt_sample, encoding="utf-8")
    assert audit_markdown_report(md)["passed"] is False

    clean_pointers = (
        "已对照 `SPY`、`512890` 与 `2024-01-01` 以后行情，"
        "归档于 `docs/experiments/registry.json` 与 https://example.com/path/to/report。"
    )
    assert check_plain_chinese(clean_pointers) == []

    slang_hits = check_no_engineering_chatter("已完成数据修bug并修正跨假日 jzzzl=0 漂移。")
    assert len(slang_hits) >= 2


def test_plain_language_guard_closes_unbackticked_pipe_chatter_and_pointer_disguise(tmp_path: Path) -> None:
    """未加反引号的紧凑竖线暗号、工程口癖与伪装文件后缀黑话必须拦截，且合法表格不误伤。"""
    pipe_md = tmp_path / "pipe_unbackticked.md"
    pipe_md.write_text("## 一句话结论（大白话）\n\n使用 PB_DD5|VC_TermNorm|to3m 规则。\n", encoding="utf-8")
    pipe_audit = audit_markdown_report(pipe_md)
    assert pipe_audit["passed"] is False
    assert any(v["term"] == "PB_DD5|VC_TermNorm|to3m" for v in pipe_audit["violations"])

    chatter_md = tmp_path / "chatter_report.md"
    chatter_md.write_text("## 一句话结论（大白话）\n\n已修复 jzzzl=0 数据修bug，修改了 validation.py。\n", encoding="utf-8")
    chatter_audit = audit_markdown_report(chatter_md)
    assert chatter_audit["passed"] is False
    terms = {v["term"] for v in chatter_audit["violations"]}
    assert any("jzzzl" in t.lower() for t in terms)
    assert any("bug" in t.lower() for t in terms)
    assert "validation.py" in terms

    ptr_md = tmp_path / "ptr_disguise.md"
    ptr_md.write_text("## 一句话结论（大白话）\n\n参考 `Sharpe.json` 与 `L1/C2.md`。\n", encoding="utf-8")
    ptr_audit = audit_markdown_report(ptr_md)
    assert ptr_audit["passed"] is False
    ptr_terms = {v["term"] for v in ptr_audit["violations"]}
    assert {"Sharpe", "L1", "C2"} <= ptr_terms

    table_md = tmp_path / "clean_table.md"
    table_md.write_text(
        "## 一句话结论（大白话）\n\n|项目|结果|\n|---|---|\n|宽基对比|跑赢基准|\n",
        encoding="utf-8",
    )
    assert audit_markdown_report(table_md)["passed"] is True


def test_plain_language_guard_closes_hyphen_dot_pointer_url_nospace_and_leading_pipe(tmp_path: Path) -> None:
    """连字符/点号伪装指针、URL 后紧贴中文无空格以及 | 前缀行中的紧凑暗号必须全部拦截，同时放行紧凑合法表格。"""
    for idx, snippet in enumerate([
        "参考 `Sharpe-CAGR.json` 与 `SHADOW-mode.csv`。\n",
        "参考 `L1-C2.md` 与 `docs/G4-test/CAGR-out.json`。\n",
        "参考 `Sharpe.v1.json` 与 `G4.M1.md`。\n",
        "详见https://example.org/doc，Sharpe=2.0，L1，样本内。\n",
        "| 使用 PB_DD5|VC_TermNorm|to3m 规则。\n",
        "| 策略 | PB_DD5|VC_TermNorm|to3m |\n|---|---|\n",
    ]):
        md = tmp_path / f"bypass_{idx}.md"
        md.write_text("## 一句话结论（大白话）\n\n" + snippet, encoding="utf-8")
        assert audit_markdown_report(md)["passed"] is False, f"未能拦截：{snippet}"

    compact_tbl = tmp_path / "compact_tbl.md"
    compact_tbl.write_text(
        "## 一句话结论（大白话）\n\n|col1|col2|\n|---|---|\n|val1|val2|\n",
        encoding="utf-8",
    )
    assert audit_markdown_report(compact_tbl)["passed"] is True


def test_plain_language_guard_closes_md_links_pipe_tables_and_multiword_backtick_pointers(
    tmp_path: Path,
) -> None:
    """Markdown 链接夹带、无空格无下划线紧凑竖线暗号及多词英文黑话文件名均须拦截，合法指针与紧凑表格放行。"""
    for idx, snippet in enumerate([
        "参考 [说明](Sharpe=2.0，L1，SHADOW，样本内，PB_DD5|VC_TermNorm|to3m)。\n",
        "参考 [](Sharpe=2.0，L1，样本内)。\n",
        '参考 [官网](https://example.org/doc "Sharpe=2.0 L1 样本内")。\n',
        "参考 [说明](Sharpe.json) 与 [详情](L1/C2.md)。\n",
        "| 策略|MA5|MA20|to3m |\n|---|---|\n",
        "| col1| MA5|MA20|to3m|\n|---|---|\n",
        "参考 `Vol_Crush.md` 与 `Rank_IC.json`。\n",
    ]):
        md = tmp_path / f"c7_bypass_{idx}.md"
        md.write_text("## 一句话结论（大白话）\n\n" + snippet, encoding="utf-8")
        assert audit_markdown_report(md)["passed"] is False, f"未能拦截：{snippet}"

    clean_ok = tmp_path / "c7_clean.md"
    clean_ok.write_text(
        "## 一句话结论（大白话）\n\n"
        "查看 [输出位置指针](raw/broad-pullback-vol-crush-20261206/本次输出位置.json) 与 [官网](https://example.org/doc)。\n\n"
        "|col1|col2|\n|---|---|\n|val1|val2|\n",
        encoding="utf-8",
    )
    assert audit_markdown_report(clean_ok)["passed"] is True


def test_plain_language_guard_closes_cjk_pointer_walk_forward_compact_pipe_and_file_links(
    tmp_path: Path,
) -> None:
    """中文目录指针、Walk-Forward 指针、数字/字母贴竖线紧凑暗号及 file:// 夹带均须拦截，合法指针放行。"""
    for idx, snippet in enumerate([
        "参考 [说明](raw/结果/Vol_Crush.md)。\n",
        "参考 [说明](结果/Rank_IC.json)。\n",
        "参考 [说明](结果/Walk_Forward.md)。\n",
        "参考 [说明](raw/Walk_Forward.md)。\n",
        "参考 `Walk_Forward.md`。\n",
        "|策略1|MA5|MA20|to3m|\n|---|---|\n",
        "|策略A|MA5|MA20|\n|---|---|\n",
        "|col1|MA5|MA20|to3m|\n|---|---|\n",
        "参考 [说明](file:///tmp/Sharpe.json)。\n",
        "参考 [说明](file:///tmp/Vol_Crush.md)。\n",
    ]):
        md = tmp_path / f"c9_bypass_{idx}.md"
        md.write_text("## 一句话结论（大白话）\n\n" + snippet, encoding="utf-8")
        assert audit_markdown_report(md)["passed"] is False, f"未能拦截：{snippet}"

    clean_ok = tmp_path / "c9_clean.md"
    clean_ok.write_text(
        "## 一句话结论（大白话）\n\n"
        "查看 [输出位置](raw/broad-pullback-vol-crush-20261206/本次输出位置.json) 与 [本地结果](file:///tmp/合法输出/本次输出位置.json)。\n\n"
        "|col1|col2|\n|---|---|\n|val1|val2|\n",
        encoding="utf-8",
    )
    assert audit_markdown_report(clean_ok)["passed"] is True


def test_plain_language_guard_closes_angle_title_frag_underscore_and_3col_pipe(
    tmp_path: Path,
) -> None:
    """尖括号/标题/锚点/查询参数链接、下划线多词黑话与含中文或连字符的三列紧凑表必须拦截，合法命名与表格放行。"""
    for idx, snippet in enumerate([
        "参考 [说明](<raw/Vol_Crush.md>)。\n",
        "参考 [说明](<raw/Rank_IC.json>)。\n",
        '参考 [说明](raw/Vol_Crush.md "说明")。\n',
        "参考 [说明](raw/Walk_Forward.md#top)。\n",
        "参考 [说明](raw/Rank_IC.json?v=1)。\n",
        '参考 [说明](file:///tmp/Vol_Crush.md "说明")。\n',
        "参考 [说明](file:///tmp/Vol_Crush.md#top)。\n",
        '![图](raw/Vol_Crush.md "说明")\n',
        "参考 `Vol_Crush` 与 `Rank_IC`。\n",
        "参考 `Walk_Forward`。\n",
        "参考 `Vol_Crush.txt`。\n",
        "参考 `file:///tmp/Vol_Crush.md`。\n",
        "观察到 Vol_Crush 现象。\n",
        "[说明][1]\n\n[1]: raw/Vol_Crush.md\n",
        "|MA5|MA20|说明|\n|---|---|\n",
        "|策略|MA5-1|MA20|\n|---|---|\n",
    ]):
        md = tmp_path / f"c11_gap1_{idx}.md"
        md.write_text("## 一句话结论（大白话）\n\n" + snippet, encoding="utf-8")
        assert audit_markdown_report(md)["passed"] is False, f"未能拦截：{snippet!r}"

    clean_ok = tmp_path / "c11_clean.md"
    clean_ok.write_text(
        "## 一句话结论（大白话）\n\n"
        "查看 [位置](raw/broad-pullback-vol-crush-20261206/本次输出位置.json) 与 `broad-pullback-vol-crush`。\n\n"
        "|col1|col2|\n|---|---|\n|val1|val2|\n\n"
        "|策略|说明|备注|\n|---|---|---|\n|均线|低频|正常|\n\n"
        "|2024|10|20|\n|---|---|---|\n",
        encoding="utf-8",
    )
    assert audit_markdown_report(clean_ok)["passed"] is True


def test_plain_language_guard_closes_cjk_pointer_jargon_and_cjk_ascii_filenames(
    tmp_path: Path,
) -> None:
    """链接/图片指针中的中文黑话与中英混排黑话文件名必须拦截，合法连字符任务名指针放行。"""
    for idx, snippet in enumerate([
        "参考 [结果](raw/样本内结果.md)。\n",
        "参考 [结果](raw/样本外/高赔率_钝化.json)。\n",
        "![图表](raw/样本外回测.json)\n",
        "参考 [结果](raw/结果Sharpe.md)。\n",
        "参考 `raw/结果Sharpe.md`。\n",
        "参考 [结果](raw/结果Rank_IC.md)。\n",
    ]):
        md = tmp_path / f"c13_gap1_{idx}.md"
        md.write_text("## 一句话结论（大白话）\n\n" + snippet, encoding="utf-8")
        assert audit_markdown_report(md)["passed"] is False, f"未能拦截：{snippet!r}"

    clean_ok = tmp_path / "c13_clean.md"
    clean_ok.write_text(
        "## 一句话结论（大白话）\n\n"
        "查看 [位置](raw/broad-pullback-vol-crush-20261206/本次输出位置.json) 与 `raw/broad-pullback-vol-crush-20261206/本次输出位置.json`。\n",
        encoding="utf-8",
    )
    assert audit_markdown_report(clean_ok)["passed"] is True


def test_plain_language_guard_closes_cjk_adjacent_codes_filenames_and_jzzzl(
    tmp_path: Path,
) -> None:
    """中英紧邻的内部代号、状态名、代码文件名与拼音字段名必须拦截，合法代码如 S10/C500 放行。"""
    for idx, snippet in enumerate([
        "采用L1信号检验。\n",
        "属于G4规则范畴。\n",
        "使用C2_M1方案。\n",
        "处于CANDIDATE阶段。\n",
        "进入SHADOW观察期。\n",
        "采用`L1指标`判断。\n",
        "处于`SHADOW阶段`中。\n",
        "参考 [说明](raw/L1结果.md)。\n",
        "参考 `raw/G4方案.json`。\n",
        "修改了validation.py文件。\n",
        "字段jzzzl值异常。\n",
    ]):
        md = tmp_path / f"c21_gap1_{idx}.md"
        md.write_text("## 一句话结论（大白话）\n\n" + snippet, encoding="utf-8")
        assert audit_markdown_report(md)["passed"] is False, f"未能拦截：{snippet!r}"

    clean_ok = tmp_path / "c21_clean.md"
    clean_ok.write_text(
        "## 一句话结论（大白话）\n\n"
        "参考 [说明](raw/S10与C500对比.md) 与 `S10`、`C500` 的历史表现。\n",
        encoding="utf-8",
    )
    assert audit_markdown_report(clean_ok)["passed"] is True


def test_plain_language_guard_closes_underscore_joined_codes_and_jzzzl(
    tmp_path: Path,
) -> None:
    """下划线拼接的内部代号、状态名与拼音字段名必须拦截，合法编号如 S10/C500/raw/S10_结果.md 放行。"""
    for idx, snippet in enumerate([
        "字段jzzzl_pct值异常。\n",
        "字段`nav_jzzzl`异常。\n",
        "采用`L1_score`判断。\n",
        "处于`SHADOW_mode`状态。\n",
        "采用L1_结果方案。\n",
        "采用结果_L1方案。\n",
        "处于SHADOW_1阶段。\n",
        "处于test_SHADOW状态。\n",
        "使用结果_C2_M1方案。\n",
    ]):
        md = tmp_path / f"c23_gap2_{idx}.md"
        md.write_text("## 一句话结论（大白话）\n\n" + snippet, encoding="utf-8")
        assert audit_markdown_report(md)["passed"] is False, f"未能拦截：{snippet!r}"
        assert (
            check_plain_chinese(snippet) or check_no_engineering_chatter(snippet)
        ), f"未能直接拦截：{snippet!r}"

    clean_ok = tmp_path / "c23_clean.md"
    clean_ok.write_text(
        "## 一句话结论（大白话）\n\n"
        "参考 [说明](raw/S10与C500对比.md)、`raw/S10_结果.md` 与 `S10`、`C500` 的历史表现。\n",
        encoding="utf-8",
    )
    assert audit_markdown_report(clean_ok)["passed"] is True


def test_plain_language_guard_closes_space_hyphen_jargon_cross_variants(
    tmp_path: Path,
) -> None:
    """英文多词黑话的空格与连字符交叉变体（Walk Forward、Rank-IC、Vol-Crush）必须拦截，合法连字符任务名指针放行。"""
    for idx, (snippet, expected_term) in enumerate([
        ("Walk Forward 检验结果显示净值平稳。\n", "Walk-Forward"),
        ("Rank-IC 达到 0.05，选品分化明显。\n", "Rank IC"),
        ("Vol-Crush 出现后买入宽基。\n", "Vol Crush"),
        ("参考 `Vol-Crush.md` 与 `Rank-IC.json`。\n", "Vol Crush"),
        ("参考 [说明](raw/Walk_Forward_结果.md) 与 `Walk Forward`。\n", "Walk-Forward"),
    ]):
        hits = check_plain_chinese(snippet)
        assert any(h["term"] == expected_term for h in hits), f"未能拦截：{snippet!r} -> {hits}"
        md = tmp_path / f"c65_7_{idx}.md"
        md.write_text("## 一句话结论（大白话）\n\n" + snippet, encoding="utf-8")
        assert audit_markdown_report(md)["passed"] is False

    clean_ok = tmp_path / "c65_7_clean.md"
    clean_ok.write_text(
        "## 一句话结论（大白话）\n\n"
        "查看 [位置](raw/broad-pullback-vol-crush-20261206/本次输出位置.json) 与 `broad-pullback-vol-crush`。\n",
        encoding="utf-8",
    )
    assert audit_markdown_report(clean_ok)["passed"] is True


def test_plain_language_guard_closes_mixed_script_w3_hyphen_variant(
    tmp_path: Path,
) -> None:
    """混合中英文黑话（如 W3-范式）在正文、反引号与指针中必须拦截，且不误伤连字符任务编号。"""
    for idx, snippet in enumerate([
        "本文采用W3-范式进行测算。\n",
        "参考 `W3-范式` 进行回测。\n",
        "参考 [说明](raw/W3-范式.md) 检验。\n",
    ]):
        hits = check_plain_chinese(snippet)
        assert any(h["term"] == "W3 范式" for h in hits), f"未能拦截：{snippet!r} -> {hits}"
        md = tmp_path / f"i34_w3_{idx}.md"
        md.write_text("## 一句话结论（大白话）\n\n" + snippet, encoding="utf-8")
        assert audit_markdown_report(md)["passed"] is False

    clean_ok = tmp_path / "i34_w3_clean.md"
    clean_ok.write_text(
        "## 一句话结论（大白话）\n\n"
        "查看 [位置](raw/test-w3-范式-slug/本次输出位置.json) 与 `test-w3-范式-slug`。\n",
        encoding="utf-8",
    )
    assert audit_markdown_report(clean_ok)["passed"] is True
