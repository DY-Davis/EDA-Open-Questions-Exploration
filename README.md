# EDA-Open-Questions-Exploration
A repository about high-freedom self-exploration for EDA open questions based on agents

## 32 输入阈值电路自主探索

设计一个纯组合电路，当且仅当 32 位输入中至少有 12 个 `1` 时输出 `1`。Agent 自主选择电路结构和探索路线，在统一的单元库、综合流程和时序约束下，与完整计数后比较的基线对照。

四轮探索评估了 56 个配置，55 个通过覆盖全部输入的组合形式等价检查。最终 4 个 Pareto 方案均通过 RTL 和映射网表复查。面积最小的方案相对基线减少 9.94% 的面积和 36.24% 的延迟。接近基线面积的直接判阈值方案将延迟降低 46.14%。

- [工程说明与复现方法](threshold32/README.md)
- [详细讲解：从 11 与 12 个 1 的算例到四轮实验及形式验证](threshold32/REPORT.md)
- [最终 RTL、映射网表和形式验证输入](threshold32/finalists/)
- [完整实验归档](threshold32/evidence.zip)
