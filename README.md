# context-budget-planner · 上下文预算规划器

> 让 Agent 在有限 token 窗口里自主决定「保留 / 压缩 / 摘要 / 丢弃」每一条上下文。

## 一、项目介绍

长任务 Agent 的上下文窗口是稀缺资源：工具输出、历史对话、系统提示挤在一起，很容易撑爆窗口或稀释关键信息。本项目把「上下文管理」抽象成一个确定性的规划问题：给每条消息打上角色权重、优先级、时间衰减分数，在预算约束下做出四类决策（KEEP / COMPRESS / SUMMARIZE / DROP），并生成人类可读的决策解释与最终上下文。

灵感来自 **microsoft/FreeHand**（GitHub Trending，2026-12）的「模型自主管理上下文」设计：不靠堆更多 token，而靠一套可解释的取舍策略。本项目是其**独立重写**，没有任何代码拷贝，算法与数据结构全部重新设计。

- 参考项目：https://github.com/microsoft/FreeHand
- 出处：GitHub Trending 日榜（2026-12-08 腾讯云开发者社区《GitHub 日榜趋势速报》收录）
- 差异：FreeHand 依赖前沿 LLM 自主决策；本项目是零依赖的确定性实现，适合单元测试与嵌入式场景。

## 二、核心架构

```
messages ──> TokenEstimator ──> score(role,priority,recency,position)
                                      │
                                      ▼
                          ContextBudgetPlanner.plan()
                           ├─ 保护集：system + 最近 N 轮（超预算时迭代裁剪）
                           ├─ 预算充足 → KEEP
                           ├─ 工具超长 → COMPRESS（保留错误行/首尾行）
                           ├─ 低价值旧消息 → SUMMARIZE / DROP
                           └─ 输出 PlanResult（entries + render + report）
```

关键设计：
- **TokenEstimator**：中文按字、英文按词、标点按 4 字符/token 估算，零依赖。
- **价值评分**：`角色权重 × 优先级 × 时间衰减(半衰期) × 位置微增益`，system 消息权重极高。
- **保护集裁剪**：当 system + 最近 N 轮本身就超预算时，迭代裁剪最旧消息直至达标，确保不越界。
- **工具压缩**：抽取错误行 + 首尾行，中间用省略行替代，保留排障最相关的信息。
- **可观测性**：每条决策附带 reason，PlanResult 可渲染最终上下文与统计报告。

## 三、目录结构

```
context-budget-planner/
├── src/context_budget.py        # 核心实现（约 300 行）
├── tests/
│   ├── test_context_budget.py   # 14 项单元测试
│   └── make_screenshots.py      # 微软雅黑截图脚本
├── screenshots/
│   ├── 01-tests.png             # unittest 真实输出截图
│   └── 02-demo.png              # demo 真实输出截图
├── README.md
└── .gitignore
```

## 四、运行过程（真实实测输出）

环境：Python 3.13，零第三方依赖，Windows / Linux 均可。

```bash
# 1) 运行 demo
python src/context_budget.py

# 2) 单元测试
python -m unittest discover -s tests
# Ran 14 tests ... OK

# 3) 生成截图（需要带 PIL 的解释器）
C:/Users/mayuzhou/.workbuddy/binaries/python/envs/default/Scripts/python.exe tests/make_screenshots.py
```

demo 真实输出节选：

```
== 上下文预算规划器 ==
budget=480 used=461 ratio=96% | keep=8

逐条决策：
  m0001 system   keep        15 tok | 保护消息（系统/最近轮次）
  m0008 user     keep         5 tok | 保护消息（系统/最近轮次）
  m0005 user     keep         6 tok | 价值分 74.7，预算充足
  m0003 tool     keep       247 tok | 价值分 16.1，预算充足
  m0006 tool     compress    24 tok | 工具结果超长，压缩后保留

最终上下文（前 6 行）：
  [system] 你是库存分析助手，回答要简洁。
  [user] 查一下 A-100 的库存。
  [tool] row 0: sku=A-000 qty=0
  ...
```

## 五、截图说明

- `screenshots/01-tests.png`：微软雅黑渲染的 `unittest -v` 真实输出（14 项全过）。
- `screenshots/02-demo.png`：微软雅黑渲染的 demo 真实输出，展示预算使用率、逐条决策理由与最终上下文。

截图脚本用 `C:/Windows/Fonts/msyh.ttc` 渲染中文，并通过 `subprocess(..., stderr=subprocess.STDOUT)` 捕获测试输出，确保中文不出现方块乱码。

## 六、与参考项目的差距 + 许可

| 维度 | FreeHand（参考） | 本项目 |
|---|---|---|
| 决策主体 | 前沿 LLM 自主 | 确定性规则 + 评分 |
| 依赖 | LLM API / bash 工具 | 纯标准库零依赖 |
| 可测试性 | 依赖模型行为 | 14 项单测可复现 |
| 上下文压缩 | 模型自主总结 | 结构化压缩 + 摘要 |
| 适用 | 通用编码 Agent | 预算敏感 / 嵌入式场景 |

差距：本项目不做语义级摘要（只做结构化抽取），也不接 LLM；它解决的是「预算分配」这一子问题，而非完整 Agent 运行时。

**许可证**：MIT License © 2026 myzhgjb
