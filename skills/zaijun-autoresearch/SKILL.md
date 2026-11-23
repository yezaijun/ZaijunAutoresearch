---
name: zaijun-autoresearch
description: 开展或恢复有明确范围的自主研究。明确问题，用 Undermind 或 agent 自有搜索工具查证文献，选择方法、设计和执行实验，依据结果决定下一步，并维护条件化研究记忆。
---

# Zaijun-autoresearch

根据用户当前请求进入相应阶段，只加载本轮需要的参考：

| 当前工作 | 读取 |
| --- | --- |
| 明确或实质修订研究问题 | [研究任务确定](references/research-question.md) |
| 查找论文、核验外部依据或梳理研究缺口 | [文献与证据](references/literature.md) |
| 开展、持续推进或恢复研究 | [研究循环](references/research-cycle.md) |
| 提出、比较或更换路线 | [方法选择](references/method-selection.md) |
| 将候选转成可检验实验 | [实验设计](references/experiment-design.md) |
| 编码、提交、等待、评价及恢复 | [实验执行](references/experiment-cycle.md) |
| 解释结果、判断比较与下一步 | [结果分析](references/analysis.md)，原因不明或失败时加读 [诊断](references/diagnosis.md) |
| 提炼、查找、采用或修正经验 | [研究记忆](references/research-memory.md) |

用户的目标和约束决定任务方向；关于事实、因果、优劣或创新性的陈述需要相应证据。对用户输入与自己的推断采用一致的核验标准。

新任务或实质修订任务时，按任务确定模块调用 [独立反思角色](agents/research-reflector.md)。

在明确的研究项目内允许保存记录时，按 [项目研究记录](references/research-workspace.md) 主动创建或维护 `.autoresearch/` 及索引，复用已有研究任务说明。新任务使用 [任务定义模板](assets/templates/research-brief.md)。检索历史实验先查索引；方案与实验条目遵循“名称_4位编码”规则。用户只要求讨论、只读或指定其他输出位置时遵从其约定。

持续研究须有明确目标、资源边界与停止条件；沿用已有授权。投入显著时间或资源前，按 [关键投入前核对](references/research-cycle.md#关键投入前核对) 判断方案是否可行。先核对已有作业再提交，按实际等待能力保持在线循环。
