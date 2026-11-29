# 代码质量评估使用指南

本文档说明如何使用 LLM Algorithm Harness 的代码质量评估功能。

## 概述

代码质量评估功能提供了超越正确性的全面代码评价，包括四个维度：

1. **时间复杂度分析** - 静态分析和性能测试
2. **空间复杂度分析** - 内存使用监控
3. **代码可读性评分** - 多工具集成分析
4. **代码风格一致性** - 格式规范检查

## 快速开始

### 基本使用

```python
from src.code_quality.analyzer import CodeQualityAnalyzer

# 创建分析器（所有维度启用）
analyzer = CodeQualityAnalyzer()

# 分析代码
code = """
def solution(nums, target):
    for i in range(len(nums)):
        for j in range(i + 1, len(nums)):
            if nums[i] + nums[j] == target:
                return [i, j]
    return []
"""

metrics = analyzer.analyze(code)

# 查看结果
print(f"Overall Score: {metrics.overall_score}/100")
print(f"Time Complexity: {metrics.time_complexity.static_analysis}")
print(f"Loop Nesting: {metrics.time_complexity.loop_nesting_depth}")
```

### 选择性启用维度

```python
# 只启用部分维度
analyzer = CodeQualityAnalyzer(
    enable_time_analysis=True,
    enable_space_analysis=False,
    enable_readability_analysis=True,
    enable_style_analysis=False
)
```

## 在 Harness 中使用

### 配置质量分析

在 `HarnessConfig` 中添加质量分析器：

```python
from src.harness import AlgorithmHarness
from src.code_quality.analyzer import CodeQualityAnalyzer

# 创建 harness
harness = AlgorithmHarness(config)

# 启用质量分析
harness.quality_analyzer = CodeQualityAnalyzer()

# 运行评估
reports = harness.run()
```

### 访问质量指标

执行结果中包含质量指标：

```python
for result in results:
    if result.quality_metrics:
        print(f"Problem: {result.problem_id}")
        print(f"Quality Score: {result.quality_metrics['overall_score']}")
```

## 各维度详解

### 1. 时间复杂度分析

**输出字段：**
- `static_analysis`: Big-O 复杂度推断（如 "O(n^2)"）
- `loop_nesting_depth`: 最大循环嵌套深度
- `performance_score`: 性能评分（0-100）
- `execution_times`: 不同规模的执行时间

**示例：**
```python
time_comp = metrics.time_complexity
print(f"Complexity: {time_comp.static_analysis}")
print(f"Performance Score: {time_comp.performance_score}/100")
```

### 2. 空间复杂度分析

**输出字段：**
- `peak_memory_bytes`: 公开测试中最大的 Python 分配峰值（字节）
- `peak_memory_mb`: 峰值字节数 / 1,048,576（MiB，沿用字段名）
- `memory_efficiency_score`: 内存预算余量评分（0-100）
- `analysis_notes`: 采样范围、评分基准或无法采样的原因

需要向 `CodeQualityAnalyzer.analyze(code, problem, sandbox_executor)` 提供题目与沙箱；直接使用 `SpaceAnalyzer` 时通过 `problem=problem` 传入。采样在候选代码实际运行的 host 子进程或 Docker 容器内使用 `tracemalloc`，覆盖代码加载、函数调用或 stdin/stdout 脚本执行，并捕获已经释放的临时分配峰值；不改变宿主进程的 tracemalloc 状态。默认仅执行原始公开测试，不访问隐藏测试。

评分公式为 `max(0, min(100, 100 × (1 - peak_memory_bytes / budget_bytes)))`，保留两位小数；`budget_bytes = sandbox_executor.config.memory_limit_mb × 1,048,576`。同一预算下峰值越低得分越高。该评分表示相对于配置预算的余量，不代表实际内存与理论最优内存之比，也不推断 Big-O。host 后端的预算是评分基准，不表示其具备 Docker 的内存限制能力。

采样包含少量 runner 开销，不包含解释器启动和 tracemalloc 无法追踪的原生库分配，因此不是整个进程 RSS。候选代码也应保持采样器完整；若关闭 tracing、缺少结果、执行报错、答案错误、超时、后端不可用或没有公开测试，指标保持 `None` 并附说明，不生成虚假的零内存或满分。

`execute_with_memory_profiling` 的默认缩放为 `[1]`。可显式传入正整数 scales 对数字和列表做启发式放大；此类人工输入未必满足题目约束，放大后的输出不会与原始答案比较，不能用作正确性或渐进空间复杂度证明。

### 3. 可读性分析

**输出字段：**
- `pylint_score`: Pylint 评分（0-10）
- `flake8_issues`: Flake8 发现的问题数
- `cyclomatic_complexity`: 平均圈复杂度
- `readability_score`: 综合可读性评分（0-100）

### 4. 风格一致性

**输出字段：**
- `black_compliant`: 是否符合 Black 格式
- `style_violations`: 风格违规数量
- `style_score`: 风格评分（0-100）

## 依赖要求

确保安装了以下工具：

```bash
pip install pylint>=3.0.0 flake8>=6.0.0 radon>=6.0.0 black>=23.0.0
```

## 性能考虑

- 质量分析会增加总体运行时间（约 10-30%）
- 可以选择性启用需要的维度以提高性能
- 静态分析工具（pylint/flake8/radon）需要额外时间

## 错误处理

质量分析失败不会阻塞正确性测试：

```python
if metrics.analysis_errors:
    print("Analysis errors:", metrics.analysis_errors)
```

各维度独立运行，某个维度失败不影响其他维度。

## 报告集成

质量指标会自动包含在 HTML 报告中，包括：
- 质量评分卡片
- 雷达图可视化
- 详细指标表格

## 常见问题

**Q: 分析器找不到 pylint/flake8/radon？**

A: 确保这些工具已安装并在 PATH 中。如果工具不可用，对应维度会返回 None，不会报错。

**Q: 性能测试需要多长时间？**

A: 取决于代码复杂度和测试用例大小，通常每个问题增加 5-15 秒。

**Q: 可以自定义评分权重吗？**

A: 可以修改 `CodeQualityMetrics.calculate_overall_score()` 方法中的权重。

## 示例输出

```json
{
  "overall_score": 75.5,
  "time_complexity": {
    "static_analysis": "O(n^2)",
    "loop_nesting_depth": 2,
    "performance_score": 70.0
  },
  "readability": {
    "pylint_score": 8.5,
    "flake8_issues": 2,
    "readability_score": 80.0
  }
}
```

## Web 普通评估

创建评估时可勾选「代码质量与演化分析」，默认关闭。API 的普通、异步与个人集合版本创建请求使用可选布尔字段 `enable_quality_analysis`（默认 `false`），任务响应返回实际保存的值。

开启会增加静态分析的 CPU/工具进程开销、单元耗时，以及最终代码的沙箱性能采样开销；不会额外调用付费模型。代码执行始终使用原评估的部署沙箱及其资源限制，不开放宿主执行权限。

结果详情与 Markdown/HTML 即时报告读取已保存的最终指标与逐轮分数，不在打开页面或下载时重跑分析。静态时间复杂度是估计值；内存是沙箱内公开用例的 Python 分配峰值，不是进程 RSS。缺少工具、有效样本或分析失败时显示不可用/部分可用及原因，缺失分数不补零。只有相邻轮次均有可比较质量数据时提供演化分析；单轮或数据不足时说明无可用演化数据。分析错误不覆盖主评估测试状态，沙箱预检失败仍按原主流程失败处理。

质量开关纳入 Web 历史复用和检查点兼容性：开启与关闭的历史互不复用，暂停恢复和重投递保留已完成指标，读取或重复保存不累计分数。部署时先将数据库升级到最新迁移；历史记录默认关闭。CSV 保留原列，不增加质量列。
