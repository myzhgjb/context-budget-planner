# -*- coding: utf-8 -*-
"""context-budget-planner 单元测试。"""
import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))
from context_budget import (  # noqa: E402
    BudgetConfig, ContextBudgetPlanner, Decision, Message, MessageKind, TokenEstimator,
)


class TestTokenEstimator(unittest.TestCase):
    def test_empty_text(self):
        self.assertEqual(TokenEstimator.estimate(""), 0)

    def test_cjk_counted_as_one_each(self):
        self.assertEqual(TokenEstimator.estimate("中文测试"), 4)

    def test_english_words(self):
        self.assertEqual(TokenEstimator.estimate("hello world"), 2)

    def test_mixed(self):
        self.assertGreater(TokenEstimator.estimate("hello 中文 world"), 2)


class TestBudgetConfig(unittest.TestCase):
    def test_usable_respects_reserve(self):
        self.assertEqual(BudgetConfig(max_tokens=1000, reserve_ratio=0.2).usable(), 800)

    def test_zero_budget_raises(self):
        p = ContextBudgetPlanner(BudgetConfig(max_tokens=10, reserve_ratio=1.0))
        with self.assertRaises(ValueError):
            p.plan()


class TestPlanner(unittest.TestCase):
    def setUp(self):
        self.p = ContextBudgetPlanner(BudgetConfig(
            max_tokens=500, reserve_ratio=0.2, recent_turns=2, tool_budget=30,
            half_life=100.0, min_priority=2,
        ))

    def test_system_message_always_kept(self):
        self.p.add(MessageKind.SYSTEM, "规则", priority=10, ts=0)
        self.p.add(MessageKind.USER, "问题" * 200, priority=1, ts=1)
        result = self.p.plan(now=10)
        sys_entry = next(e for e in result.entries if e.message.role == MessageKind.SYSTEM)
        self.assertEqual(sys_entry.decision, Decision.KEEP)

    def test_recent_turns_protected(self):
        for i in range(8):
            self.p.add(MessageKind.USER, f"msg{i}", ts=i)
        result = self.p.plan(now=20)
        recent = sorted(self.p.messages, key=lambda m: m.ts)[-2:]
        for m in recent:
            entry = next(e for e in result.entries if e.message.mid == m.mid)
            self.assertEqual(entry.decision, Decision.KEEP)

    def test_tool_result_compressed(self):
        # 用更紧的预算制造压缩场景
        p = ContextBudgetPlanner(BudgetConfig(
            max_tokens=120, reserve_ratio=0.2, recent_turns=1, tool_budget=20,
        ))
        p.add(MessageKind.USER, "查数据", ts=0)
        long_out = "\n".join(f"row {i}: value={i}" for i in range(50)) + "\nERROR: timeout"
        tool_msg = p.add(MessageKind.TOOL, long_out, priority=2, ts=1)
        p.add(MessageKind.USER, "继续", ts=2)  # 更晚的消息占据 recent 保护名额
        result = p.plan(now=1000)  # 时间衰减让工具分数下降
        tool_entry = next(e for e in result.entries if e.message.mid == tool_msg.mid)
        self.assertIn(tool_entry.decision, (Decision.COMPRESS, Decision.DROP))

    def test_used_tokens_never_exceed_budget(self):
        self.p = ContextBudgetPlanner(BudgetConfig(max_tokens=200, reserve_ratio=0.2))
        for i in range(20):
            self.p.add(MessageKind.USER, f"消息 {i} " * 30, priority=3, ts=i)
        result = self.p.plan(now=100)
        self.assertLessEqual(result.kept_tokens, result.budget)

    def test_render_order_is_chronological(self):
        for i in range(5):
            self.p.add(MessageKind.USER, f"m{i}", ts=i)
        result = self.p.plan(now=10)
        rendered = result.render()
        self.assertLess(rendered.index("m0"), rendered.index("m4"))

    def test_low_priority_dropped(self):
        self.p.add(MessageKind.SYSTEM, "规则", ts=0)
        for i in range(10):
            self.p.add(MessageKind.TOOL, "旧工具结果" * 20, priority=1, ts=i + 1)
        result = self.p.plan(now=10000)
        self.assertGreater(len(result.dropped()), 0)

    def test_stats_shape(self):
        self.p.add(MessageKind.USER, "hi", ts=0)
        s = self.p.stats()
        for key in ("total", "kept_tokens", "budget", "kept", "dropped", "summarized", "report"):
            self.assertIn(key, s)

    def test_demo_runs(self):
        from context_budget import demo
        out = demo()
        self.assertIn("上下文预算规划器", out)
        self.assertIn("逐条决策", out)


if __name__ == "__main__":
    unittest.main()
