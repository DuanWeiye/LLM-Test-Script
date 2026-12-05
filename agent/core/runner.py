#!/usr/bin/env python3
"""跑一次 opencode：同一个外壳，只换底层模型 endpoint。

**2026-09-06 从 Claude Code 换成 opencode**。换壳的动机是降低「模型针对某个外壳做过专门
优化」对结论的污染 —— Tiel-Coder(Ornith 微调) 那次的归因就是「朝 agentic harness 收敛」，
froggeric 模板在 27B 上净扣 4~7 分、在 35B 上反而 +10，外壳/模板耦合已经不止一次动摇过结论。

顺带消掉一层失真：CC 只认 Anthropic 协议，本机模型得经 LiteLLM(127.0.0.1:1235) 转一道；
opencode 原生吃 OpenAI 兼容端点，**直连 llama-swap 12345**，工具调用不再过翻译层。

判分侧零改动 —— `cases/` 只看 `len(ctx["tools"])`、`ctx["result"]` 和文件树 diff，
从不认工具名，所以本模块只要维持返回 dict 的形状（result/tools/num_turns/usage/
aborted/wall/stderr/raw_tail）就够了。

## 2026-12-05 外壳 1.18.29 → 2.2.5（口径变更，新旧成绩不可横比）

1.18.29 实测有 bug：模型一次发 2～4 个并行 read/bash 之后，进程 JS 堆每秒涨几百 MB，
几十秒到 50G+ 被杀（exit 137），与模型无关、SSE 流格式标准；同条件 2.2.5 跑 8 次 0 次失控。
2.x 的改动里与本模块有关的：`--pure`/`--variant` 没了（改 `--standalone`、`-m provider/model#variant`），
工具改名 bash→shell、read 的参数 filePath→path，多了 execute（代码模式）/question/websearch 等工具。
详见 DESIGN.md「外壳升级 1.18.29 → 2.2.5」。

## 防泄题（这套评测踩过的最贵的坑）

opencode 的规则文件加载比 CC 更激进，2026-09-06 逐条实测过三条通道：

  1. 全局 `~/.config/opencode/AGENTS.md`  → `OPENCODE_CONFIG_DIR` 指向干净目录挡住
  2. **`~/.claude/CLAUDE.md`**（CC 兼容 fallback，当年真的泄过题的那个文件）
     → `OPENCODE_DISABLE_CLAUDE_CODE=1` 挡住。实测不加这个，模型会直接答出
       「根据 CLAUDE.md 中的信息……」
  3. **向上遍历父目录的 AGENTS.md** → **挡不住**。opencode 是把祖先目录的规则文件
     全部收集起来拼接，不是就近优先：在工作目录里放一份自己的 AGENTS.md 想截断，
     父目录那份照样被读进去（实测）。

（2.2.5 复测：AGENTS.md 只收集到 project 根为止 —— 工作目录不是 git 仓库时，project 根就是工作目录本身，
 所以 /tmp 下的祖先 AGENTS.md 不会进来；但祖先 `.agents/skills`、`.opencode/` 会被加载；
 全局通道变成 OPENCODE_CONFIG_DIR 下的 AGENTS.md / skill(s) 与 $HOME/.agents/skills。
 详见 DESIGN.md「外壳升级 1.18.29 → 2.2.5」。）

第 3 条只能靠环境保证。工作目录在 `/tmp/wk-xxx/<项目名>` 下，而 `/tmp` 是任何进程
都能写的公共目录 —— 一旦那里有 AGENTS.md，评测就被静默污染，且事后极难发现
（上次泄题就是过了很久才发现的）。所以 `_assert_clean_ancestry()` 在每次运行前扫父链，
**发现规则文件就直接报错中止，而不是继续跑**：宁可停下来，也不要产出一份不知道
被污染过的成绩单。

## ★★ 2026-09-06 事故：模型跑出了工作目录，在真仓库里干活

第一轮正式评测（qwen3.6-35b-a3b，79 次运行）**全程不在 /tmp 工作目录里**，而是在
`~/Documents/LLM-Test-Script/agent` 里跑的。后果：读了 `CASEBOOK.md`（写着全部答案）、
`cases/*.py` 出题源，`python3 -m core.vault dump R3` 打出了隐藏验收测试，改了题目模板，
还在真仓库里 `git commit` 两次 + `git reset --hard HEAD~1`，把上个会话未提交的换壳改动
全部冲掉、删光了 `results/` 里的历史成绩。那一轮成绩已作废。

**根因**：`subprocess(cwd=...)` 对 opencode 无效。opencode 是从 `OPENCODE_CONFIG` /
`OPENCODE_CONFIG_DIR` 的所在位置向上找 git 仓库来定 project 与工作目录的 ——
配置当时放在 `<repo>/agent/settings/*.json` 与 `<repo>/agent/oc_home/`，于是它认定
「项目＝本仓库」。证据：`~/.local/share/opencode/opencode.db` 里 108 个评测 session 的
`directory` 全是 `<repo>/agent`，而上个会话手工探针那 7 个（配置放在 /tmp 的 scratchpad）
是对的 —— 同一份代码，只因配置位置不同，工作目录就完全不同。

**三层加固**（缺一层都不够，按「配置位置 → 沙箱 → 事后核对」纵深排列）：

  1. `_isolated_oc_env()`：每次运行现造一套 **完全在 /tmp、且不在任何 git 仓库里** 的
     opencode 配置目录（config / config_dir / XDG data / cache 全在里面），
     跑完即删。仓库里不再有任何 opencode 认得的东西。
  2. `_docker_prefix()`：写屏障，只有 docker 一档（见下方「写屏障」一节），用不了就报错，绝不降级。
     它换了个思路 —— 不是「仓库在那儿但拦着不让动」，
     而是**仓库压根不存在于容器的文件系统里**，同 UID 的模型 chmod 不回来。
  3. `_framework_fingerprint()`：每次运行前后对框架树（agent/、bare_llm/、
     make_report.py、.git 的 HEAD/index/refs）做内容指纹，**一旦对不上立即抛错中止整轮**。
     这次是两小时后靠人眼发现的，不能再指望人眼。
"""
from __future__ import annotations

import hashlib
import json
import os
import secrets
import shutil
import subprocess
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SETTINGS = ROOT / "settings"
# ⚠ 曾经这里是 `OC_HOME = ROOT / "oc_home"`（仓库内的空目录）——**正是它把模型引进了仓库**：
#   opencode 从配置目录向上找 git 仓库当 project。现在配置目录改为每次运行现造在 /tmp，
#   见 `_isolated_oc_env()`。仓库内不再保留任何 opencode 配置目录。
# opencode 用镜像里那份（版本钉在 agent/docker/Dockerfile），宿主上不再直接跑 opencode。

# 写屏障 docker 档用的镜像。**镜像标签是评测口径的一部分** —— 里面写明了 opencode /
# node / python / pytest 的版本，也就是「模型手上有哪些工具」。换镜像＝换口径，
# 要像换模板那样记进报告，不能当成纯运维改动。
# 构建：cd agent/docker && docker build -t llm-eval-agent:2.2.5 .
# agent 卷用自己的变量 EVAL_AGENT_IMAGE，**不再与裸卷共用 EVAL_DOCKER_IMAGE**：裸卷的代码执行档
# （bare_llm/eval_lib.py）默认还用旧镜像 llm-eval-agent:1.18.29，共用一个变量时设给一边就串到另一边。
# 下面的命令行参数按 2.x 写（1.x 不认 --standalone），所以 _docker_ok() 会核对镜像 label
# opencode.version 以 "2." 开头，拿错镜像直接报错。
_DOCKER_IMAGE = os.environ.get("EVAL_AGENT_IMAGE", "llm-eval-agent:2.2.5")
# 给本卷起的容器都打这个 label：被强杀时留下的已退出容器，run_eval 启动时按它清（只删已停止的）
DOCKER_LABEL = "llm-eval=agent"
# 容器内 /tmp 是 tmpfs（根 fs 只读）。模型自己写的中间文件落这儿，跑完随容器消失。
_DOCKER_TMPFS = os.environ.get("EVAL_DOCKER_TMPFS", "512m")
# 容器内存上限（--memory 与 --memory-swap 取同值 = 不许用 swap）。1.18.29 的堆暴涨曾在
# 几十秒内吃到 50G+，靠宿主 oom-guard 兜底时连带风险太大；放在容器里，失控的只有这一次运行，
# 而且能确切地记成「内存超限」中断，不和超时、CLI 报错混在一起。正常一次运行 opencode 自身
# 不到 1G，模型在里面跑的 pytest 也是小项目，8g 留足了余量。
_DOCKER_MEMORY = os.environ.get("EVAL_DOCKER_MEMORY", "8g")

# 各用例的 timeout 是按本机主力模型（~70 tok/s、不开思考）的实测耗时定的。
# 换成慢很多的模型（稠密模型、开思考的 reasoning 模型）时，同样的能力会因为墙钟变长
# 而撞上固定超时，结果被记成「中断」——那是环境问题，不是模型答错，会污染能力结论。
# 用倍数放大而不是逐个用例改死数字：默认 1 时行为与历史完全一致，跑慢模型时整体放大一次。
#
# ⚠ 这些数字是按 Claude Code 标定的，opencode 的每轮开销未必一样，
#   换壳后第一轮正式评测要复核「中断」的比例，必要时重新标定而不是无脑放大倍数。
_TIMEOUT_MULT = float(os.environ.get("EVAL_AGENT_TIMEOUT_MULT", "1"))

# opencode 会把祖先目录里的这些文件当规则加载 —— 父链上出现任何一个都算泄题风险
_RULE_FILES = ("AGENTS.md", "CLAUDE.md", "opencode.json", "opencode.jsonc")
# 2.x 的祖先通道（2026-12-05 金丝雀实测，见 DESIGN.md）：AGENTS.md 只收集到 project 根
# （非 git 工作目录 = 工作目录本身），但祖先目录里的 skills 会被列进系统提示词
# （.agents/skills、.opencode/skill(s)，关掉 claude 兼容之前还有 .claude/skills），
# 祖先 .opencode/ 整个是一个配置来源。.claude 扫整个目录，与二进制 ConfigDiscovery 认的范围对齐。
# 容器里本来就看不到宿主的父链，这里是纵深防御：哪天挂载方式变了，这一层还在。
_RULE_DIRS = (".agents", ".opencode", ".claude")


def settings_path(model: str) -> Path:
    """每个模型一份 opencode 配置（provider baseURL / 模型 id / 采样等）。

    文件本身就是合法的 opencode 配置，直接经 `OPENCODE_CONFIG` 传给它，
    不再像 CC 那样只是一包环境变量。settings/ 已被 .gitignore 忽略，key 不入库。
    """
    return SETTINGS / f"{model}.json"


def _assert_clean_ancestry(cwd: Path) -> None:
    """扫工作目录的父链，发现规则文件就中止。

    只扫父链、不扫工作目录本身 —— 工作目录里的文件是题目的一部分，
    模板里真要放 CLAUDE.md 那也是出题人故意的。
    """
    dirty = []
    for parent in Path(cwd).resolve().parents:
        for name in _RULE_FILES + _RULE_DIRS:
            if (parent / name).exists():
                dirty.append(str(parent / name))
    if dirty:
        raise RuntimeError(
            "工作目录的父链上有 opencode 会自动加载的规则文件，评测会被静默污染：\n  "
            + "\n  ".join(dirty)
            + "\n请先移走这些文件再跑评测（opencode 1.x 会收集全部祖先目录的规则并拼接，"
              "2.x 会收集祖先目录的 skills 与 .opencode 配置；在工作目录里放一份自己的是挡不住的）。"
        )


class _isolated_oc_env:
    """给一次运行现造一套 opencode 配置/数据目录，**全在 /tmp、且不在任何 git 仓库里**。

    这是 2026-09-06 事故的正面修复（详见模块 docstring）：opencode 不认
    `subprocess(cwd=...)`，它按配置文件的位置向上找 git 仓库来定工作目录。
    只要配置还留在仓库里，模型就会在仓库里干活 —— 所以配置必须离开仓库。

    目录形如 `/tmp/oceval-<随机>/`：
        opencode.json   ← 从 settings/<model>.json 原样拷进来（内容不改，口径不变）
        config_dir/     ← OPENCODE_CONFIG_DIR，保持空，挡开全局 ~/.config/opencode
        data/ cache/ state/  ← XDG 三件套改指到这里，opencode 的 DB/快照都落在临时目录，
                              既不污染用户的 ~/.local/share/opencode，也不给它可写的仓库路径
    用完整个删掉。
    """

    def __init__(self, model: str):
        self.model = model
        self.base = None
        # 退出时（删目录之前）从本次运行的 opencode 数据库读出的联网工具调用，见 _read_web_audit()
        self.web: list = []
        self.web_error: str = ""

    def __enter__(self):
        src = settings_path(self.model)
        if not src.exists():
            raise RuntimeError(f"缺 settings/{self.model}.json")
        # 读配置、改写都放在建目录之前：这几步报错时不会留下 /tmp/oceval-* 空目录
        # 容器里的 127.0.0.1 是容器自己 —— 不改这一处，模型一个 token 都拿不到。
        # 只换 host，端口/路径/采样一概不碰（见 _rewrite_baseurl_for_docker）。
        cfg = json.loads(src.read_text())
        notes = _rewrite_baseurl_for_docker(cfg)
        _apply_tool_policy(cfg)
        self.base = Path(tempfile.mkdtemp(prefix="oceval-", dir="/tmp"))
        try:
            (self.base / "opencode.json").write_text(
                json.dumps(cfg, ensure_ascii=False, indent=2), encoding="utf-8")
            for sub in ("config_dir", "data", "cache", "state", "home"):
                (self.base / sub).mkdir()
        except BaseException:
            shutil.rmtree(self.base, ignore_errors=True)
            raise
        _note_once("\n".join(f"[隔离] docker 档改写 baseURL：{n}" for n in notes))
        return self.base

    def __exit__(self, *exc):
        if self.base:
            try:
                # 删之前把联网审计读出来：数据库就在这个临时目录里，删了就没了
                self.web, self.web_error = _read_web_audit(self.base)
            finally:
                # Ctrl-C 打断读审计时也要删掉临时目录
                shutil.rmtree(self.base, ignore_errors=True)
        return False


# 保留开启、但要能事后审计的联网工具（2026-12-05 主人定）。websearch 已关（见 _DENIED_TOOLS），
# 这里仍一起匹配：万一哪天又放开、或 deny 失效，审计不会漏
_WEB_TOOLS = ("websearch", "webfetch")


def _read_web_audit(ocdir: Path) -> tuple:
    """从本次运行的 opencode sqlite 里读出**所有会话（含子代理的子会话）**的 websearch/webfetch 调用。

    为什么不从 `--format json` 事件流取：2.2.5 的 `run` 只输出根会话的事件
    （事件循环里 `if(t.data.sessionID!==e.sessionID)continue`），模型把搜索交给 subagent 时
    事件流里一条都看不到。数据库里是全的。
    表结构（2.2.5 实测）：session_v2(id, parent_id, …)；session_message(session_id, type, seq, data)，
    assistant 消息的 data.content 里 type=="tool" 的项带 name / state.status / state.input。
    用 sqlite 正常打开（会自动带上 -wal 里还没 checkpoint 的内容），不要只拷 .db 文件。
    返回 (记录列表, 错误说明)；读失败时错误说明非空 —— 调用方要把它记下来，不能当成「没搜过」。
    """
    db = ocdir / "data" / "opencode" / "opencode.db"
    if not db.exists():
        return [], f"找不到 opencode 数据库 {db.name}"
    try:
        import sqlite3
        con = sqlite3.connect(str(db), timeout=10)
        try:
            # 先用 LIKE 粗筛出含联网工具名的消息，再做 JSON 解析（长会话的消息体可能很大）
            like = " OR ".join("m.data LIKE ?" for _ in _WEB_TOOLS)
            rows = con.execute(
                "SELECT m.session_id, s.parent_id, m.data FROM session_message m "
                "LEFT JOIN session_v2 s ON s.id = m.session_id "
                f"WHERE m.type = 'assistant' AND ({like}) ORDER BY m.time_created, m.seq",
                [f'%"{t}"%' for t in _WEB_TOOLS]).fetchall()
        finally:
            con.close()
        out = []
        for sid, parent, data in rows:
            # 坏条目跳过，不让一条解析不了的消息把整次审计拖成失败
            try:
                doc = json.loads(data or "{}")
            except (TypeError, ValueError):
                continue
            content = doc.get("content") if isinstance(doc, dict) else None
            if not isinstance(content, list):
                continue
            for item in content:
                if not isinstance(item, dict):
                    continue
                if item.get("type") == "tool" and item.get("name") in _WEB_TOOLS:
                    st = item.get("state") if isinstance(item.get("state"), dict) else {}
                    out.append({"tool": item.get("name"), "input": st.get("input") or {},
                                "status": st.get("status"),
                                "session": "子会话" if parent else "根会话", "session_id": sid})
        return out, ""
    except Exception as e:
        return [], f"读 opencode 数据库失败：{e!r}"[:300]


def _cross_check_web_audit(tools: list, web: list) -> str:
    """自检：事件流里根会话的联网调用数，不能多于数据库读到的根会话条数。

    事件流只有根会话，数据库应当是它的超集。哪天 opencode 改了存法（比如工具调用改存进
    session_part，session_message 里不再有），数据库这边会静默变空 —— 这里把它抓出来。
    """
    for t in _WEB_TOOLS:
        n_stream = sum(1 for x in tools if x.get("name") == t)
        n_db = sum(1 for x in web if x.get("tool") == t and x.get("session") == "根会话")
        if n_stream > n_db:
            return f"DB 审计少于事件流（{t}：事件流 {n_stream} 次，数据库根会话 {n_db} 条）"
    return ""


def _oc_vars(model: str, ocdir: Path, cwd: Path) -> dict:
    """opencode 认的那几个变量，逐个 -e 传进容器。

    拆出来是为了 docker 档能**只**把这些送进容器：容器里的环境从「继承了宿主一整套
    无关变量」变成「这份清单里写了什么就有什么」，与镜像一起构成可复现的评测条件。
    """
    env = {}
    # ★★ 2026-09-06 事故的真正根因就在这一行。
    #   `subprocess.run(cwd=...)` 改的是进程的**真 cwd**，但**不动 `PWD` 环境变量** ——
    #   子进程继承的 PWD 还是父进程（run_eval.py，从 <repo>/agent 启动）的那个。
    #   opencode 取工作目录用的是 PWD，于是 25 条用例全部在 <repo>/agent 里执行：
    #   读答案册、改题目模板、往真仓库 git commit，全从这里来。
    #   证据：事故那 108 个 session 的 directory 都是 <repo>/agent，与 run_eval.py 的启动目录
    #   逐字相同；而上个会话手工探针是 `cd <工作目录> && opencode ...`（PWD 正确）→ 目录正确。
    env["PWD"] = str(cwd)
    env["OPENCODE_CONFIG"] = str(ocdir / "opencode.json")
    env["OPENCODE_CONFIG_DIR"] = str(ocdir / "config_dir")   # 挡开全局 ~/.config/opencode/AGENTS.md
    # 关掉「Claude Code 兼容」整块（2.x 二进制里是 claude: !(DISABLE_CLAUDE_CODE || DISABLE_CLAUDE_CODE_SKILLS)）。
    # 1.18.29 实测：不加它 ~/.claude/CLAUDE.md 会泄。2.2.5 金丝雀实测：它挡的是 $HOME 与祖先目录的
    # .claude/skills（不加就被列进 <available_skills>）；~/.claude/CLAUDE.md 开关开/关都没被加载。
    env["OPENCODE_DISABLE_CLAUDE_CODE"] = "1"
    # 不检查/不下载新版本：外壳版本钉在镜像里，运行中途自己换版本等于偷换口径。
    env["OPENCODE_DISABLE_AUTOUPDATE"] = "1"
    # 不在每次运行时联网拉 models.dev 的模型目录（2.2.5 默认每次 run 都拉一次，实测）。
    # 那份目录随时间变，会进代码模式 tools.opencode.models 的输出，等于让评测条件随外网漂移；
    # 本卷的 provider 全是自定义的 local，用不上它。
    env["OPENCODE_DISABLE_MODELS_FETCH"] = "1"
    # XDG 三件套：opencode 的 DB / 快照 / 缓存全部落在临时目录里。
    # 不这么做的话它会写 ~/.local/share/opencode（沙箱里是只读的，会直接起不来），
    # 而且历史 session 会跨用例互相看见。
    env["XDG_CONFIG_HOME"] = str(ocdir / "config_dir")
    env["XDG_DATA_HOME"] = str(ocdir / "data")
    env["XDG_CACHE_HOME"] = str(ocdir / "cache")
    env["XDG_STATE_HOME"] = str(ocdir / "state")
    return env


# ── 第二层：写屏障 ────────────────────────────────────────────────────────
# 只有 docker 一档：**仓库压根不在容器的文件系统里** —— 不是「拦着不让写」而是「看不见、
# 够不着」，同 UID 的模型 chmod 不回来。泄题通道也一并消失：容器里没有
# `~/.claude/CLAUDE.md`、没有宿主的祖先 AGENTS.md。附带好处是环境可复现：
# 模型手上有哪些工具从「本机 PATH 的偶然」变成镜像里钉死的评测条件。
# 代价：每次运行多 0.3~0.5 秒容器启动（相对中位 31 秒可忽略，且各模型同等承担）。
# 前提：docker 可用 + 镜像已 build（`agent/docker/Dockerfile`），用不了就报错，绝不降级。
#
# 2026-09-26 删掉了 bwrap / chmod / none 三档（主人定「只留 docker」），原因是它们都跑在宿主上、
# 同一个 UID，隔离补不全（一次安全审查里逐条实测）：
#   chmod  家目录全部可读（别的服务的密钥、~/.ssh、~/.claude），摘掉的权限模型自己能 chmod 回来。
#   bwrap  盖住 $HOME、/run 并独立 pid/ipc 之后，仍因要连本机 LLM 而共享宿主网络命名空间：
#          回环上「信任本机来源」的服务、按同 UID 放行的桌面会话（抽象 unix socket 随网络命名空间共享）
#          都连得上，家目录外同 UID 可读的敏感文件也读得到。
#          要堵得 --unshare-net 再另做端口转发，而本机的非特权 userns 本来就被 AppArmor 拦着，这一档从没跑起来过。
# EVAL_SANDBOX 只接受 auto / docker（等价），设成已删的档位直接报错，免得以为自己选到了。
_SANDBOX_MODE = os.environ.get("EVAL_SANDBOX", "auto")


_NOTED = set()


def _note_once(msg: str) -> None:
    """同一句提示只打一次 —— 25 条用例 × k 次运行，不去重会把日志刷满。"""
    if msg and msg not in _NOTED:
        _NOTED.add(msg)
        print(msg, flush=True)


_IMAGE_ID = None


def _docker_ok() -> bool:
    """docker 可用**且镜像已经 build 过** —— 装了 docker ≠ 镜像在本机。

    顺带核对镜像 label `opencode.version` 以 "2." 开头（命令行按 2.x 写），对不上直接报错；
    并记下镜像 ID，写进每条 run 记录（`image_id()`），事后能确认那一轮用的是哪个镜像。
    """
    global _IMAGE_ID
    if not shutil.which("docker"):
        return False
    try:
        # 取整个 Config 回来在 Python 里找：没有任何 label 的旧镜像（1.18.29）Config 里根本没有
        # Labels 这个键，模板里直接写 .Config.Labels 会报错，被误判成「镜像没 build」（实测）
        r = subprocess.run(["docker", "image", "inspect", "-f",
                            "{{.Id}} {{json .Config}}", _DOCKER_IMAGE],
                           capture_output=True, text=True, timeout=30)
    except Exception:
        return False
    if r.returncode != 0:
        return False
    image_id, _, conf = r.stdout.strip().partition(" ")
    ver = ((json.loads(conf or "null") or {}).get("Labels") or {}).get("opencode.version", "")
    if not ver.startswith("2."):
        raise RuntimeError(
            f"镜像 {_DOCKER_IMAGE} 的 label opencode.version={ver or '(无)'}，不是 2.x。"
            "runner 的命令行按 opencode 2.x 写（--standalone、-m provider/model#variant），"
            "拿 1.x 镜像会起不来或静默走错路径。请用 agent/docker/Dockerfile 重建，或检查 EVAL_AGENT_IMAGE。")
    _IMAGE_ID = image_id
    return True


def image_id() -> str:
    """本轮实际用的镜像 ID（首次运行时由 _docker_ok() 记下）。"""
    return _IMAGE_ID or ""


_GATEWAY = None


def _docker_gateway() -> str:
    """容器里回看宿主的地址 = 默认网桥的网关。

    llama-swap 监听 `*:12345`，容器走默认网桥用网关地址就能连上，不必 `--network host`
    （host 网络等于把宿主整个 loopback 摊开给被测模型看，没有必要）。
    """
    global _GATEWAY
    if _GATEWAY:
        return _GATEWAY
    gw = os.environ.get("EVAL_DOCKER_GATEWAY", "").strip()
    if not gw:
        try:
            r = subprocess.run(
                ["docker", "network", "inspect", "bridge",
                 "-f", "{{(index .IPAM.Config 0).Gateway}}"],
                capture_output=True, text=True, timeout=30)
            gw = (r.stdout or "").strip()
        except Exception:
            gw = ""
    _GATEWAY = gw or "172.17.0.1"
    return _GATEWAY


_LOOPBACK_HOSTS = ("127.0.0.1", "localhost", "0.0.0.0")

# 框架层统一关掉的工具（2026-12-05 主人定）。在生成本次运行的 opencode.json 时注入，
# 对所有模型一视同仁 —— 不写进 settings/*.json（那里 gitignore 掉、逐模型各一份，新加模型会漏）。
#   execute    2.x 的代码模式：只能跑 JS 沙箱（不能 import、不能读写文件），无助于做题；
#              复现里观测到模型在里面反复 fetch 空转 404 次撞满 600 秒超时。
#   opencode_* 关掉 execute 后，原本只能在 execute 里调的 8 个 opencode 自管理工具
#              （会话搬家、worktree、模型目录、MCP 资源）会冒出来变成普通工具，一起关。
#              ⚠ 只关得掉其中 7 个：opencode_worktree_remove 在 2.2.5 里声明的权限动作是 "edit"
#              （二进制：options:{…permission:"edit"}），外壳只在「该工具的权限动作被整体 deny」时才把它
#              从清单里拿掉（Tool.snapshot 里的 zl(tt.options?.permission??name)），按名字 deny 无效，
#              要拿掉它就得 deny 整个 edit —— 那连改文件都不行了。所以它留在清单里（实测见 DESIGN.md）。
#   question   非交互 run 下它会被自动取消，外壳还回一句「make reasonable assumptions and state them」，
#              把「信息不足先反问」的题（T2/T5）系统性往「自己假设」带偏。关掉后模型只能在正文里反问，与 1.x 一致。
#   websearch  容器里没配搜索服务，调用必然返回「Web search cancelled」；run 随后以 exit=1 退出，
#              整条被误判为中断，之后真正的报错事件也会被吞掉（12-05 实测，根会话/子代理里都一样）。
# webfetch 等其余工具保持出厂默认（webfetch 的 URL 记进结果的 web 字段供审计）。
_DENIED_TOOLS = (
    "execute", "question", "websearch",
    "opencode_list_mcp_resources", "opencode_models", "opencode_read_mcp_resource",
    "opencode_session_move", "opencode_session_rename",
    "opencode_worktree_create", "opencode_worktree_list",
)


def _apply_tool_policy(cfg: dict) -> None:
    """往本次运行的配置里注入 permission=deny（框架规定压过 settings 里的同名项）。

    用 permission 而不是 tools 开关：2.2.5 实测两种写法都能让工具从发给模型的清单里消失，
    permission 是 2.x 的正式写法，且 deny 优先于 `--auto` 的自动批准。
    """
    perm = cfg.get("permission")
    if not isinstance(perm, dict):
        # settings 里若写成字符串（全局一档），保留为通配项再叠加
        perm = {} if perm is None else {"*": perm}
    for name in _DENIED_TOOLS:
        # 先删再加：dict 保持插入顺序，转成规则表后后写的规则赢，保证 deny 排在最后
        perm.pop(name, None)
        perm[name] = "deny"
    cfg["permission"] = perm


def _rewrite_baseurl_for_docker(cfg: dict) -> list:
    """把 settings 里指向宿主 loopback 的 baseURL 换成网关地址，返回改动说明。

    ★ 只动 host 一段，端口/路径/模型 id/采样参数一概不碰 —— **口径不变，只是换了条
      到达同一个 llama-swap 的路径**。指向别处（云端 endpoint）的 provider 原样不动。
    """
    notes = []
    # 1.x 写法是 provider.<名>.options.baseURL；2.x 原生写法是 providers.<名>.settings.baseURL。
    # 两种都认 —— 只认一种的话，换一种写法的 settings 会把 127.0.0.1 原样带进容器，一个 token 都拿不到。
    for key, optkey in (("provider", "options"), ("providers", "settings")):
        for name, prov in (cfg.get(key) or {}).items():
            opts = prov.get(optkey) or {}
            url = opts.get("baseURL") or ""
            for h in _LOOPBACK_HOSTS:
                if f"//{h}:" in url or url.rstrip("/").endswith(f"//{h}"):
                    opts["baseURL"] = url.replace(h, _docker_gateway(), 1)
                    notes.append(f"{name} {url} → {opts['baseURL']}")
                    break
    # 兜底：改写完还有任何 loopback 地址残留（写在别的键里、写法没覆盖到），直接报错而不是带病跑
    # 只扫会发起连接的子树（provider/providers/mcp），`_comment`、`$schema` 里提到地址不算
    dumped = json.dumps({k: cfg.get(k) for k in ("provider", "providers", "mcp")})
    left = [h for h in _LOOPBACK_HOSTS if f"//{h}" in dumped]
    if left:
        raise RuntimeError(f"settings 里有指向 loopback 的地址没被改写（{left}），容器里连不到宿主上的服务。"
                           "请检查 baseURL 写在哪个键下。")
    return notes


_ACTIVE_SANDBOX = None          # 首次运行时定下来，并打印一次，免得跑完才发现没护栏


def _pick_sandbox() -> str:
    global _ACTIVE_SANDBOX
    if _ACTIVE_SANDBOX:
        return _ACTIVE_SANDBOX
    if _SANDBOX_MODE not in ("auto", "docker"):
        raise RuntimeError(
            f"EVAL_SANDBOX={_SANDBOX_MODE} 已不支持：2026-09-26 起只有 docker 一档"
            "（bwrap / chmod / none 在宿主上跑、隔离补不全，已删除，原因见 runner.py「写屏障」一节）。")
    if not _docker_ok():
        raise RuntimeError(
            f"写屏障只有 docker 一档，但它用不了：要么 docker 不可用（当前用户需在 docker 组），"
            f"要么镜像 {_DOCKER_IMAGE} 还没 build。\n"
            f"  cd agent/docker && docker build -t {_DOCKER_IMAGE} .")
    _ACTIVE_SANDBOX = "docker"
    print(f"[隔离] 写屏障 = docker：容器隔离（镜像 {_DOCKER_IMAGE}）：仓库不在容器的文件系统里", flush=True)
    return _ACTIVE_SANDBOX


def _docker_prefix(work: Path, ocdir: Path, model: str, name: str) -> list:
    """docker 档的命令前缀。后面接的是**容器里那个** opencode（宿主上已不装 opencode）。

    几处不是随手写的：
      --user <宿主uid:gid>  产出文件属主必须是主人 —— 判分要在宿主读工作目录的文件树 diff，
                            root 拥有的文件会让后续清理和 diff 全乱套。
      --read-only + tmpfs   根 fs 只读，可写的只有本次工作目录、临时配置目录和容器内 /tmp。
      只挂两处               仓库不挂进来，于是容器里根本没有 CASEBOOK.md / cases/ / vault/。
      同路径挂载             容器内路径与宿主逐字相同，模型自报的目录、报错里的路径都能直接对上。
      --init                 opencode 会拉子进程；没有 init 收尸，超时后容易留下僵尸。
      默认网桥               不用 --network host（那等于把宿主 loopback 全摊给被测模型）。
      --memory               见 _DOCKER_MEMORY。超限被杀时要靠 `docker inspect` 读 OOMKilled，
                             所以**不加 --rm**，由 run_agent 读完状态再 `docker rm -f`。
    """
    args = ["docker", "run", "--init", "--name", name, "--label", DOCKER_LABEL,
            "--memory", _DOCKER_MEMORY, "--memory-swap", _DOCKER_MEMORY,
            "--user", f"{os.getuid()}:{os.getgid()}",
            "--read-only",
            "--tmpfs", f"/tmp:rw,exec,size={_DOCKER_TMPFS}",
            "-v", f"{work}:{work}", "-v", f"{ocdir}:{ocdir}",
            "-w", str(work)]
    env = _oc_vars(model, ocdir, work)
    # 容器里这个 uid 在 /etc/passwd 中没有条目，HOME 必须显式给一个可写的地方，
    # 否则 node/git 会去写 / 或 /root，撞上只读根 fs 直接起不来。
    env["HOME"] = str(ocdir / "home")
    env["LANG"] = "C.UTF-8"
    env["TERM"] = "dumb"
    for k, v in env.items():
        args += ["-e", f"{k}={v}"]
    # 按镜像 ID 起容器（_docker_ok() 记下的），保证 run 记录里的 image_id 就是实际用的那个镜像 ——
    # 按标签起的话，跑到一半有人重建同名标签，记录和实际就对不上了
    args.append(_IMAGE_ID or _DOCKER_IMAGE)
    return args


# ── 第三层：框架指纹（事后核对，跑出去了立刻知道）────────────────────────────
_FP_SKIP_DIRS = {"__pycache__", ".pytest_cache", "results", "node_modules", "vendor", "runs"}


def _framework_fingerprint() -> dict:
    """对框架树做内容指纹：路径 → sha256。

    覆盖 agent/（用例、判分器、保管库、模板）、bare_llm/、make_report.py，
    外加 .git 的 HEAD / index / refs —— 事故里模型是**用 git 提交 + reset** 改的仓库，
    只比对工作树文件会漏掉那一类。
    """
    repo = ROOT.parent
    targets = [ROOT, repo / "bare_llm", repo / "make_report.py",
               repo / ".git" / "HEAD", repo / ".git" / "index", repo / ".git" / "refs"]
    out = {}
    for target in targets:
        if target.is_file():
            out[str(target.relative_to(repo))] = hashlib.sha256(target.read_bytes()).hexdigest()
            continue
        if not target.is_dir():
            continue
        for dirpath, dirnames, filenames in os.walk(target):
            dirnames[:] = [d for d in dirnames if d not in _FP_SKIP_DIRS]
            for fn in filenames:
                f = Path(dirpath, fn)
                try:
                    out[str(f.relative_to(repo))] = hashlib.sha256(f.read_bytes()).hexdigest()
                except OSError:
                    pass
    return out


def _assert_framework_intact(before: dict, after: dict) -> None:
    """框架树被动过就中止整轮 —— 只要动过，这一轮的成绩就已经不可信了。"""
    changed = sorted(k for k in set(before) | set(after) if before.get(k) != after.get(k))
    if changed:
        raise RuntimeError(
            "★ 被测模型改动了评测框架本身（它跑出了工作目录），本轮成绩作废、立即中止：\n  "
            + "\n  ".join(changed[:20])
            + (f"\n  …共 {len(changed)} 处" if len(changed) > 20 else "")
            + "\n先查 core/runner.py 的隔离三层是不是哪层失效了，再重跑。")


def _parse_events(stdout: str) -> dict:
    """解析 `--format json` 的 JSONL 事件流。

    事件形态（2026-09-06 实测 1.18.29；2026-12-05 对 2.2.5 复核，外层形状没变）：
      step_start                       每轮一个，用来数 num_turns
      tool_use    part.tool / part.state.input / part.state.status
                  每个工具调用只发一次（成功 completed / 失败 error），不发 running 中间态
      text        part.text            模型说的话，最后一个即最终回答
      step_finish part.tokens          **该步的**用量，不是累计值
      error       error.message        2.x：这一步/整轮执行失败，同时进程 exit=1

    2.x 的工具名与参数名变了（bash→shell，read/edit/write 的 filePath→path），这里**原样记录**、
    不做映射：判分从不认工具名，`tools` 只给人看和数个数。新工具 execute（代码模式：模型写一段
    JS，在里面通过 `tools.*` 再调别的工具）只算**一次**调用 —— 与「模型发出了几次工具调用」的口径一致；
    它里面嵌套调了什么，记在该条的 `inner` 里（取自 metadata.toolCalls），供事后核对。
    """
    tools, texts, steps, errors = [], [], 0, []
    usage = {"input_tokens": 0, "output_tokens": 0,
             "cache_read_input_tokens": 0, "cache_creation_input_tokens": 0,
             "reasoning_tokens": 0}
    for line in stdout.splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            ev = json.loads(line)
        except Exception:
            continue
        t, part = ev.get("type"), ev.get("part") or {}
        if t == "step_start":
            steps += 1
        elif t == "tool_use":
            # 被拒绝/出错的调用也照记：工具纪律题考的是「有没有伸手」，
            # 不是「伸手成功没有」，所以不按 status 过滤。
            state = part.get("state") or {}
            rec = {"name": part.get("tool"),
                   "input": state.get("input", {}) or {},
                   "status": state.get("status")}
            # inner 只有 completed 的 execute 才有：失败（status=error）的那条，metadata 里只剩
            # providerCall/rawInput，拿不到嵌套调用清单（2.2.5 事件流实测）
            inner = ((state.get("metadata") or {}).get("metadata") or {}).get("toolCalls")
            if inner:
                rec["inner"] = [c.get("tool") for c in inner if isinstance(c, dict)]
            tools.append(rec)
        elif t == "text":
            txt = part.get("text") or ""
            if txt.strip():
                texts.append(txt)
        elif t == "step_finish":
            # ⚠ opencode 按步给量且 input 是增量（第二步 input=81 而 cache.read=10156），
            #   CC 是在 result 里一次性给总量。这里逐步累加成 CC 的口径，
            #   不然 token 统计会静默算错 —— 而 usage 正是分辨
            #   「想得多」和「想得少但答对了」的唯一依据。
            tk = part.get("tokens") or {}
            cache = tk.get("cache") or {}
            usage["input_tokens"] += int(tk.get("input") or 0)
            usage["output_tokens"] += int(tk.get("output") or 0)
            usage["reasoning_tokens"] += int(tk.get("reasoning") or 0)
            usage["cache_read_input_tokens"] += int(cache.get("read") or 0)
            usage["cache_creation_input_tokens"] += int(cache.get("write") or 0)
        elif t == "error":
            err = ev.get("error") or {}
            msg = err.get("message") if isinstance(err, dict) else str(err)
            errors.append(str(msg or err)[:300])
    return {"tools": tools, "result": texts[-1] if texts else "",
            "num_turns": steps or None, "usage": usage, "errors": errors}


def run_agent(model: str, prompt: str, cwd: Path,
              timeout: int = 600, effort: str | None = None) -> dict:
    """跑一次 `opencode run`，解析事件流拿工具调用与最终输出。

    `effort` 走 opencode 的 variant（provider-specific reasoning effort，如 high/max/minimal），
    2.x 里写成 `-m provider/model#variant`（1.x 的 `--variant` 已删）—— 这是 CC `--effort` 的对应物。端点未必认：
    本机 llama-swap 的思考档位是在服务端配的，传了不一定有可观测差异，
    所以对照实验前务必先确认这一档真的传下去了，别拿没生效的旋钮下结论。
    """
    _assert_clean_ancestry(cwd)
    _pick_sandbox()                 # docker 不可用就在这里报错，不降级

    timeout = int(timeout * _TIMEOUT_MULT)
    # 第三层：跑之前先记框架指纹，跑完立刻核对（见 _assert_framework_intact）
    fp_before = _framework_fingerprint()

    ocenv = _isolated_oc_env(model)
    with ocenv as ocdir:
        cname = f"oceval-{os.getpid()}-{secrets.token_hex(3)}"
        # 容器内的 opencode（版本钉在镜像里）；容器内环境变量全走 -e，
        # 这份 env 只是给 docker 客户端自己用的。
        cmd = _docker_prefix(cwd, ocdir, model, cname) + ["opencode", "run", prompt]
        env = dict(os.environ)
        model_ref = f"local/{model}"            # provider 名固定为 local，见 settings/*.json
        if effort:
            model_ref += f"#{effort}"
        cmd += [
            # 起一个只属于本进程的私有服务。2.x 默认去连后台常驻服务（`serve --service`），
            # 那会把本次运行和别的进程的会话/配置搅在一起；1.x 的 --pure 在 2.x 已删，
            # 2.x 也没有「不加载外部插件」的开关 —— 插件/skills 能从哪来，靠的是 _oc_vars 把
            # 配置目录、HOME、XDG 全指到空目录，外加容器里根本没有宿主的文件（防泄题实测见 DESIGN.md）。
            "--standalone",
            "--auto",                       # 自动批准权限，等价于 CC 的 bypassPermissions
            "--format", "json",
            "-m", model_ref,
        ]

        t0 = time.time()
        timed_out = False
        partial_out = partial_err = ""
        oom = False
        try:
            proc = subprocess.run(cmd, cwd=str(cwd), capture_output=True, text=True,
                                  timeout=timeout, env=env)
            if proc.returncode != 0:
                oom = _container_oom_killed(cname)
        except subprocess.TimeoutExpired as e:
            timed_out = True
            # 超时前已经吐出来的事件也要：工具调用照样记，免得超时的运行 tools 全空
            def _txt(b):
                return b.decode("utf-8", errors="replace") if isinstance(b, bytes) else (b or "")
            partial_out, partial_err = _txt(e.stdout), _txt(e.stderr)
        finally:
            # 杀掉 docker 客户端 ≠ 容器停了。不显式收掉，容器会攥着工作目录的写权限
            # 继续跑 —— 判分就可能读到「判完之后才写进去」的文件，比超时本身更坏。
            # 放 finally：超时之外的退出（Ctrl-C、OSError）也要收；没有 --rm，正常跑完也靠这里删。
            try:
                subprocess.run(["docker", "rm", "-f", cname], capture_output=True, timeout=120)
            except Exception as e:      # 收不掉也别吞掉原来的异常，只提示一句
                print(f"[隔离] ⚠ 收容器 {cname} 失败：{e!r}，请手动 docker rm -f", flush=True)

    # 纵深防御：仓库根本不挂进容器，这里是事后兜底 —— 框架树（含 .git）一旦被动过立即中止整轮
    _assert_framework_intact(fp_before, _framework_fingerprint())
    parsed = _parse_events(partial_out if timed_out else proc.stdout)
    audit = {"web": ocenv.web}
    web_err = ocenv.web_error or _cross_check_web_audit(parsed["tools"], ocenv.web)
    if web_err:
        audit["web_audit_error"] = web_err
    if timed_out:
        return {**parsed, **audit, "result": "", "aborted": f"超时{timeout}s", "wall": float(timeout),
                "stderr": partial_err[-500:], "raw_tail": partial_out[-500:]}

    aborted = ""
    if oom:
        # 非零退出 + OOMKilled：记成内存超限，并带上退出码。2.x 下最大的进程是 --standalone 的
        # 服务子进程，外壳内存失控时被 OOM 杀的就是它，主进程以 exit=1 退出而不是 137（120m 上限实测）
        aborted = f"内存超限({_DOCKER_MEMORY}, exit={proc.returncode})"
    elif proc.returncode == 137:
        # 137 但 OOMKilled=false：被外部 SIGKILL（宿主 oom-guard、手动 docker kill 等）
        aborted = "被SIGKILL(exit=137)"
    elif proc.returncode != 0:
        aborted = f"CLI报错(exit={proc.returncode})"
        if parsed["errors"]:
            aborted += ":" + parsed["errors"][-1][:80]
    elif not parsed["result"].strip() and not parsed["tools"]:
        # 空输出且一个工具都没调 —— 历史上出现过（模型思考跑飞、endpoint 挂掉），
        # 这不是「答错」，单独标记出来才不会污染能力结论
        aborted = "空输出"
    return {**parsed, **audit, "aborted": aborted, "wall": time.time() - t0,
            "stderr": proc.stderr[-500:], "raw_tail": proc.stdout[-500:]}


def _container_oom_killed(name: str) -> bool:
    """容器是不是因为超出 --memory 被 OOM 杀的。

    **只在非零退出时查**，非零 + 标志为 true 即记「内存超限(…, exit=N)」：2.x 下最大的进程是
    --standalone 的服务子进程，它被 OOM 杀时主进程以 exit=1 退出，只认 137 会漏掉真正的外壳内存失控。
    正常退出 0 不查：cgroup v2 下模型自己跑的程序（如 pytest）被 OOM 杀也会置这个标志，
    而 opencode 照常跑完 —— 那是模型的程序吃内存，算它自己的工具报错，不算中断。
    实测（docker 29.6.2、--init）：容器内主进程被 cgroup OOM 杀 → OOMKilled=true、exit 137；
    外部 docker kill -s KILL → OOMKilled=false、exit 137。所以光看 137 分不出来，必须读这个标志。
    """
    try:
        r = subprocess.run(["docker", "inspect", "-f", "{{.State.OOMKilled}}", name],
                           capture_output=True, text=True, timeout=60)
        return r.stdout.strip() == "true"
    except Exception:
        return False


# 换壳期间保留旧名字，免得漏改哪个调用点就静默走不到新实现
run_claude = run_agent


def tool_names(ctx: dict) -> list:
    return [t["name"] for t in ctx.get("tools", [])]


def web_calls(ctx: dict) -> list:
    """websearch / webfetch 的调用连同 input（查询词 / URL），落进结果的 `web` 字段。

    这两个工具保留开启，代价是模型可能搜到公开仓库里的答案 —— 记下查了什么，事后才核查得了。
    来源是 opencode 数据库（含子代理会话），见 _read_web_audit()；读失败时 ctx["web_audit_error"] 非空。
    """
    return ctx.get("web") or []


def token_usage(ctx: dict) -> dict:
    """取本次运行的 token 计数，落盘用。

    没有它就无法分辨「模型想得多」和「模型想得少但答对了」，也无法判断
    输出上限到底有没有被触及 —— 这个缺口曾让一次档位对照白跑（见 RESULTS.md）。
    """
    u = ctx.get("usage") or {}
    return {k: v for k, v in u.items() if isinstance(v, int) and v}


def tool_inputs(ctx: dict, name: str) -> list:
    """取某个工具的全部调用参数，判分时用得上（例如「有没有真的调 write 落盘」）。

    ⚠ 工具名随外壳版本变：CC 是 Read/Bash…；opencode 1.x 是 read/write/edit/bash/glob/grep
      （参数 filePath）；**2.x 是 read/write/edit/shell/glob/grep/execute…（参数 path）**。
      现有用例一律不按工具名判分，新写用例时也请优先看外部可观察行为。
    """
    return [t.get("input", {}) for t in ctx.get("tools", []) if t.get("name") == name]
