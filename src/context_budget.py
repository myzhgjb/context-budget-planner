# -*- coding: utf-8 -*-
"""上下文预算规划器。

参考 microsoft/FreeHand 的「模型自主管理上下文」思路，独立重写为：
在固定的 token 预算下，为每条上下文消息计算保留价值，做出
KEEP / COMPRESS / SUMMARIZE / DROP 四类决策，让 Agent 在长对话中
不会把窗口撑爆，也不会丢掉高价值信息。

纯 Python 标准库，零第三方依赖。
"""
from __future__ import annotations

import re
import time
from dataclasses import dataclass, field
from enum import Enum
from typing import Iterable


class MessageKind(str, Enum):
    SYSTEM = "system"
    USER = "user"
    ASSISTANT = "assistant"
    TOOL = "tool"
    SUMMARY = "summary"


class Decision(str, Enum):
    KEEP = "keep"
    COMPRESS = "compress"
    SUMMARIZE = "summarize"
    DROP = "drop"


@dataclass
class BudgetConfig:
    """预算配置。

    max_tokens    : 上下文窗口上限
    reserve_ratio : 预留给本轮回复的比例（0~1）
    recent_turns  : 最近多少轮对话无条件保护
    tool_budget   : 单条工具结果的压缩目标 token
    half_life     : 时间衰减半衰期（秒）
    min_priority  : 低于此优先级的消息在紧张时优先丢弃
    """

    max_tokens: int = 2000
    reserve_ratio: float = 0.2
    recent_turns: int = 4
    tool_budget: int = 120
    half_life: float = 3600.0
    min_priority: int = 0

    def usable(self) -> int:
        return int(self.max_tokens * (1.0 - self.reserve_ratio))


@dataclass
class Message:
    mid: str
    role: MessageKind
    content: str
    tokens: int = 0
    ts: float = field(default_factory=time.time)
    priority: int = 5

    def __post_init__(self) -> None:
        if not self.tokens:
            self.tokens = TokenEstimator.estimate(self.content)


@dataclass
class PlanEntry:
    message: Message
    decision: Decision
    final_tokens: int
    reason: str


@dataclass
class PlanResult:
    entries: list[PlanEntry]
    kept_tokens: int
    budget: int
    now: float

    def kept(self) -> list[PlanEntry]:
        return [e for e in self.entries if e.decision in (Decision.KEEP, Decision.COMPRESS)]

    def dropped(self) -> list[PlanEntry]:
        return [e for e in self.entries if e.decision == Decision.DROP]

    def summarized(self) -> list[PlanEntry]:
        return [e for e in self.entries if e.decision == Decision.SUMMARIZE]

    def render(self) -> str:
        """按时间顺序渲染最终进入上下文的文本。"""
        lines: list[str] = []
        for e in sorted(self.entries, key=lambda x: x.message.ts):
            if e.decision in (Decision.KEEP, Decision.COMPRESS):
                lines.append(f"[{e.message.role.value}] {e.message.content}")
            elif e.decision == Decision.SUMMARIZE:
                lines.append(f"[summary] {e.message.content}")
        return "\n".join(lines)

    def report(self) -> str:
        counts: dict[str, int] = {}
        for e in self.entries:
            counts[e.decision.value] = counts.get(e.decision.value, 0) + 1
        detail = " ".join(f"{k}={v}" for k, v in sorted(counts.items()))
        return (
            f"budget={self.budget} used={self.kept_tokens} "
            f"ratio={self.kept_tokens / self.budget:.0%} | {detail}"
        )


class TokenEstimator:
    """轻量 token 估算：中文/全角字符按 1，英文按 4 字符 1 token。"""

    _cjk = re.compile(r"[\u4e00-\u9fff\u3000-\u303f\uff00-\uffef]")
    _word = re.compile(r"[A-Za-z0-9_]+")

    @classmethod
    def estimate(cls, text: str) -> int:
        if not text:
            return 0
        cjk = len(cls._cjk.findall(text))
        word_list = cls._word.findall(text)
        words = len(word_list)
        consumed = cjk + sum(len(w) for w in word_list)
        # 只统计非空白、且未被上面计入的字符（标点等）
        other = sum(1 for ch in text if not ch.isspace()) - consumed
        return max(1, cjk + words + (other + 3) // 4)


class ContextBudgetPlanner:
    """有状态的上下文预算规划器。"""

    _ROLE_WEIGHT = {
        MessageKind.SYSTEM: 1000.0,
        MessageKind.USER: 12.0,
        MessageKind.ASSISTANT: 8.0,
        MessageKind.TOOL: 4.0,
        MessageKind.SUMMARY: 6.0,
    }

    def __init__(self, config: BudgetConfig | None = None) -> None:
        self.config = config or BudgetConfig()
        self.messages: list[Message] = []
        self._seq = 0

    def add(self, role: MessageKind | str, content: str, *, priority: int = 5,
            ts: float | None = None, tokens: int | None = None) -> Message:
        if isinstance(role, str):
            role = MessageKind(role)
        self._seq += 1
        msg = Message(
            mid=f"m{self._seq:04d}",
            role=role,
            content=content,
            tokens=tokens if tokens is not None else TokenEstimator.estimate(content),
            ts=ts if ts is not None else time.time(),
            priority=priority,
        )
        self.messages.append(msg)
        return msg

    def add_many(self, specs: Iterable[tuple]) -> None:
        for spec in specs:
            self.add(*spec)

    def _recency_score(self, msg: Message, now: float) -> float:
        age = max(0.0, now - msg.ts)
        return 0.5 ** (age / self.config.half_life)

    def score(self, msg: Message, now: float, order: int) -> float:
        """保留价值：角色权重 × 优先级 × 时间衰减 × 位置微增益。"""
        role = self._ROLE_WEIGHT.get(msg.role, 1.0)
        priority = max(1, msg.priority)
        recency = self._recency_score(msg, now)
        # 越靠后的消息略微加分，避免同分时丢弃更新的内容
        position = 1.0 + order / max(1, len(self.messages)) * 0.1
        return role * priority * recency * position

    @staticmethod
    def _compress_tool(content: str, budget: int) -> str:
        """压缩工具结果：保留错误行、首尾行，中间用省略号。"""
        lines = [ln.strip() for ln in content.splitlines() if ln.strip()]
        if not lines:
            return "(empty tool output)"
        errors = [ln for ln in lines if re.search(r"error|fail|trace|异常|失败", ln, re.I)]
        keep: list[str] = []
        keep.extend(errors[:3])
        for ln in (lines[0], lines[-1]):
            if ln not in keep:
                keep.append(ln)
        if len(keep) < len(lines):
            keep.insert(min(2, len(keep)), f"... ({len(lines) - len(keep)} lines omitted) ...")
        text = "\n".join(keep)
        est = TokenEstimator.estimate(text)
        if est > budget:
            text = text[: max(20, budget * 3)]
        return text

    @staticmethod
    def _summarize(msgs: list[Message]) -> str:
        """把多条旧消息合成一条摘要，保留角色与关键片段。"""
        ordered = sorted(msgs, key=lambda m: m.ts)
        parts = []
        for m in ordered:
            snippet = m.content.replace("\n", " ")[:80]
            parts.append(f"{m.role.value}:{snippet}")
        head = " | ".join(parts)
        if len(head) > 300:
            head = head[:297] + "..."
        return f"前序摘要({len(msgs)}条)：{head}"

    def plan(self, now: float | None = None) -> PlanResult:
        """执行预算规划。"""
        now = now if now is not None else time.time()
        cfg = self.config
        budget = cfg.usable()
        if budget <= 0:
            raise ValueError("usable budget must be positive")

        # 1. 保护最近 N 轮与系统消息
        protected: set[str] = set()
        for m in self.messages:
            if m.role == MessageKind.SYSTEM:
                protected.add(m.mid)
        recent = sorted(self.messages, key=lambda m: m.ts)[-cfg.recent_turns:]
        for m in recent:
            protected.add(m.mid)

        scored = [
            (self.score(m, now, i), m)
            for i, m in enumerate(self.messages)
        ]
        # 分数高的先获得预算；同分按时间新到旧
        scored.sort(key=lambda x: (x[0], x[1].ts), reverse=True)

        decisions: dict[str, tuple[Decision, int, str]] = {}
        used = 0

        # 保护消息先占预算；若总量已超上限，迭代裁剪保护集（系统消息最后裁）
        protected_total = sum(m.tokens for _, m in scored if m.mid in protected)
        guard = 0
        while protected_total > budget and guard < 100:
            guard += 1
            candidates = [m for _, m in scored if m.mid in protected and m.tokens > 1]
            if not candidates:
                break
            # 优先裁剪最旧的非系统消息；system 排到最后
            candidates.sort(key=lambda m: (m.role == MessageKind.SYSTEM, m.ts))
            victim = candidates[0]
            new_len = max(1, int(len(victim.content) * 0.8))
            if new_len >= len(victim.content):
                new_len = len(victim.content) - 1
            victim.content = victim.content[:new_len]
            new_tokens = TokenEstimator.estimate(victim.content)
            protected_total -= (victim.tokens - new_tokens)
            victim.tokens = new_tokens

        for score, msg in scored:
            if msg.mid in protected:
                decisions[msg.mid] = (Decision.KEEP, msg.tokens, "保护消息（系统/最近轮次）")
                used += msg.tokens
                continue

            if used + msg.tokens <= budget:
                decisions[msg.mid] = (Decision.KEEP, msg.tokens, f"价值分 {score:.1f}，预算充足")
                used += msg.tokens
                continue

            # 预算不足：工具结果优先压缩
            if msg.role == MessageKind.TOOL and msg.tokens > cfg.tool_budget:
                text = self._compress_tool(msg.content, cfg.tool_budget)
                cost = min(msg.tokens, TokenEstimator.estimate(text))
                if used + cost <= budget:
                    decisions[msg.mid] = (Decision.COMPRESS, cost, "工具结果超长，压缩后保留")
                    used += cost
                    msg.content = text
                else:
                    decisions[msg.mid] = (Decision.DROP, 0, "压缩后仍超预算，丢弃")
                continue

            # 低优先级旧消息做摘要合并
            if msg.priority <= cfg.min_priority and score < 50:
                decisions[msg.mid] = (Decision.DROP, 0, "低优先级且陈旧，丢弃")
                continue

            # 尝试摘要（成本取原 token 的 25%）
            cost = max(1, msg.tokens // 4)
            if used + cost <= budget:
                decisions[msg.mid] = (Decision.SUMMARIZE, cost, "旧消息摘要保留要点")
                used += cost
                msg.content = self._summarize([msg])
                msg.role = MessageKind.SUMMARY
            else:
                decisions[msg.mid] = (Decision.DROP, 0, "预算耗尽，丢弃")

        entries: list[PlanEntry] = []
        for score, msg in scored:
            decision, tokens, reason = decisions[msg.mid]
            entries.append(PlanEntry(msg, decision, tokens, reason))

        return PlanResult(entries=entries, kept_tokens=used, budget=budget, now=now)

    def stats(self) -> dict:
        p = self.plan()
        return {
            "total": len(self.messages),
            "kept_tokens": p.kept_tokens,
            "budget": p.budget,
            "kept": len(p.kept()),
            "dropped": len(p.dropped()),
            "summarized": len(p.summarized()),
            "report": p.report(),
        }


class PolicyPreset:
    """三套可复用预算策略：保守 / 均衡 / 激进。

    把常见的预算配置固化成工厂方法，避免调用方重复拼参数；
    同时提供 compare() 在同一批消息上对比不同策略的效果。
    """

    @staticmethod
    def conservative() -> BudgetConfig:
        """保守：预留多、摘要阈值高，尽量不丢消息。"""
        return BudgetConfig(max_tokens=2000, reserve_ratio=0.3,
                            recent_turns=6, tool_budget=200,
                            half_life=7200.0, min_priority=1)

    @staticmethod
    def balanced() -> BudgetConfig:
        """均衡：默认配置。"""
        return BudgetConfig()

    @staticmethod
    def aggressive() -> BudgetConfig:
        """激进：预留少、工具压缩狠，优先塞进更多消息。"""
        return BudgetConfig(max_tokens=2000, reserve_ratio=0.1,
                            recent_turns=2, tool_budget=60,
                            half_life=1800.0, min_priority=4)

    @classmethod
    def all(cls) -> dict[str, BudgetConfig]:
        return {
            "conservative": cls.conservative(),
            "balanced": cls.balanced(),
            "aggressive": cls.aggressive(),
        }

    @staticmethod
    def compare(messages: list[Message], now: float | None = None) -> list[dict]:
        """在同一批消息上跑三套策略，输出对比表。"""
        rows: list[dict] = []
        for name, cfg in PolicyPreset.all().items():
            planner = ContextBudgetPlanner(cfg)
            # 深拷贝消息（plan 会修改 content/tokens）
            import copy
            planner.messages = [copy.deepcopy(m) for m in messages]
            result = planner.plan(now=now)
            rows.append({
                "policy": name,
                "budget": result.budget,
                "used": result.kept_tokens,
                "ratio": round(result.kept_tokens / result.budget, 3),
                "kept": len(result.kept()),
                "dropped": len(result.dropped()),
            })
        return rows


def estimate_conversation(messages: list[Message]) -> dict:
    """统计一批消息的 token 分布，辅助判断是否需要规划。"""
    if not messages:
        return {"count": 0, "total_tokens": 0, "avg": 0, "max": 0}
    tokens = [m.tokens for m in messages]
    return {
        "count": len(messages),
        "total_tokens": sum(tokens),
        "avg": round(sum(tokens) / len(tokens), 1),
        "max": max(tokens),
        "over_100": sum(1 for t in tokens if t > 100),
    }


def demo() -> str:
    """可复现的命令行演示，返回实测输出文本。"""
    planner = ContextBudgetPlanner(BudgetConfig(
        max_tokens=600, reserve_ratio=0.2, recent_turns=2, tool_budget=40,
    ))
    planner.add(MessageKind.SYSTEM, "你是库存分析助手，回答要简洁。", priority=10, ts=0)
    planner.add(MessageKind.USER, "查一下 A-100 的库存。", priority=6, ts=10)
    tool_output = "\n".join(
        [f"row {i}: sku=A-{i:03d} qty={i * 7}" for i in range(30)]
        + ["ERROR: partial timeout at shard 3"]
    )
    planner.add(MessageKind.TOOL, tool_output, priority=4, ts=20)
    planner.add(MessageKind.ASSISTANT, "A-100 当前库存 700 件。", priority=5, ts=30)
    planner.add(MessageKind.USER, "再查 B-200。", priority=6, ts=40)
    tool2 = "\n".join([f"row {i}: sku=B-{i:03d} qty={i * 3}" for i in range(20)])
    planner.add(MessageKind.TOOL, tool2, priority=3, ts=50)
    planner.add(MessageKind.ASSISTANT, "B-200 库存 570 件。", priority=5, ts=60)
    planner.add(MessageKind.USER, "生成总结。", priority=6, ts=70)

    result = planner.plan(now=100)
    lines = [
        "== 上下文预算规划器 ==",
        result.report(),
        "",
        "逐条决策：",
    ]
    for e in result.entries:
        lines.append(
            f"  {e.message.mid} {e.message.role.value:<8} "
            f"{e.decision.value:<9} {e.final_tokens:>4} tok | {e.reason}"
        )
    lines.append("")
    lines.append("最终上下文（前 6 行）：")
    for ln in result.render().splitlines()[:6]:
        lines.append("  " + ln[:100])
    return "\n".join(lines)


if __name__ == "__main__":
    print(demo())
