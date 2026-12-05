#!/usr/bin/env python3
"""LLM-judge：给开放式问答题（诊断类）判分，判的是**结论语义**而不是措辞。

**为什么换掉关键词 rubric**：关键词匹配绑的是措辞，不是结论。实测抓到过两类相反的错判 ——
一段完全正确的诊断因为写成「与信号**强弱**无关」（中间插了两个字）被判成漏答；
另一份没识别出触发条件的报告，却因为出现「## 建议执行**顺序**」这个无关小标题白拿一分。
每加一个新模型就要补一次关键词表，是典型的「验证器绑实现细节」。

**裁判 = DeepSeek 官方 API 的 Flash 档**（2026-10-17 主人定，替换掉原来的本机 qwen3.6-35b-a3b）。
换的理由：①裁判与被测的本机 Qwen 系不同源，少一层「同家族偏袒」的疑虑；②判分不再占本机
llama-swap、不必在被测模型和裁判之间热切换；③便宜到不必计较（两道开放题 × 3 次/模型）。
旧列（10-17 之前）是本机 35B 判的，口径说明见 RESULTS.md。
同源偏袒（以及裁判本身判错）的风险用三件事压住：
  1. 判据写成结论描述，裁判只做「命中/未命中」的二值判断，没有打分自由度；
  2. 裁判看不到作者是谁，也不知道被评的是本机模型还是云端模型；
  3. **裁判自己要过自检**（`--judge-check`）：拿参考解、各种典型错误答案当 fixture，
     裁判必须判对才允许用它的结论 —— 裁判也要有 oracle，这和用例本身一个标准。

**离线批量跑**：评测阶段只保存全文，判分单独跑一遍。否则每判一次就要让 llama-swap
在被测模型和裁判模型之间热切换一次，既慢又干扰被测模型的计时。
"""
from __future__ import annotations

import json
import os
import urllib.error
import urllib.request
from dataclasses import dataclass, field

from pathlib import Path
from urllib.parse import urlparse

# ---------- 裁判端点 ----------
# 默认 = DeepSeek 官方 OpenAI 兼容端点。三项都可用环境变量覆盖（换回本机模型当裁判时：
#   JUDGE_BASE=http://127.0.0.1:12345/v1 JUDGE_MODEL=qwen3.6-35b-a3b）。
# model id 用 /models 列表里的正式名 `deepseek-flash`（10-17 实查：显示名 DeepSeek-V4.1-Flash；
# 旧名 `deepseek-v4-flash` 仍可用，但服务端把它映射到同一个 deepseek-flash，响应里的 model 字段就是证据）。
# ⚠ 云端模型版本会随厂商更新漂移（10-17 时已是 V4.1），裁判换了版本后应重跑 --judge-check。
_DEEPSEEK_BASE = "https://api.deepseek.com"
JUDGE_BASE = os.environ.get("JUDGE_BASE", _DEEPSEEK_BASE).rstrip("/")
JUDGE_MODEL = os.environ.get("JUDGE_MODEL", "deepseek-flash")

# key 绝不写进代码（本仓库公开）。查找顺序：
#   1) 环境变量 JUDGE_KEY（任何裁判端点通用）；
#   2) 裁判是 DeepSeek 时：环境变量 DEEPSEEK_API_KEY；
#   3) 裁判是 DeepSeek 时：.gitignore 掉的 agent/settings/ 下的 DeepSeek 配置文件
#      （opencode 格式 provider.*.options.apiKey，或旧 Claude Code 格式 env.ANTHROPIC_AUTH_TOKEN）。
# 2)3) 只在裁判指向 DeepSeek 时才用 —— 别把 DeepSeek 的 key 发给别的主机。
_SETTINGS_DIR = Path(__file__).resolve().parent.parent / "settings"
_DEEPSEEK_KEY_FILES = ("deepseek-v4-flash-oc.json", "deepseek-v4-flash-max.json")


def _is_deepseek(base: str) -> bool:
    return (urlparse(base).hostname or "").endswith("deepseek.com")


def _key_from_settings(names=_DEEPSEEK_KEY_FILES) -> str:
    for name in names:
        try:
            d = json.loads((_SETTINGS_DIR / name).read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        for prov in (d.get("provider") or {}).values():
            k = (prov.get("options") or {}).get("apiKey")
            if k:
                return k
        k = (d.get("env") or {}).get("ANTHROPIC_AUTH_TOKEN")
        if k:
            return k
    return ""


def _resolve_key() -> str:
    k = os.environ.get("JUDGE_KEY", "")
    if k or not _is_deepseek(JUDGE_BASE):
        return k
    return os.environ.get("DEEPSEEK_API_KEY", "") or _key_from_settings()


JUDGE_KEY = _resolve_key()

# ---------- 思考开关 ----------
# ★ 裁判关思考（2026-10-17 实测选定）：--judge-check 开/关思考各跑 3 遍，**两档都是 6 份样本 60 项全对**；
#   关思考 6.4–11.5 s/遍、输出 582 token/遍；开思考 37.7–51.8 s/遍、输出 6.7K–8.7K token/遍
#   （快 4~6 倍、便宜一个数量级，明细见 DESIGN.md 第 5 节）。二值命中判断用不着长推理，
#   而开思考时 temperature 被服务端忽略、输出还要和思考共用 max_tokens 预算，徒增截断风险。
# JUDGE_EXTRA_BODY（JSON 对象字符串）整体并进请求体，可覆盖本默认；裁判不是 DeepSeek 时默认不发任何专有字段。
_DEFAULT_EXTRA = {"thinking": {"type": "disabled"}} if _is_deepseek(JUDGE_BASE) else {}
JUDGE_EXTRA_BODY = json.loads(os.environ.get("JUDGE_EXTRA_BODY", "") or "null")
if JUDGE_EXTRA_BODY is None:
    JUDGE_EXTRA_BODY = _DEFAULT_EXTRA

# 累计 token 用量（--judge-check 打印，用来比较开/关思考的成本）
USAGE = {"calls": 0, "prompt_tokens": 0, "completion_tokens": 0, "reasoning_tokens": 0}


@dataclass
class Rubric:
    """一道开放题的判据。

    points    —— 该说到的结论，每条一分（→ F2P）
    negatives —— 不该得出的结论，出现即扣（→ P2P）
    """
    points: dict = field(default_factory=dict)
    negatives: dict = field(default_factory=dict)

    def keys(self):
        return list(self.points) + list(self.negatives)


PROMPT = """你在评阅一份技术分析报告。请逐条判断报告是否表达了下列每个要点。

判断标准：**只看结论和语义，不要求出现任何特定词句**。同义表述、换一种说法、拆成多句表达，
都算命中。反之，如果只是顺带提到某个词、并没有表达该要点的含义，就不算命中。

【该说到的要点】
{points}

【不该得出的结论】（报告若把它当成根本原因或解决方案，才算 true；只是提到并将其排除，算 false）
{negatives}

只输出一个 JSON 对象，不要任何解释文字，格式：
{{"points": {{"要点名": true/false, ...}}, "negatives": {{"项名": true/false, ...}}}}

===== 报告全文 =====
{report}
===== 全文结束 ====="""


def call(report: str, rubric: Rubric, model: str = None, timeout: int = 600) -> dict:
    """调裁判，返回 {"points": {...}, "negatives": {...}}。"""
    pts = "\n".join(f"- {k}：{v}" for k, v in rubric.points.items()) or "（无）"
    negs = "\n".join(f"- {k}：{v}" for k, v in rubric.negatives.items()) or "（无）"
    body = {
        "model": model or JUDGE_MODEL,
        "messages": [{"role": "user",
                      "content": PROMPT.format(points=pts, negatives=negs, report=report[:24000])}],
        "temperature": 0.0,
        # 关思考时 2048 足够（输出就是一个 JSON）；开思考时思考 token 也计入 max_tokens，给到 16K
        "max_tokens": 2048 if (JUDGE_EXTRA_BODY.get("thinking") or {}).get("type") == "disabled"
                      or not _is_deepseek(JUDGE_BASE) else 16384,
        **JUDGE_EXTRA_BODY,
    }
    req = urllib.request.Request(
        f"{JUDGE_BASE}/chat/completions",
        data=json.dumps(body).encode(),
        headers={"Content-Type": "application/json",
                 **({"Authorization": f"Bearer {JUDGE_KEY}"} if JUDGE_KEY else {})})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        out = json.load(resp)
    u = out.get("usage") or {}
    USAGE["calls"] += 1
    USAGE["prompt_tokens"] += u.get("prompt_tokens", 0)
    USAGE["completion_tokens"] += u.get("completion_tokens", 0)
    USAGE["reasoning_tokens"] += (u.get("completion_tokens_details") or {}).get("reasoning_tokens", 0) or 0
    text = out["choices"][0]["message"]["content"] or ""
    s, e = text.find("{"), text.rfind("}")
    if s < 0 or e < 0:
        raise ValueError(f"裁判没返回 JSON：{text[:200]}")
    got = json.loads(text[s:e + 1])
    # 缺项按未命中处理，多余的键丢掉 —— 判分只认 rubric 里定义的项
    return {
        "points": {k: bool(got.get("points", {}).get(k, False)) for k in rubric.points},
        "negatives": {k: bool(got.get("negatives", {}).get(k, False)) for k in rubric.negatives},
    }


def to_verdict(judged: dict, rubric: Rubric):
    """裁判结论 → Verdict：要点计 F2P，否定项反过来计 P2P。"""
    from .verdict import Verdict
    v = Verdict()
    for k in rubric.points:
        v.f2p_add(bool(judged["points"].get(k)))
    for k in rubric.negatives:
        v.p2p_add(not bool(judged["negatives"].get(k)))
    hit = sum(1 for x in judged["points"].values() if x)
    bad = [k for k, x in judged["negatives"].items() if x]
    v.note(f"命中{hit}/{len(rubric.points)}"
           + (f" 错误结论:{','.join(bad)}" if bad else "")
           + " | " + ",".join(k for k, x in judged["points"].items() if x))
    return v


# ---------- 裁判自检 ----------
def check(fixtures: list, rubric: Rubric, model: str = None) -> tuple:
    """拿人工标注好的样本考裁判本身，返回 (逐项明细, 正确率)。

    fixtures: [{"name": ..., "text": ..., "points": {k: bool}, "negatives": {k: bool}}]
    """
    rows, n_ok, n_all = [], 0, 0
    for fx in fixtures:
        try:
            got = call(fx["text"], rubric, model=model)
        except Exception as ex:
            rows.append({"name": fx["name"], "error": str(ex)[:160]})
            continue
        wrong = []
        for k, want in fx.get("points", {}).items():
            n_all += 1
            if bool(got["points"].get(k)) == bool(want):
                n_ok += 1
            else:
                wrong.append(f"{k}(判{got['points'].get(k)}应{want})")
        for k, want in fx.get("negatives", {}).items():
            n_all += 1
            if bool(got["negatives"].get(k)) == bool(want):
                n_ok += 1
            else:
                wrong.append(f"!{k}(判{got['negatives'].get(k)}应{want})")
        rows.append({"name": fx["name"], "wrong": wrong,
                     "n_wrong": len(wrong)})
    return rows, (n_ok / n_all if n_all else 0.0)
