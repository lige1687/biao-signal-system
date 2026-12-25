"""Turn-guard (prompt-cache safe) and tool-guard (drift + conflict dual-check) logic."""
from __future__ import annotations

import hashlib
import re
import shlex
from datetime import datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any

from lei_signal.research.coord_taxonomy import (
    CONFLICT_SCORE_THRESHOLD,
    NormalizedSlots,
    are_directions_opposite,
    are_signals_disjoint,
    are_universes_disjoint,
    describe_signal,
    describe_universe,
    extract_synonym_groups_and_tokens,
    normalize_research_slots,
    normalize_universe,
    score_topic_overlap,
    slots_from_key,
)
from lei_signal.strategy_lab.knowledge_base import DEFAULT_ACTIVE_BOARD_RELATIVE, DEFAULT_KB_RELATIVE

if TYPE_CHECKING:
    from lei_signal.research.coordinator import ResearchCoordinator

MAX_TURN_INJECT_ITEMS = 3
MAX_TURN_INJECT_CHARS = 360
MAX_TODO_SAVE_INJECT_CHARS = 220
MAX_TODO_LIST_ITEMS = 5
MAX_ACTION_CONTENT_CHARS = 1024
MAX_TEMP_SCRIPT_READ_BYTES = 4096
REFUTED_EXACT_SCORE_THRESHOLD = 62.0

_TODO_SAVE_RE = re.compile(
    r"(?:留(?:一?[个条]|一下|下)?\s*(?:todo|待办)|记(?:一?[个条]|一下|下|进|入)?\s*(?:todo|待办)|"
    r"写(?:进|入)\s*(?:todo|待办)|加(?:一?[个条]|进)?\s*(?:todo|待办))",
    re.IGNORECASE,
)
_TODO_SAVE_EXCLUDE_RE = re.compile(
    r"(?:(?:怎么|如何|为什么|为啥|啥时候|要不要|是否需要)\s*(?:留|记|写|加)(?:一?[个条]|一下|下|进|入)?\s*(?:todo|待办)|"
    r"(?:留|记|写|加)(?:一?[个条]|一下|下|进|入)?\s*(?:todo|待办).{0,6}(?:是什么|什么意思|怎么用|规范|机制|逻辑|写在哪|放哪|写到哪)|"
    r"(?:代码|源码|注释|正则|regex|单测|单元测试|pytest|\.(?:py|tsx?|jsx?)).*(?:todo|待办)|"
    r"(?:todo|待办)的?\s*(?:注释|正则|单测|单元测试|钩子|hook|代码|逻辑))",
    re.IGNORECASE,
)
_TODO_QUERY_RE = re.compile(
    r"(?:(?:有哪些|有什么|还有什么|查一?下|查看|看一?下|看看|列出|接续|接着做|继续做).*(?:todo|待办|下一步|做到哪|进度)|"
    r"(?:^|\s)(?:todo|待办)(?:清单|列表|有哪些|有什么)?[？?]?$|"
    r"接下来(?:做什么|干什么|怎么做))",
    re.IGNORECASE,
)
_TODO_QUERY_EXCLUDE_RE = re.compile(
    r"(?:(?:代码|源码|注释|正则|regex|单测|单元测试|pytest|\.(?:py|tsx?|jsx?)).*(?:todo|待办|进度)|"
    r"(?:todo|待办)的?\s*(?:注释|正则|单测|单元测试|钩子|hook|代码|逻辑)|"
    r"(?:下载|安装|构建|编译|打包|部署|上传|备份|同步|刷新|跑完).{0,4}进度)",
    re.IGNORECASE,
)
_TODO_PINNED_ITEM_RE = re.compile(r"^-\s+\*{0,2}(\[TODO-[^\]]+\])\*{0,2}\s*(.*)$", re.IGNORECASE)
_TODO_UNCHECKED_RE = re.compile(r"^-\s+\[\s\]\s+(.+)$")
_VOLATILE_ISO_DATE_RE = re.compile(r"(?<![0-9])\d{4}-\d{2}-\d{2}(?![0-9])")
_VOLATILE_CLOCK_RE = re.compile(r"(?<![0-9])\d{1,2}:\d{2}(?::\d{2})?(?![0-9])")
_TODO_SAVE_INJECT_TEXT = (
    "[留待办规范]\n"
    "新待办必须写入 docs/ops/work-progress/active-board.md 的「## 0. 置顶大待办」"
    "（统一用 - **[TODO-...]** 格式，勿只藏在子目录）；"
    "已结案研究或基建须同步调用 research_close 回写防重底账。"
)

_UI_OR_DEV_TASK_RE = re.compile(
    r"(?:按钮|样式|字体|配色|布局|间距|对齐|前端|组件|css|tsx|jsx|页面.*(?:改|调|修|加个|样式|报错|卡顿)|"
    r"git\s+(?:status|diff|log|commit|branch)|重启服务|提交代码|跑.*单测|\bpytest\b|单测|接口报错|"
    r"修一下.*(?:界面|页面|排版|样式|显示)|改小一点|调淡一点|调大一点)",
    re.IGNORECASE,
)
_PLAIN_LOOKUP_RE = re.compile(
    r"(?:多少钱|多少[？?]?$|现价|最新价|收盘价|今天涨|今天跌|涨幅多少|跌幅多少|净值是多少|"
    r"溢价(?:率)?(?:是多少|多少)|折溢价(?:是多少|多少)|费率(?:是多少|多少|怎么算)?|管理费|托管费|"
    r"限购(?:多少|了吗|额度)?|行情怎么样|什么是|什么意思|怎么理解|解释一下|"
    r"(?:查一下|帮我查下|看看|问下).*(?:价|净值|行情|溢价|费率|限购|分红|持仓|余额))",
    re.IGNORECASE,
)
_STRONG_RESEARCH_VERB_RE = re.compile(
    r"(?:回测|做个?实验|跑个?实验|深度研究|deep\s*research|验证.*(?:策略|规则|信号|因子|机会|增量|效果)|"
    r"研究.*(?:策略|规则|信号|因子|周期|模型|择时|定投)|新开.*研究|开题|论文核对|过拟合体检|防过拟合)",
    re.IGNORECASE,
)
_RESEARCH_INTENT_RE = re.compile(
    r"(?:研究|实验|回测|验证|深度研究|deep\s*research|notebooklm|因子|策略|择时|定投|月投|"
    r"止盈|止损|再平衡|资产配置|股债利差|信用利差|市场宽度|宽度极值|估值分位|波动率|波动预测|"
    r"盈利修订|盈利预期|景气拐点|周期底部|两融|融资余额|融资盘|选基|主动基|指增|指数增强|换基|"
    r"反例|过拟合|闭卷|开题|分批买|一次买|一次加买|加仓|减仓|暂停定投|停止定投|抄底|均线|半年线|"
    r"筹码峰|宏观周期|景气分化|企业分红|派息|汇率缓冲|论文核对)",
    re.IGNORECASE,
)

_READ_ONLY_TOOLS = frozenset({
    "read_file", "view_file", "view_file_outline", "view_code_item",
    "grep_search", "find_by_name", "list_dir", "read", "grep", "glob", "ls",
    "search_web", "research_claim", "research_close",
    "read_board", "post_message", "swarm_wait", "list_resources", "read_resource",
})
_FILE_WRITE_TOOLS = frozenset({
    "write_file", "edit_file", "write", "edit", "multiedit",
    "replace_file_content", "multi_replace_file_content", "write_to_file",
    "apply_patch", "notebookedit", "file_change", "code_action",
})
_SHELL_TOOLS = frozenset({"run_command", "bash", "shell", "shell_exec", "exec_command", "terminal", "cmd"})
_SUBAGENT_TOOLS = frozenset({"invoke_subagent", "subagent", "spawn_agent", "agent"})

_GLOBAL_PROTECTED_CORE_FILES: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("strategy-lab-knowledge.v1.json", re.compile(r"(?:^|[\\/])strategy-lab-knowledge\.v1\.json$", re.IGNORECASE)),
    ("holdout_seals.json", re.compile(r"(?:^|[\\/])holdout_seals\.json$", re.IGNORECASE)),
    ("dr-wait-queue.json", re.compile(r"(?:^|[\\/])dr-wait-queue\.json$", re.IGNORECASE)),
)
_REGISTRY_CORE_RE = re.compile(r"(?:^|[\\/])docs[\\/]experiments[\\/]registry\.json$", re.IGNORECASE)
_SHELL_WRITE_OP_RE = re.compile(
    r"(?:(?:^|[^0-9]|(?<![0-9])1)>>?\s*(?!/dev/null\b)|\btee\b|\bsed\s+-i|\bperl\s+-i|\bcp\b|\bmv\b|\brm\b|"
    r"write_text|write_bytes|json\.dump|open\([^)]*['\"][wa+]|truncate\s)",
    re.IGNORECASE,
)
_SAFE_SHELL_SEGMENT_RE = re.compile(
    r"^\s*(?:cd\b|pytest\b|python3?\s+-m\s+pytest\b|python3?\s+[^\s]*check_repo_hygiene\.py\b|"
    r"git\s+(?:status|diff|log|show|branch)\b|ls\b|cat\b|head\b|tail\b|wc\b|rg\b|grep\b|find\b|"
    r"npm\s+(?:run\s+build|test)\b|node\s+--test\b|ruff\b|mypy\b|curl\b)",
    re.IGNORECASE,
)
_DR_SUBMIT_CMD_RE = re.compile(
    r"(?:lowcost_runner\.py|dr_lowcost(?:\.py)?)\b.*(?:--task(?:=|\s+)submit\b|\bsubmit\b)",
    re.IGNORECASE,
)
_EXPERIMENT_CMD_RE = re.compile(
    r"(?:python3?\s+(?:[^\s]*scripts/(?:run_[\w-]+\.py|[\w-]*backtest[\w-]*\.py|[\w-]*experiment[\w-]*\.py|"
    r"timing_scorecard\.py|retail_mania_backtest\.py)|[^\s]*docs/experiments/raw/[^\s]+\.py)|"
    r"python3?\s+-m\s+lei_signal\.strategy_lab\s+(?:run|backtest|sweep|experiment)\b)",
    re.IGNORECASE,
)
_EXPERIMENT_DOC_RE = re.compile(r"(?:^|[\\/])docs[\\/]experiments[\\/]([^\\/]+\.md)$", re.IGNORECASE)
_EXPERIMENT_INDEX_FILES = frozenset({"index.md", "experience-index.md", "readme.md"})
_GEMINI_DR_SUBMIT_RE = re.compile(
    r"(?:deep\s*research|深度研究|开始研究|\bsubmit\b|发题|新建.*研究)",
    re.IGNORECASE,
)
_GEMINI_READONLY_RE = re.compile(
    r"(?:batch_status|只读核查|readbatch|getfinal|仅查状态|status\s*check)",
    re.IGNORECASE,
)

# Inline python / heredoc / temp-script backtest detection
_PYTHON_BIN_RE = r"(?:(?:[^\s'\"]+[\\/])?python(?:3(?:\.\d+)?)?)"
_PYTHON_INLINE_C_RE = re.compile(rf"(?:^|\s){_PYTHON_BIN_RE}\s+(?:-[A-Za-z]+\s+)*-c\s+(.+)$", re.IGNORECASE | re.DOTALL)
_PYTHON_HEREDOC_LINE_RE = re.compile(
    rf"(?:^|\s){_PYTHON_BIN_RE}(?:\s+[^\n<>|;]*?)?\s+<<-?\s*(?:'([A-Za-z0-9_]+)'|\"([A-Za-z0-9_]+)\"|\\?([A-Za-z0-9_]+))",
    re.IGNORECASE,
)
_SHELL_HEREDOC_TO_PY_RE = re.compile(
    r"(?:cat|tee)\b[^\n]*?(?:>{1,2}\s*['\"]?([^\s'\"]+\.py)['\"]?|\s+['\"]?([^\s'\"]+\.py)['\"]?)[^\n]*<<-?\s*"
    r"(?:'([A-Za-z0-9_]+)'|\"([A-Za-z0-9_]+)\"|\\?([A-Za-z0-9_]+))"
    r"|<<-?\s*(?:'([A-Za-z0-9_]+)'|\"([A-Za-z0-9_]+)\"|\\?([A-Za-z0-9_]+))[^\n]*>{1,2}\s*['\"]?([^\s'\"]+\.py)['\"]?",
    re.IGNORECASE,
)
_PYTHON_EXEC_PY_RE = re.compile(
    rf"(?:^|\s){_PYTHON_BIN_RE}\s+(?:-[A-Za-z]+\s+)*['\"]?([^\s'\"]+\.py)['\"]?",
    re.IGNORECASE,
)
_TEMP_OR_SCRATCH_PY_RE = re.compile(
    r"(?:^(?:/private)?/(?:tmp|var/tmp)/|(?:^|[\\/])scratch[\\/]|(?:^|[\\/])docs[\\/]experiments[\\/]raw[\\/]|"
    r"(?:^|[\\/])(?:tmp_|temp_|adhoc_|scratch_))[^/\\]*\.py$",
    re.IGNORECASE,
)
_DEV_CODE_DIR_RE = re.compile(r"(?:^|[\\/])(?:src|tests|web|configs)[\\/]", re.IGNORECASE)
_TEMP_SCRIPT_BACKTEST_NAME_RE = re.compile(
    r"(?:backtest|back_test|bt_|_bt\.|experiment|exp_|sweep|scorecard|sharpe|drawdown|cagr|dca_sim|sim_strategy|回测|实验)",
    re.IGNORECASE,
)
_EXPLICIT_LEI_DATA_REF_RE = re.compile(
    r"(?:lei-signal-lab|\.lei_signal_lab|lei_signal|strategy_lab|lab\.db|docs[\\/]experiments)",
    re.IGNORECASE,
)
_INLINE_DATA_ANCHOR_RE = re.compile(
    r"(?:lab\.db|lei_signal|strategy_lab|daily_bars|etf_bars|index_bars|price_bars|market_bars|"
    r"sqlite3|duckdb|read_sql|read_parquet|read_csv|\bpandas\b|\bpd\.|\bnumpy\b|\bnp\.|"
    r"yfinance|akshare|efinance|tushare|data_cache|docs[\\/]experiments|\.lei_signal_lab)",
    re.IGNORECASE,
)
_INLINE_BACKTEST_STRONG_RE = re.compile(
    r"(?:\bbacktest(?:s|ing|er)?\b|\bback_test\b|\brun_backtest\b|\bmax_?dd\b|\bmax_?drawdown\b|\bdrawdown\b|"
    r"\bsharpe\b|\bcagr\b|\bcalmar\b|\bsortino\b|\bwin_?rate\b|\bhit_?rate\b|\bequity_?curve\b|"
    r"\bcum_?ret(?:urn)?\b|\bannual(?:ized)?_?ret(?:urn)?\b|\bexcess_?ret(?:urn)?\b|\brank_?ic\b|\bicir\b|"
    r"\bwalk_?forward\b|\bholdout\b|\bout_of_sample\b|\boos_\w+|\bdca_?sim\b|\brebalance\b|"
    r"回测|最大回撤|夏普|卡玛|年化收益|年均收益|超额收益|胜率|净值曲线|资金曲线|样本外|"
    r"过拟合体检|防过拟合|滚动盲考|闭卷|定投模拟|择时模拟|策略收益|组合收益|策略对比)",
    re.IGNORECASE,
)
_INLINE_BACKTEST_COMBO_A_RE = re.compile(
    r"(?:\bstrategy\b|\bsignal\b|\btiming\b|\bfactor\b|\bdca\b|\bma(?:20|50|60|120|200|250)\b|"
    r"半年线|定投|月投|择时|止盈|止损|加仓|减仓|暂停定投|停止定投|因子|轮动|策略)",
    re.IGNORECASE,
)
_INLINE_BACKTEST_COMBO_B_RE = re.compile(
    r"(?:\.cumprod\s*\(|\.cummax\s*\(|\bequity\b|\bportfolio_val\w*|\bnav_curve\b|\btotal_ret(?:urn)?\b|"
    r"\bann_ret\w*|\bcash\s*[\+\-\*]=|\bshares\s*[\+\-\*]=|\bpositions?\s*[\[\=]|"
    r"累计收益|组合净值|收益曲线|持仓收益|回撤)",
    re.IGNORECASE,
)

# Subagent research-intent detection (strictly avoids ordinary code/debug/UI/audit/readonly tasks)
_SUBAGENT_NEGATED_EXEC_RE = re.compile(
    r"(?:不|不要|别|勿|无需|不用|禁止|避免|并非)\s*(?:再)?(?:跑|做|执行|开展|启动|发起|新建|提交|写|进行).{0,10}"
    r"(?:新)?(?:回测|实验|深度研究|deep\s*research|实验报告|研究)",
    re.IGNORECASE,
)
_SUBAGENT_STRONG_EXEC_RE = re.compile(
    r"(?:(?:跑|做|执行|开展|启动|发起|新建|提交|独立做|帮忙跑)(?!.{0,12}脚本.{0,10}(?:报错|失败|异常|bug|原因)).{0,22}"
    r"(?:回测|历史测试|实验|深度研究|deep\s*research|因子研究|策略研究|策略验证|过拟合体检)|"
    r"(?:写|产出|生成).{0,12}实验报告|"
    r"(?:深度研究|deep\s*research).{0,16}(?:发题|立项|专题|调研|submit)|"
    r"(?:独立|专题|发散)?研究.{0,18}(?:策略|因子|择时|定投|周期|回测|信号|指标|模型)|"
    r"验证.{0,22}(?:(?:投资|交易|择时|定投|轮动|选基|选股|资产配置|仓位)?策略|量化因子|因子|择时|定投|月投|"
    r"周期拐点|景气拐点|是否跑赢|历史胜率|超额收益|回撤效果|实盘增量|历史增量)|"
    r"\b(?:run|execute|launch)\s+[^\n]{0,24}(?:backtest|experiment|deep\s*research)\b|"
    r"\brun_backtest\b)",
    re.IGNORECASE,
)
_SUBAGENT_ANALYSIS_VERB_RE = re.compile(
    r"(?:独立调研|调研|评估|测算|算一下|计算|统计|回测|分析|验证|对比|复盘|挖掘|探索|跑一轮|跑一下)",
    re.IGNORECASE,
)
_SUBAGENT_QUANT_CUE_RE = re.compile(
    r"(?:lab\.db|胜率|最大回撤|夏普|年化收益|年均收益|超额收益|历史收益|买点|卖点|样本外|净值曲线|收益曲线|回测)",
    re.IGNORECASE,
)
_SUBAGENT_READONLY_OR_DEV_RE = re.compile(
    r"(?:batch_status|只读核查|只读查|仅查状态|仅查阅|不跑.{0,8}(?:实验|回测)|"
    r"代码审计|code\s*review|审阅.*代码|核查.*(?:代码|代码漏洞|边界逻辑|路由逻辑|接口逻辑)|"
    r"(?:排查|修复|修一下|定位|解决|调试).{0,28}(?:bug|报错|异常|除零|单测|单元测试|失败|样式|接口|路由|查询|慢|卡顿|崩溃|lint|边界问题|代码问题|组件|页面|断档|配色)|"
    r"优化.{0,20}(?:查询|接口|路由|性能|耗时|代码|前端|组件|页面|样式|sql|索引|渲染|加载)|"
    r"(?:重构|修改|更新).{0,28}(?:代码|路由|接口|前端|组件|页面|样式|配色|配置|单测|类型注解|\.(?:py|tsx?|jsx?|css|json|mjs))|"
    r"(?:补齐|补充|编写|写|加|跑).{0,16}(?:单测|单元测试|集成测试|回归测试|端到端测试|测试用例|组件|页面|接口文档|开发文档|说明文档|代码文档|部署文档|readme|接口|类型注解|类型定义)|"
    r"截图验证|只修代码|不改.{0,6}数据|不要改动数据|"
    r"(?:^|[\s（(])/(?:api|mcp)/|"
    r"(?:^|[\s（(])(?:src|tests|web)/[^\s]+\.(?:py|tsx?|jsx?|css|mjs)|"
    r"\b(?:pytest|refactor|debug|fix\s+bug|unit\s*test|lint|mypy|ruff)\b)",
    re.IGNORECASE,
)
_BACKTEST_SETUP_NOISE_RE = re.compile(
    r"(?:(?:交易|双边|单边|申赎|手续|滑点|佣金|冲击|考虑|扣除|含|计入|设置|假设).{0,6}费率|"
    r"费率\s*[=:：]?\s*\d|"
    r"(?:年化|历史|滚动|下行|上行|组合|策略|收益|实现|统计|计算|评估|对比).{0,6}波动率|"
    r"(?:最大回撤|年化收益|夏普|卡玛).{0,8}波动率|"
    r"波动率.{0,8}(?:最大回撤|夏普|卡玛))",
    re.IGNORECASE,
)

_CODE_CONTROL_NOISE_RE = re.compile(
    r"\b(?:sys\.exit|os\._exit|exit|SystemExit|raise|return|import|from|def|class|print|sqlite3|connect|"
    r"execute|fetchall|fetchone|pandas|numpy|DataFrame|Series|SELECT|FROM|WHERE|ORDER|GROUP|LIMIT|DESC|ASC)\b",
    re.IGNORECASE,
)
_DR_BOILERPLATE_RE = re.compile(
    r"(?:https?://\S+|[^\s]*lowcost_runner\.py|[^\s]*dr_lowcost(?:\.py)?|\bbrief\b|--task(?:=|\s+)\S+|"
    r"--host(?:=|\s+)\S+|--topic(?:=|\s+)|--query(?:=|\s+)|--prompt(?:=|\s+)|--reserve\b|"
    r"\bsubmit\b|\bdeep\s*research\b|深度研究|新建|发起|启动|开始研究|点击|浏览器|bb-browser|专题|任务)",
    re.IGNORECASE,
)


def clip_text(text: str, limit: int) -> str:
    clean = re.sub(r"\s+", " ", str(text or "")).strip()
    if len(clean) <= limit:
        return clean
    return clean[: max(1, limit - 1)].rstrip() + "…"


def is_research_workspace(workspace: str, repo_root: Path) -> bool:
    ws = str(workspace or "").strip()
    if not ws:
        return True
    ws_path = Path(ws).expanduser().resolve(strict=False)
    if ws_path == repo_root or repo_root in ws_path.parents:
        return True
    if "lei-signal-lab" in str(ws_path).lower():
        return True
    if (ws_path / DEFAULT_KB_RELATIVE).is_file():
        return True
    return False


def _targets_lei_path(raw_path: str, repo_root: Path) -> bool:
    cleaned = str(raw_path or "").strip()
    if not cleaned:
        return False
    low = cleaned.lower()
    if "lei-signal-lab" in low or ".lei_signal_lab" in low or "lei-review" in low:
        return True
    p = Path(cleaned).expanduser()
    if p.is_absolute():
        resolved = p.resolve(strict=False)
        return resolved == repo_root or repo_root in resolved.parents
    return False


def is_research_prompt(prompt: str) -> bool:
    text = str(prompt or "").strip()
    if len(text) < 4:
        return False
    if _UI_OR_DEV_TASK_RE.search(text) and not re.search(
        r"(?:回测|深度研究|deep\s*research|做个?实验|跑个?实验)", text, re.IGNORECASE
    ):
        return False
    if _PLAIN_LOOKUP_RE.search(text) and not _STRONG_RESEARCH_VERB_RE.search(text):
        return False
    if _STRONG_RESEARCH_VERB_RE.search(text):
        return True
    return bool(_RESEARCH_INTENT_RE.search(text))


def _coerce_command(raw: Any) -> str:
    if isinstance(raw, (list, tuple)):
        return shlex.join(str(x) for x in raw if x is not None).strip()
    return str(raw or "").strip()


def _split_shell_segments(cmd: str) -> list[str]:
    """Split a shell command into individual chained segments on unquoted &&, ||, ;, |, or newlines."""
    segments: list[str] = []
    buf: list[str] = []
    quote: str | None = None
    i = 0
    n = len(cmd)
    while i < n:
        ch = cmd[i]
        if quote:
            buf.append(ch)
            if ch == "\\" and quote == '"' and i + 1 < n:
                i += 1
                buf.append(cmd[i])
            elif ch == quote:
                quote = None
            i += 1
            continue
        if ch in ("'", '"'):
            quote = ch
            buf.append(ch)
            i += 1
            continue
        if ch == "\\" and i + 1 < n:
            buf.append(ch)
            buf.append(cmd[i + 1])
            i += 2
            continue
        if ch in (";", "\n"):
            seg = "".join(buf).strip()
            if seg:
                segments.append(seg)
            buf.clear()
            i += 1
            continue
        if ch == "&" and i + 1 < n and cmd[i + 1] == "&":
            seg = "".join(buf).strip()
            if seg:
                segments.append(seg)
            buf.clear()
            i += 2
            continue
        if ch == "|":
            seg = "".join(buf).strip()
            if seg:
                segments.append(seg)
            buf.clear()
            i += 2 if (i + 1 < n and cmd[i + 1] == "|") else 1
            continue
        buf.append(ch)
        i += 1
    tail = "".join(buf).strip()
    if tail:
        segments.append(tail)
    return segments


def _extract_heredoc_blocks(cmd: str) -> list[tuple[str, str]]:
    """Extract (opening_line, body) pairs for heredoc blocks in a multi-line shell command."""
    if "<<" not in cmd or "\n" not in cmd:
        return []
    lines = cmd.splitlines()
    blocks: list[tuple[str, str]] = []
    i = 0
    while i < len(lines):
        line = lines[i]
        m = re.search(r"<<-?\s*(?:'([A-Za-z0-9_]+)'|\"([A-Za-z0-9_]+)\"|\\?([A-Za-z0-9_]+))", line)
        if not m:
            i += 1
            continue
        delim = m.group(1) or m.group(2) or m.group(3)
        body_lines: list[str] = []
        j = i + 1
        while j < len(lines):
            if lines[j].strip() == delim:
                break
            body_lines.append(lines[j])
            j += 1
        blocks.append((line, "\n".join(body_lines)))
        i = j + 1
    return blocks


def match_protected_archive_path(
    raw_path: str, *, in_lei_workspace: bool = True, repo_root: Path | None = None
) -> str | None:
    cleaned = str(raw_path or "").strip()
    if not cleaned:
        return None
    for label, pattern in _GLOBAL_PROTECTED_CORE_FILES:
        if pattern.search(cleaned):
            return label
    if _REGISTRY_CORE_RE.search(cleaned):
        if in_lei_workspace or (repo_root is not None and _targets_lei_path(cleaned, repo_root)):
            return "docs/experiments/registry.json"
    return None


def detect_shell_raw_archive_write(
    segments: list[str], *, in_lei_workspace: bool = True, repo_root: Path | None = None
) -> str | None:
    for seg in segments:
        if re.search(r"^\s*(?:pytest\b|python3?\s+-m\s+pytest\b)", seg, re.IGNORECASE):
            continue
        if re.search(r"(?:lowcost_runner\.py|dr_lowcost\.py)", seg, re.IGNORECASE):
            continue
        if not _SHELL_WRITE_OP_RE.search(seg):
            continue
        seg_low = seg.lower()
        for label, _ in _GLOBAL_PROTECTED_CORE_FILES:
            if Path(label).name.lower() in seg_low:
                return label
        if "registry.json" in seg_low and "experiments" in seg_low:
            if in_lei_workspace or (repo_root is not None and _targets_lei_path(seg, repo_root)):
                return "docs/experiments/registry.json"
    return None


def _extract_file_content_head(inp: dict[str, Any], patch_text: str = "") -> str:
    """Extract up to MAX_ACTION_CONTENT_CHARS of written/edited content from tool_input."""
    chunks: list[str] = []
    for key in ("Content", "content", "CodeContent", "Replacement", "replacement", "ReplacementContent", "new_str", "new_string", "text"):
        val = inp.get(key)
        if isinstance(val, str) and val.strip():
            chunks.append(val.strip())
    for list_key in ("Edits", "edits", "ReplacementChunks"):
        items = inp.get(list_key)
        if isinstance(items, list):
            for item in items:
                if not isinstance(item, dict):
                    continue
                for sub_key in ("Replacement", "replacement", "ReplacementContent", "new_str", "new_string"):
                    sub_val = item.get(sub_key)
                    if isinstance(sub_val, str) and sub_val.strip():
                        chunks.append(sub_val.strip())
    if patch_text:
        added_lines = [
            line[1:]
            for line in patch_text.splitlines()
            if line.startswith("+") and not line.startswith("+++")
        ]
        if added_lines:
            chunks.append("\n".join(added_lines))
    joined = "\n".join(chunks).strip()
    return joined[:MAX_ACTION_CONTENT_CHARS]


def _extract_dr_submit_topic(segments: list[str]) -> str:
    """Extract the research topic/prompt arguments from lowcost_runner.py / dr_lowcost.py submit commands."""
    collected: list[str] = []
    for seg in segments:
        if not _DR_SUBMIT_CMD_RE.search(seg):
            continue
        try:
            tokens = shlex.split(seg)
        except ValueError:
            tokens = seg.split()
        flag_vals: list[str] = []
        i = 0
        while i < len(tokens):
            tok = tokens[i]
            if tok in ("--topic", "--query", "--prompt") and i + 1 < len(tokens):
                flag_vals.append(tokens[i + 1])
                i += 2
                continue
            for prefix in ("--topic=", "--query=", "--prompt="):
                if tok.startswith(prefix):
                    flag_vals.append(tok[len(prefix):])
                    break
            i += 1
        if flag_vals:
            collected.append(" ".join(flag_vals))
        else:
            collected.append(seg)
    return " ".join(collected).strip()[:MAX_ACTION_CONTENT_CHARS]


def _extract_subagent_prompt(inp: dict[str, Any]) -> str:
    parts: list[str] = []
    for key in (
        "TaskName", "task_name", "Prompt", "prompt", "Task", "task",
        "Description", "description", "brief", "instruction", "message", "Message", "input",
    ):
        val = inp.get(key)
        if isinstance(val, str) and val.strip():
            parts.append(val.strip())
    return " ".join(parts).strip()[:MAX_ACTION_CONTENT_CHARS]


def _is_backtest_code_payload(code_text: str, *, in_lei_ws: bool, repo_root: Path) -> bool:
    """Return True only when code payload is clearly a market/strategy backtest (zero false positives on read-only lookups)."""
    text = str(code_text or "").strip()
    if len(text) < 8:
        return False
    if re.search(r"^\s*(?:import\s+pytest|pytest\.main)\b", text, re.IGNORECASE):
        return False
    if not (in_lei_ws or _EXPLICIT_LEI_DATA_REF_RE.search(text) or _targets_lei_path(text, repo_root)):
        return False
    has_data_anchor = bool(_INLINE_DATA_ANCHOR_RE.search(text) or normalize_universe(text))
    if not has_data_anchor:
        return False
    if _INLINE_BACKTEST_STRONG_RE.search(text):
        return True
    if _INLINE_BACKTEST_COMBO_A_RE.search(text) and _INLINE_BACKTEST_COMBO_B_RE.search(text):
        return True
    return False


def _read_temp_py_head(raw_path: str) -> str:
    cleaned = str(raw_path or "").strip()
    if not cleaned or not _TEMP_OR_SCRATCH_PY_RE.search(cleaned):
        return ""
    try:
        p = Path(cleaned).expanduser()
        if p.is_file():
            return p.read_bytes()[:MAX_TEMP_SCRIPT_READ_BYTES].decode("utf-8", errors="ignore")
    except OSError:
        return ""
    return ""


def _detect_inline_or_temp_backtest_shell(
    cmd: str,
    segments: list[str],
    *,
    in_lei_ws: bool,
    repo_root: Path,
) -> tuple[bool, str]:
    """Detect inline `python3 -c`, python heredoc, or temp `.py` backtest execution."""
    if not cmd:
        return False, ""

    # 1) Heredoc blocks: `python3 - <<EOF ... EOF` or `cat <<EOF > /tmp/bt.py ... EOF`
    for open_line, body in _extract_heredoc_blocks(cmd):
        if _PYTHON_HEREDOC_LINE_RE.search(open_line):
            if _is_backtest_code_payload(body, in_lei_ws=in_lei_ws, repo_root=repo_root):
                return True, body[:MAX_ACTION_CONTENT_CHARS]
        m_py = _SHELL_HEREDOC_TO_PY_RE.search(open_line)
        if m_py:
            target_py = next((g for g in (m_py.group(1), m_py.group(2), m_py.group(9)) if g), "")
            if target_py and not _DEV_CODE_DIR_RE.search(target_py):
                combined = f"{Path(target_py).stem} {body}"
                if _is_backtest_code_payload(combined, in_lei_ws=in_lei_ws, repo_root=repo_root):
                    return True, combined[:MAX_ACTION_CONTENT_CHARS]

    # 2) Per-segment checks: `python3 -c "..."` and `python3 /tmp/<temp>.py`
    for seg in segments:
        if _SAFE_SHELL_SEGMENT_RE.search(seg):
            continue
        m_c = _PYTHON_INLINE_C_RE.search(seg)
        if m_c:
            inline_code = m_c.group(1).strip()
            if _is_backtest_code_payload(inline_code, in_lei_ws=in_lei_ws, repo_root=repo_root):
                return True, inline_code[:MAX_ACTION_CONTENT_CHARS]
            continue

        m_exec = _PYTHON_EXEC_PY_RE.search(seg)
        if m_exec:
            script_path = m_exec.group(1).strip()
            if _TEMP_OR_SCRATCH_PY_RE.search(script_path):
                disk_head = _read_temp_py_head(script_path)
                if disk_head:
                    combined = f"{Path(script_path).stem} {seg} {disk_head}"
                    if _is_backtest_code_payload(combined, in_lei_ws=in_lei_ws, repo_root=repo_root):
                        return True, combined[:MAX_ACTION_CONTENT_CHARS]
                else:
                    # File not materialized on disk (e.g. dry/simulated invocation): check explicit backtest naming + data/universe anchor
                    if _TEMP_SCRIPT_BACKTEST_NAME_RE.search(script_path):
                        if in_lei_ws or _EXPLICIT_LEI_DATA_REF_RE.search(seg) or _targets_lei_path(seg, repo_root):
                            return True, f"{Path(script_path).stem} {seg}"[:MAX_ACTION_CONTENT_CHARS]

    return False, ""


def _detect_temp_backtest_file_write(
    fpath: str,
    content_head: str,
    patch_text: str,
    *,
    in_lei_ws: bool,
    repo_root: Path,
) -> tuple[bool, str]:
    """Detect writing a temporary `.py` backtest script (never blocks normal `src/`/`tests/`/`web/` edits)."""
    candidate_paths: list[str] = []
    if fpath:
        candidate_paths.append(fpath)
    if patch_text:
        for m in re.finditer(r"^\*\*\*\s+(?:Update|Add)\s+File:\s*(.+)$", patch_text, re.MULTILINE):
            candidate_paths.append(m.group(1).strip())
    for p in candidate_paths:
        if _DEV_CODE_DIR_RE.search(p) or not _TEMP_OR_SCRATCH_PY_RE.search(p):
            continue
        combined = f"{Path(p).stem} {content_head}".strip()
        if _is_backtest_code_payload(combined, in_lei_ws=in_lei_ws, repo_root=repo_root):
            return True, combined[:MAX_ACTION_CONTENT_CHARS]
    return False, ""


def _is_research_subagent_call(
    tname: str,
    prompt_text: str,
    *,
    in_lei_ws: bool,
    repo_root: Path,
) -> bool:
    """Detect subagent delegation with clear research/backtest/DR intent; allow ordinary code/debug/UI/audit/readonly subagents."""
    if not (tname in _SUBAGENT_TOOLS or (tname.endswith("_subagent") and "browser" not in tname)):
        return False
    text = str(prompt_text or "").strip()
    if len(text) < 6:
        return False
    if not (in_lei_ws or _EXPLICIT_LEI_DATA_REF_RE.search(text) or _targets_lei_path(text, repo_root)):
        return False

    # Ordinary dev/UI/debug/test/audit/readonly subagents ALWAYS pass unless explicitly launching DR submit or writing an experiment report
    explicit_dr_or_report = bool(
        re.search(
            r"(?:(?:发|发起|新建|提交).{0,10}(?:深度研究|deep\s*research)|(?:写|产出|生成).{0,10}实验报告)",
            _SUBAGENT_NEGATED_EXEC_RE.sub(" ", text),
            re.IGNORECASE,
        )
    )
    if (_SUBAGENT_READONLY_OR_DEV_RE.search(text) or _UI_OR_DEV_TASK_RE.search(text)) and not explicit_dr_or_report:
        return False

    masked_text = _SUBAGENT_NEGATED_EXEC_RE.sub(" ", text)
    has_strong_exec = bool(_SUBAGENT_STRONG_EXEC_RE.search(masked_text))
    if _PLAIN_LOOKUP_RE.search(text) and not has_strong_exec:
        return False
    if has_strong_exec:
        return True

    slots = normalize_research_slots(masked_text)
    if slots.universe_norm or slots.signal_norm:
        if _STRONG_RESEARCH_VERB_RE.search(masked_text):
            return True
        if _SUBAGENT_ANALYSIS_VERB_RE.search(masked_text) and _SUBAGENT_QUANT_CUE_RE.search(masked_text):
            return True
    return False


def _clean_action_topic_text(raw: str, *, is_code_surface: bool = False, strip_dr_boilerplate: bool = False) -> str:
    text = str(raw or "").strip()[:MAX_ACTION_CONTENT_CHARS]
    if not text:
        return ""
    if strip_dr_boilerplate:
        text = _DR_BOILERPLATE_RE.sub(" ", text)
    if is_code_surface:
        text = _CODE_CONTROL_NOISE_RE.sub(" ", text)
    text = re.sub(r"[/\\._-]+", " ", text)
    text = re.sub(r"\s+", " ", text).strip()
    return text


def _lease_to_slots(lease: dict[str, Any]) -> NormalizedSlots:
    return NormalizedSlots(
        universe_norm=str(lease.get("universe_norm") or ""),
        signal_norm=str(lease.get("signal_norm") or ""),
        direction_norm=str(lease.get("direction_norm") or "NEUTRAL"),
        horizon_norm=str(lease.get("horizon_norm") or "ANY"),
        scope_norm=str(lease.get("scope_norm") or "general"),
        slot_key=str(lease.get("slot_key") or ""),
    )


def _strip_backtest_setup_noise(text: str) -> str:
    """Strip standard backtest setup/evaluation phrases (trading fees, annualized volatility) so they do not pollute signal drift."""
    cleaned = _BACKTEST_SETUP_NOISE_RE.sub(" ", str(text or ""))
    return re.sub(r"\s+", " ", cleaned).strip()


def _universe_covered_by_lease(action_univ: set[str], lease_univ: set[str]) -> bool:
    """Directional universe coverage: broad CN_ALL/US_ALL covers CN_*/US_* broad indices, NOT single-sector SEMI."""
    if not action_univ or not lease_univ:
        return True
    specific_action = action_univ - {"CN_ALL", "US_ALL"}
    if specific_action:
        if lease_univ & specific_action:
            return True
        if "CN_ALL" in lease_univ and any(x.startswith("CN_") for x in specific_action):
            return True
        if "US_ALL" in lease_univ and any(x.startswith("US_") for x in specific_action):
            return True
        return False
    # Action mentions only broad CN_ALL / US_ALL (no specific other index)
    if "CN_ALL" in action_univ and any(x.startswith("CN_") for x in lease_univ):
        return True
    if "US_ALL" in action_univ and any(x.startswith("US_") for x in lease_univ):
        return True
    return False


def _lease_matches_topic_strict(
    lease: dict[str, Any], action_topic: str, action_slots: NormalizedSlots
) -> bool:
    l_slots = _lease_to_slots(lease)
    if are_directions_opposite(action_slots.direction_norm, l_slots.direction_norm):
        return False
    if action_slots.signal_norm and l_slots.slot_key == action_slots.slot_key:
        return True
    score, opposite = score_topic_overlap(
        action_topic, str(lease.get("topic") or ""), query_slots=action_slots, candidate_slots=l_slots
    )
    return not opposite and score >= CONFLICT_SCORE_THRESHOLD


def _lease_covers_action(
    lease: dict[str, Any],
    action_topic: str,
    action_slots: NormalizedSlots,
    *,
    is_code_surface: bool,
) -> tuple[bool, float]:
    """Return (is_covered, affinity_score) indicating whether an active own lease covers this action."""
    l_slots = _lease_to_slots(lease)
    l_univ = {x for x in l_slots.universe_norm.split("+") if x}
    a_univ = {x for x in action_slots.universe_norm.split("+") if x}
    l_sig = {x for x in l_slots.signal_norm.split("+") if x}
    a_sig = {x for x in action_slots.signal_norm.split("+") if x}

    if a_univ and l_univ and not _universe_covered_by_lease(a_univ, l_univ):
        return False, 0.0

    score, opposite = score_topic_overlap(
        action_topic, str(lease.get("topic") or ""), query_slots=action_slots, candidate_slots=l_slots
    )

    if not is_code_surface:
        # Strip standard backtest setup/metric boilerplate (e.g. 交易费率, 年化波动率) before checking signal drift
        drift_clean_text = _strip_backtest_setup_noise(action_topic)
        drift_slots = normalize_research_slots(drift_clean_text, scope=action_slots.scope_norm)
        a_sig_clean = {x for x in drift_slots.signal_norm.split("+") if x}
        if a_sig_clean and l_sig and are_signals_disjoint(a_sig_clean, l_sig) and score < CONFLICT_SCORE_THRESHOLD:
            return False, 0.0
        if (
            a_univ
            and l_univ
            and _universe_covered_by_lease(a_univ, l_univ)
            and a_sig_clean
            and l_sig
            and not are_signals_disjoint(a_sig_clean, l_sig)
            and opposite
        ):
            return False, 0.0

    bonus = 10.0 if (a_univ and l_univ and (a_univ & l_univ)) else 0.0
    return True, score + bonus


def _format_target_label(action_topic: str, action_slots: NormalizedSlots) -> str:
    clean_slots = normalize_research_slots(
        _strip_backtest_setup_noise(action_topic), scope=action_slots.scope_norm
    )
    u_lbl = describe_universe(clean_slots.universe_norm or action_slots.universe_norm)
    s_lbl = describe_signal(clean_slots.signal_norm)
    if u_lbl and s_lbl:
        return f"{u_lbl}·{s_lbl}"
    if u_lbl:
        return u_lbl
    if s_lbl:
        return s_lbl
    return clip_text(action_topic, 32) or "新课题"


def _has_substantive_action_topic(action_topic: str, action_slots: NormalizedSlots) -> bool:
    if not action_topic:
        return False
    if action_slots.universe_norm or action_slots.signal_norm:
        return True
    toks, gids = extract_synonym_groups_and_tokens(action_topic)
    return bool(gids or toks)


def _evaluate_research_action_gate(
    coord: ResearchCoordinator,
    *,
    conversation_id: str,
    category: str,
    no_lease_reason: str,
    action_text: str,
    is_code_surface: bool,
    review_only: bool,
    now_iso: str,
) -> dict[str, Any]:
    """Dual-check gate: Check A (cross-window / wait-queue / refuted) + lease presence + Check B (topic drift)."""
    own_leases = coord._active_leases_for_conversation(conversation_id, now_iso, read_only=review_only)
    strip_dr = category in {"deep_research_submit", "browser_deep_research"}
    action_topic = _clean_action_topic_text(
        action_text, is_code_surface=is_code_surface, strip_dr_boilerplate=strip_dr
    )
    action_scope = "deep_research" if strip_dr else ""
    action_slots = normalize_research_slots(action_topic, scope=action_scope) if action_topic else normalize_research_slots("")

    # Check A: Cross-window in-flight leases, pending external DR wait-queue, and exact refuted anti-patterns
    if _has_substantive_action_topic(action_topic, action_slots):
        # A1: Other conversations' active leases (always hard block even if current conv holds an old lease A)
        other_leases = coord._active_other_leases(conversation_id, now_iso, read_only=review_only)
        clean_action_slots = normalize_research_slots(
            _strip_backtest_setup_noise(action_topic), scope=action_scope
        )
        a_univ_all = {x for x in action_slots.universe_norm.split("+") if x}
        a_specific_univ = a_univ_all - {"CN_ALL", "US_ALL"}
        own_explicit_specific_univs: set[str] = set()
        for own in own_leases:
            own_u = {x for x in str(own.get("universe_norm") or "").split("+") if x}
            own_explicit_specific_univs.update(own_u - {"CN_ALL", "US_ALL"})

        for row in other_leases:
            r_slots = _lease_to_slots(row)
            opposite = are_directions_opposite(action_slots.direction_norm, r_slots.direction_norm)
            if opposite:
                continue
            score, _ = score_topic_overlap(
                action_topic, row["topic"], query_slots=action_slots, candidate_slots=r_slots
            )
            exact_slot = bool(
                row["slot_key"] == action_slots.slot_key
                and (action_slots.signal_norm or score >= CONFLICT_SCORE_THRESHOLD)
            )
            # Universe-only cross-window conflict: when action has no explicit signal word yet targets the exact
            # single specific universe/sector held by another window (and not explicitly held by current conversation).
            r_specific_univ = {x for x in r_slots.universe_norm.split("+") if x} - {"CN_ALL", "US_ALL"}
            univ_only_conflict = bool(
                not clean_action_slots.signal_norm
                and a_specific_univ
                and len(r_specific_univ) == 1
                and (a_specific_univ & r_specific_univ)
                and not (a_specific_univ & own_explicit_specific_univs)
            )
            if exact_slot or score >= CONFLICT_SCORE_THRESHOLD or univ_only_conflict:
                return {
                    "decision": "block",
                    "category": "drift_conflict_in_flight",
                    "action_category": category,
                    "conflict": {
                        "source": "active_lease",
                        "id": row["lease_id"],
                        "owner": f"{row['client']}:{row['conversation_id'] or 'anon'}",
                        "topic": clip_text(row["topic"], 60),
                    },
                    "reason": (
                        f"硬拦：动作撞上另一窗口在途占位「{clip_text(row['topic'], 42)}」"
                        f"（持有者 {row['client']}），请勿重复执行；如需核对或接管请先调用 research_claim。"
                    ),
                }

        # A2: Pending external Deep Research wait-queue (`dr-wait-queue.json`)
        own_strict_matches = [
            lease for lease in own_leases if _lease_matches_topic_strict(lease, action_topic, action_slots)
        ]
        own_has_takeover = any(
            str(lease.get("override_reason") or "").strip().lower().startswith("takeover")
            for lease in own_strict_matches
        )
        for job in coord._load_active_wait_queue_jobs():
            j_slots = normalize_research_slots(job["topic"], scope="deep_research")
            score, opposite = score_topic_overlap(
                action_topic,
                f"{job['topic']} {job['job_id']}",
                query_slots=action_slots,
                candidate_slots=j_slots,
            )
            exact_slot = bool(
                j_slots.slot_key == action_slots.slot_key
                and (action_slots.signal_norm or score >= CONFLICT_SCORE_THRESHOLD)
            )
            if opposite or not (exact_slot or score >= CONFLICT_SCORE_THRESHOLD):
                continue
            if own_has_takeover:
                continue
            if own_strict_matches:
                # Allow browser runner executing a slot just reserved via `brief --task submit`,
                # and allow local backtests on a topic the current conversation already leased.
                if job["stage"] == "reserved" and category in {"browser_deep_research", "research_subagent"}:
                    continue
                if category == "experiment_or_backtest":
                    continue
            return {
                "decision": "block",
                "category": "drift_conflict_wait_queue",
                "action_category": category,
                "conflict": {
                    "source": "dr_wait_queue",
                    "id": job["job_id"],
                    "stage": job["stage"],
                    "topic": clip_text(job["topic"], 60),
                },
                "reason": (
                    f"硬拦：动作撞上待收外部深度研究单「{clip_text(job['topic'], 42)}」"
                    f"（状态 {job['stage']}），请先批查原单状态勿重复开题。"
                ),
            }

        # A3: Exact refuted anti-patterns / falsified registry / refuted leases
        # Skip if current conversation already holds an active lease strictly matching this exact topic
        # (research_claim has already vetted the 6-source KB and any override_reason).
        if not own_strict_matches:
            if not review_only:
                coord.sync_fts_index()
            conn = coord._connect()
            try:
                fts_candidates = coord._query_fts(
                    conn,
                    action_topic,
                    action_slots,
                    source_types=("anti_pattern", "refuted_lease", "registry_falsified"),
                    limit=8,
                )
            finally:
                conn.close()

            a_univ = {x for x in action_slots.universe_norm.split("+") if x}
            a_sig = {x for x in action_slots.signal_norm.split("+") if x}
            for cand in fts_candidates:
                c_slots = slots_from_key(cand.get("slot_key") or "")
                opposite = are_directions_opposite(action_slots.direction_norm, c_slots.direction_norm)
                if opposite:
                    continue
                score, _ = score_topic_overlap(
                    action_topic,
                    str(cand.get("title") or ""),
                    query_slots=action_slots,
                    candidate_slots=c_slots,
                )
                exact_slot = bool(
                    c_slots.slot_key == action_slots.slot_key
                    and (action_slots.signal_norm or score >= CONFLICT_SCORE_THRESHOLD)
                )
                min_score = (
                    CONFLICT_SCORE_THRESHOLD
                    if cand.get("source_type") == "refuted_lease"
                    else REFUTED_EXACT_SCORE_THRESHOLD
                )
                if not (exact_slot or score >= min_score):
                    continue
                # Guard against false hit when action omits universe while own lease explicitly covers this signal on another universe
                c_univ = {x for x in c_slots.universe_norm.split("+") if x}
                if not a_univ and c_univ and own_leases:
                    covered_other_univ = False
                    for lease in own_leases:
                        l_slots = _lease_to_slots(lease)
                        l_univ = {x for x in l_slots.universe_norm.split("+") if x}
                        l_sig = {x for x in l_slots.signal_norm.split("+") if x}
                        if l_univ and are_universes_disjoint(l_univ, c_univ) and (not a_sig or not are_signals_disjoint(a_sig, l_sig)):
                            covered_other_univ = True
                            break
                    if covered_other_univ:
                        continue
                return {
                    "decision": "block",
                    "category": "drift_conflict_refuted",
                    "action_category": category,
                    "refuted": {
                        "id": str(cand.get("doc_id") or ""),
                        "source_type": str(cand.get("source_type") or ""),
                        "title": clip_text(cand.get("title") or "", 64),
                    },
                    "reason": (
                        f"硬拦：动作命中已淘汰反例「{clip_text(cand.get('title') or '', 48)}」，"
                        "请勿重复踩坑；如确有新机制或新数据，请先调用 research_claim 并传入 override_reason 放行。"
                    ),
                }

    # No active lease at all -> standard missing-lease block
    if not own_leases:
        return {
            "decision": "block",
            "category": category,
            "reason": no_lease_reason,
        }

    # Check B: Same-conversation topic drift gate (supports multiple legal active leases in one conversation)
    if _has_substantive_action_topic(action_topic, action_slots):
        best_lease: dict[str, Any] | None = None
        best_score = -1.0
        for lease in own_leases:
            covered, aff = _lease_covers_action(
                lease, action_topic, action_slots, is_code_surface=is_code_surface
            )
            if covered and aff > best_score:
                best_lease = lease
                best_score = aff
        if best_lease is not None:
            return {"decision": "allow", "lease_id": best_lease["lease_id"]}

        held_label = " / ".join(clip_text(item["topic"], 24) for item in own_leases[:2])
        target_label = _format_target_label(action_topic, action_slots)
        return {
            "decision": "block",
            "category": "topic_drift",
            "action_category": category,
            "held_topics": [item["topic"] for item in own_leases],
            "target_topic": target_label,
            "reason": (
                f"检测到研究方向已从「{held_label}」发散到「{target_label}」，"
                "请先对新课题调用 research_claim 查重并领取新占位再继续。"
            ),
        }

    return {"decision": "allow", "lease_id": own_leases[0]["lease_id"]}


def _clean_todo_line(raw: str) -> str:
    text = str(raw or "").replace("**", "").replace("`", "")
    text = _VOLATILE_ISO_DATE_RE.sub("", text)
    text = _VOLATILE_CLOCK_RE.sub("", text)
    text = re.sub(r"\s+", " ", text).strip()
    text = re.sub(r"（\s+", "（", text)
    text = re.sub(r"\(\s+", "(", text)
    text = re.sub(r"-\s*/", "/", text)
    return text.strip(" -")


def _parse_board_todo_items(board_path: Path) -> list[str]:
    if not board_path.is_file():
        return []
    try:
        content = board_path.read_text(encoding="utf-8")
    except OSError:
        return []
    items: list[str] = []
    in_pinned = False
    for raw_line in content.splitlines():
        s = raw_line.strip()
        if s.startswith("## "):
            in_pinned = "置顶大待办" in s
            continue
        if in_pinned:
            m_pin = _TODO_PINNED_ITEM_RE.match(s)
            if m_pin:
                tag = _clean_todo_line(m_pin.group(1))
                body = _clean_todo_line(m_pin.group(2))
                merged = f"{tag} {body}".strip() if body else tag
                if merged:
                    items.append(merged)
                continue
        m_chk = _TODO_UNCHECKED_RE.match(s)
        if m_chk:
            body = _clean_todo_line(m_chk.group(1))
            if body:
                items.append(f"[未勾选] {body}")
    return items


def _build_todo_turn_inject(coord: ResearchCoordinator, clean_prompt: str) -> tuple[str, int] | None:
    if len(clean_prompt) < 2:
        return None
    if _TODO_SAVE_RE.search(clean_prompt) and not _TODO_SAVE_EXCLUDE_RE.search(clean_prompt):
        return _TODO_SAVE_INJECT_TEXT[:MAX_TODO_SAVE_INJECT_CHARS], 1
    if _TODO_QUERY_RE.search(clean_prompt) and not _TODO_QUERY_EXCLUDE_RE.search(clean_prompt):
        if _UI_OR_DEV_TASK_RE.search(clean_prompt) and not re.search(
            r"(?:todo|待办)", clean_prompt, re.IGNORECASE
        ):
            return None
        items = _parse_board_todo_items(coord.repo_root / DEFAULT_ACTIVE_BOARD_RELATIVE)
        if not items:
            return None
        shown = items[:MAX_TODO_LIST_ITEMS]
        rest = len(items) - len(shown)
        footer = (
            f"另有 {rest} 条，详见 docs/ops/work-progress/active-board.md"
            if rest > 0
            else "详见 docs/ops/work-progress/active-board.md"
        )
        header = "[共享待办提醒]"
        budget = MAX_TURN_INJECT_CHARS - len(header) - len(footer) - 2
        per_item = max(32, (budget - 4 * len(shown)) // len(shown))
        lines = [header]
        for idx, item in enumerate(shown, start=1):
            lines.append(f"{idx}. {clip_text(item, per_item)}")
        lines.append(footer)
        inject_text = "\n".join(lines)
        if len(inject_text) > MAX_TURN_INJECT_CHARS:
            inject_text = clip_text(inject_text, MAX_TURN_INJECT_CHARS)
        return inject_text, len(shown)
    return None


def _dedup_turn_injection(
    coord: ResearchCoordinator,
    *,
    inject_text: str,
    conv_id: str,
    now_iso: str,
    hit_count: int,
) -> dict[str, Any]:
    digest_hash = hashlib.sha256(inject_text.encode("utf-8")).hexdigest()[:32]
    if conv_id:
        conn = coord._connect()
        try:
            coord._begin_immediate(conn)
            existing = conn.execute(
                "SELECT 1 FROM turn_injections WHERE conversation_id = ? AND digest_hash = ?",
                (conv_id, digest_hash),
            ).fetchone()
            if existing is not None:
                conn.execute("COMMIT;")
                return {"inject": "", "silent": True, "deduped": True, "digest_hash": digest_hash}
            conn.execute(
                "INSERT INTO turn_injections(conversation_id, digest_hash, injected_at) VALUES (?, ?, ?)",
                (conv_id, digest_hash, now_iso),
            )
            conn.execute("COMMIT;")
        except Exception:
            if conn.in_transaction:
                conn.execute("ROLLBACK;")
            raise
        finally:
            conn.close()
    return {
        "inject": inject_text,
        "silent": False,
        "digest_hash": digest_hash,
        "hit_count": hit_count,
    }


def evaluate_turn_guard(
    coord: ResearchCoordinator,
    *,
    prompt: str,
    conversation_id: str = "",
    workspace: str = "",
    client: str = "unknown",
    now: datetime | None = None,
) -> dict[str, Any]:
    """Prompt-cache-safe turn guard: silent unless a real research conflict or refuted hit occurs."""
    _ = client
    if not is_research_workspace(workspace, coord.repo_root):
        return {"inject": "", "silent": True}
    clean_prompt = str(prompt or "").strip()
    now_iso = coord.iso_now(now)
    conv_id = str(conversation_id or "").strip()

    todo_dedup_res: dict[str, Any] | None = None
    todo_hit = _build_todo_turn_inject(coord, clean_prompt)
    if todo_hit is not None:
        todo_res = _dedup_turn_injection(
            coord,
            inject_text=todo_hit[0],
            conv_id=conv_id,
            now_iso=now_iso,
            hit_count=todo_hit[1],
        )
        if not todo_res["silent"] or not is_research_prompt(clean_prompt):
            return todo_res
        todo_dedup_res = todo_res

    if not is_research_prompt(clean_prompt):
        return {"inject": "", "silent": True}

    coord.sync_fts_index()
    slots = normalize_research_slots(clean_prompt)

    hits_to_show: list[tuple[int, str, str]] = []
    seen_keys: set[str] = set()

    conn = coord._connect()
    try:
        active_rows = conn.execute(
            "SELECT lease_id, conversation_id, client, topic, universe_norm, signal_norm, "
            "direction_norm, horizon_norm, scope_norm, slot_key FROM research_leases "
            "WHERE status = 'active' AND expires_at > ? ORDER BY slot_key ASC, topic ASC",
            (now_iso,),
        ).fetchall()
        fts_candidates = coord._query_fts(
            conn,
            clean_prompt,
            slots,
            source_types=("anti_pattern", "refuted_lease", "registry_falsified"),
            limit=8,
        )
    finally:
        conn.close()

    for row in active_rows:
        if conv_id and row["conversation_id"] == conv_id:
            continue
        r_slots = NormalizedSlots(
            universe_norm=row["universe_norm"],
            signal_norm=row["signal_norm"],
            direction_norm=row["direction_norm"],
            horizon_norm=row["horizon_norm"],
            scope_norm=row["scope_norm"],
            slot_key=row["slot_key"],
        )
        score, opposite = score_topic_overlap(
            clean_prompt, row["topic"], query_slots=slots, candidate_slots=r_slots
        )
        if not opposite and (row["slot_key"] == slots.slot_key or score >= CONFLICT_SCORE_THRESHOLD):
            key = f"lease:{row['slot_key']}:{row['topic']}"
            if key not in seen_keys:
                seen_keys.add(key)
                hits_to_show.append((1, key, f"在途占位：{clip_text(row['topic'], 42)}（{row['client']}进行中）"))

    for job in coord._load_active_wait_queue_jobs():
        j_slots = normalize_research_slots(job["topic"], scope="deep_research")
        score, opposite = score_topic_overlap(
            clean_prompt, f"{job['topic']} {job['job_id']}", query_slots=slots, candidate_slots=j_slots
        )
        if not opposite and (j_slots.slot_key == slots.slot_key or score >= CONFLICT_SCORE_THRESHOLD):
            key = f"drq:{job['job_id']}"
            if key not in seen_keys:
                seen_keys.add(key)
                hits_to_show.append((2, key, f"待收深研：{clip_text(job['topic'], 42)}（等待队列未完结）"))

    for cand in fts_candidates:
        cand_text = f"{cand['title']} {cand['body']}"
        score, opposite = score_topic_overlap(clean_prompt, cand_text, query_slots=slots)
        if opposite or score < CONFLICT_SCORE_THRESHOLD:
            continue
        key = f"ref:{cand['doc_id']}"
        if key not in seen_keys:
            seen_keys.add(key)
            hits_to_show.append((3, key, f"历史反例：{clip_text(cand['title'], 52)}"))

    if not hits_to_show:
        return todo_dedup_res if todo_dedup_res is not None else {"inject": "", "silent": True}

    hits_to_show.sort(key=lambda item: (item[0], item[1]))
    top_items = hits_to_show[:MAX_TURN_INJECT_ITEMS]

    lines = ["[投研防重提醒]"]
    for idx, (_, _, desc) in enumerate(top_items, start=1):
        lines.append(f"{idx}. {desc}")
    lines.append("请先调用 research_claim 核对占位或反例，勿重复开题。")
    inject_text = "\n".join(lines)
    if len(inject_text) > MAX_TURN_INJECT_CHARS:
        inject_text = clip_text(inject_text, MAX_TURN_INJECT_CHARS)

    return _dedup_turn_injection(
        coord,
        inject_text=inject_text,
        conv_id=conv_id,
        now_iso=now_iso,
        hit_count=len(top_items),
    )


def evaluate_tool_guard(
    coord: ResearchCoordinator,
    *,
    tool_name: str = "",
    conversation_id: str = "",
    workspace: str = "",
    command: str = "",
    path: str = "",
    url: str = "",
    tool_input: dict[str, Any] | None = None,
    review_only: bool = False,
    now: datetime | None = None,
) -> dict[str, Any]:
    """Guard high-cost research actions with drift & cross-window conflict dual-check; allow everyday work."""
    tname = str(tool_name or "").strip().lower()
    if tname in _READ_ONLY_TOOLS or tname.endswith("research_claim") or tname.endswith("research_close"):
        return {"decision": "allow"}

    inp = tool_input if isinstance(tool_input, dict) else {}
    raw_cmd = (
        command
        if command
        else (inp.get("command") or inp.get("CommandLine") or inp.get("cmd") or "")
    )
    cmd = _coerce_command(raw_cmd)
    fpath = str(
        path or inp.get("path") or inp.get("Path") or inp.get("file_path") or inp.get("TargetFile") or ""
    ).strip()
    url_val = str(url or inp.get("url") or inp.get("Url") or "").strip()
    patch_text = (
        str(inp.get("patch") or inp.get("input") or inp.get("command") or cmd or "")
        if tname == "apply_patch"
        else ""
    )
    browser_blob = " ".join(
        str(inp.get(k, "")) for k in ("prompt", "Prompt", "task", "Task", "TaskName", "text", "instruction", "action", "topic")
    ).strip()

    in_lei_ws = is_research_workspace(workspace, coord.repo_root)
    is_file_write = tname in _FILE_WRITE_TOOLS or (not tname and bool(fpath))
    is_shell = tname in _SHELL_TOOLS or (not tname and bool(cmd))
    is_browser = any(k in tname for k in ("browser", "playwright", "puppeteer", "cdp", "subagent")) or (
        not tname and bool(url_val)
    )
    segments = _split_shell_segments(cmd) if is_shell and cmd else []

    # Category 3 (always blocked even with lease): raw direct writes to the 4 shared core archive files
    if is_file_write:
        protected = match_protected_archive_path(
            fpath, in_lei_workspace=in_lei_ws, repo_root=coord.repo_root
        )
        if protected is None and patch_text:
            for m in re.finditer(r"^\*\*\*\s+(?:Update|Add|Delete)\s+File:\s*(.+)$", patch_text, re.MULTILINE):
                protected = match_protected_archive_path(
                    m.group(1), in_lei_workspace=in_lei_ws, repo_root=coord.repo_root
                )
                if protected:
                    break
        if protected:
            return {
                "decision": "block",
                "category": "shared_archive_raw_write",
                "reason": f"禁止直接裸写共享核心档案（{protected}），请通过 research_close 或带文件锁的安全接口落盘。",
            }

    if segments:
        protected_shell = detect_shell_raw_archive_write(
            segments, in_lei_workspace=in_lei_ws, repo_root=coord.repo_root
        )
        if protected_shell:
            return {
                "decision": "block",
                "category": "shared_archive_raw_write",
                "reason": f"禁止在命令行直接改写共享核心档案（{protected_shell}），请改走 research_close 或带锁接口。",
            }

    now_iso = coord.iso_now(now)

    # Category 1: launching Deep Research via lowcost_runner.py / dr_lowcost.py
    if any(not _SAFE_SHELL_SEGMENT_RE.search(seg) and _DR_SUBMIT_CMD_RE.search(seg) for seg in segments):
        return _evaluate_research_action_gate(
            coord,
            conversation_id=conversation_id,
            category="deep_research_submit",
            no_lease_reason="发深度研究题单前请先调用 research_claim 查重并领取防重占位。",
            action_text=_extract_dr_submit_topic(segments),
            is_code_surface=False,
            review_only=review_only,
            now_iso=now_iso,
        )

    # Category 2: experiment docs, known backtest scripts, inline `python3 -c`/heredoc/temp `.py` backtests
    exp_doc_hit = False
    exp_doc_action_text = ""
    temp_py_hit = False
    temp_py_action_text = ""
    if is_file_write:
        content_head = _extract_file_content_head(inp, patch_text=patch_text)
        m_doc = _EXPERIMENT_DOC_RE.search(fpath)
        if m_doc and m_doc.group(1).lower() not in _EXPERIMENT_INDEX_FILES:
            if in_lei_ws or _targets_lei_path(fpath, coord.repo_root):
                exp_doc_hit = True
                exp_doc_action_text = f"{Path(m_doc.group(1)).stem} {content_head}".strip()
        elif patch_text:
            for m in re.finditer(r"^\*\*\*\s+(?:Update|Add)\s+File:\s*(.+)$", patch_text, re.MULTILINE):
                target_p = m.group(1).strip()
                md_m = _EXPERIMENT_DOC_RE.search(target_p)
                if md_m and md_m.group(1).lower() not in _EXPERIMENT_INDEX_FILES:
                    if in_lei_ws or _targets_lei_path(target_p, coord.repo_root):
                        exp_doc_hit = True
                        exp_doc_action_text = f"{Path(md_m.group(1)).stem} {content_head}".strip()
                        break
        if not exp_doc_hit:
            temp_py_hit, temp_py_action_text = _detect_temp_backtest_file_write(
                fpath, content_head, patch_text, in_lei_ws=in_lei_ws, repo_root=coord.repo_root
            )

    exp_cmd_hit = False
    exp_cmd_action_text = ""
    for seg in segments:
        if _SAFE_SHELL_SEGMENT_RE.search(seg):
            continue
        if _EXPERIMENT_CMD_RE.search(seg):
            if in_lei_ws or _targets_lei_path(seg, coord.repo_root) or "lei_signal.strategy_lab" in seg:
                exp_cmd_hit = True
                exp_cmd_action_text = seg[:MAX_ACTION_CONTENT_CHARS]
                break

    inline_bt_hit = False
    inline_bt_action_text = ""
    if is_shell and not exp_cmd_hit:
        inline_bt_hit, inline_bt_action_text = _detect_inline_or_temp_backtest_shell(
            cmd, segments, in_lei_ws=in_lei_ws, repo_root=coord.repo_root
        )

    if exp_doc_hit or temp_py_hit or exp_cmd_hit or inline_bt_hit:
        if exp_doc_hit:
            act_text = exp_doc_action_text
            code_surface = False
        elif temp_py_hit:
            act_text = temp_py_action_text
            code_surface = True
        elif exp_cmd_hit:
            act_text = exp_cmd_action_text
            code_surface = True
        else:
            act_text = inline_bt_action_text
            code_surface = True
        return _evaluate_research_action_gate(
            coord,
            conversation_id=conversation_id,
            category="experiment_or_backtest",
            no_lease_reason="运行回测/实验脚本或新建实验报告前，请先调用 research_claim 领取防重占位。",
            action_text=act_text,
            is_code_surface=code_surface,
            review_only=review_only,
            now_iso=now_iso,
        )

    # Category 4: browser launching Gemini Deep Research
    gemini_surface = f"{url_val} {cmd} {browser_blob}"
    if (is_browser or "bb-browser" in cmd.lower()) and "gemini.google.com" in gemini_surface.lower():
        if _GEMINI_DR_SUBMIT_RE.search(gemini_surface) and not _GEMINI_READONLY_RE.search(gemini_surface):
            return _evaluate_research_action_gate(
                coord,
                conversation_id=conversation_id,
                category="browser_deep_research",
                no_lease_reason="浏览器发起 Gemini 深度研究前，请先调用 research_claim 查重并领取防重占位。",
                action_text=browser_blob or cmd,
                is_code_surface=False,
                review_only=review_only,
                now_iso=now_iso,
            )

    # Category 5: research / backtest / deep-research subagent delegation
    subagent_prompt = _extract_subagent_prompt(inp)
    if _is_research_subagent_call(tname, subagent_prompt, in_lei_ws=in_lei_ws, repo_root=coord.repo_root):
        return _evaluate_research_action_gate(
            coord,
            conversation_id=conversation_id,
            category="research_subagent",
            no_lease_reason="派发研究/回测/深研子助手前，请先调用 research_claim 查重并领取防重占位。",
            action_text=subagent_prompt,
            is_code_surface=False,
            review_only=review_only,
            now_iso=now_iso,
        )

    return {"decision": "allow"}
