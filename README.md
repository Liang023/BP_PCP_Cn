# Hybrid Quantum-Classical Branch-and-Price for Intra-Day Electric Vehicle Charging Scheduling via Partition Coloring

本仓库是论文 **Hybrid Quantum-Classical Branch-and-Price for Intra-Day Electric Vehicle Charging Scheduling via Partition Coloring** 的代码实现。

项目将电动车日内充电调度建模为分区着色问题（Partition Coloring Problem, PCP），并基于分支定价（Branch-and-Price）框架实现两条求解通路：
- 经典通路：Gurobi 精确定价。
- 混合量子-经典通路：QAIA（QUBO）定价 + 经典主问题/分支框架。

## 1. 代码结构

```text
BP_PCP_Cn/
  bpc/                     # 分支定价主流程与分支规则
    branch_and_price.py    # BranchAndPriceCore（统一核心）
    branch_and_price_qaia.py
    branching/             # same_color / different_color / imposed / forbid
  cg/                      # 列生成模块
    column_generation.py
    master/master_problem.py
    pricing/
      exact_pricing_solver.py        # Gurobi 定价
      exact_pricing_solver_qaia.py   # QAIA(QUBO) 定价
      pricing_problem.py
  model/                   # 图、顶点、边、分区等基础模型
  qaia/                    # QAIA 算法实现（SimCIM/CAC/CFC/LQA/...）
  data/
    ev_scheduling/         # EV JSON 实例
    pcp_instances/         # PCP 实例（由 transfer.py 生成）
    generate_ev_instance.py
    transfer.py            # json -> pcp(+meta)
    visualize_ev_instance.py
  test/
    pcp_reader.py          # PCP 读取与 Graph 构建
    test_bp.py             # Gurobi 通路实验入口
    test_bp_qaia.py        # QAIA 通路实验入口
  result/
    gurobi/
    SimCIM/ BSB/ ...       # 按求解器名称分别输出日志
```

## 2. 核心方法流程

1. 从 `data/pcp_instances/*.pcp` 读取图结构（`test/pcp_reader.py`）。
2. 在每个 B&P 节点上调用 `cg/column_generation.py` 执行列生成。
3. 定价子问题由以下二选一实现：
   - `cg/pricing/exact_pricing_solver.py`（Gurobi）。
   - `cg/pricing/exact_pricing_solver_qaia.py`（QAIA + QUBO）。
4. 分支规则位于 `bpc/branching/`，包括同色、异色、强制顶点、禁止顶点。
5. 输出最优（或时限内最好）解、统计信息与运行日志到 `result/`。

## 3. 环境依赖

- Python 3.8 及以上。
- `gurobipy`（主问题和经典定价都依赖 Gurobi）。
- `numpy`（QAIA/QUBO 定价依赖）。
- `matplotlib`（仅数据可视化脚本需要）。

安装示例：

```bash
pip install gurobipy numpy matplotlib
```

如果使用 conda 安装 Gurobi，可先执行：

```bash
conda install -c gurobi gurobi
```

## 4. 数据准备

### 4.1 生成 EV JSON 实例

```bash
python data/generate_ev_instance.py
```

### 4.2 将 EV JSON 转为 PCP

```bash
python data/transfer.py
```

转换后会在 `data/pcp_instances/` 生成：
- `*.pcp`：PCP 主文件。
- `*_meta.json`：顶点时间窗与充电桩数量等元信息。

## 5. 运行实验

### 5.1 Gurobi 通路

```bash
python -m test.test_bp
```

脚本中可调整：`V_SIZE`、`Charger_NUM`、`SEEDS`、`TIME_LIMIT` 等参数。

### 5.2 QAIA 通路

```bash
python -m test.test_bp_qaia
```

可在 `test/test_bp_qaia.py` 中修改：
- `QUBO_SOLVER_NAME`（如 `SimCIM`、`CAC`、`CFC`、`LQA`、`NMFA`、`ASB`、`BSB`、`DSB`、`TSB`、`USB`、`LSB`、`SFC`）。

结果日志默认输出到：
- `result/gurobi/`（经典通路）
- `result/<QUBO_SOLVER_NAME>/`（QAIA 通路）

## 6. 常用环境变量

- `BPC_QAIA_ALGO`：选择 QAIA 算法。
- `BPC_QUBO_LAMBDA_PART`：QUBO 中分区等式约束惩罚系数。
- `BPC_QUBO_LAMBDA_CONFLICT`：QUBO 中冲突惩罚系数。
- `BPC_DEBUG=1`：启用部分调试检查。

## 7. 复现实验建议

- 使用固定随机种子（`SEEDS`）进行对比。
- 统一 `TIME_LIMIT`、实例规模与充电桩数量后，再比较 Gurobi 与 QAIA 通路性能。
- 保留 `result/` 日志文件用于后续统计分析。

## 8. 引用

如果本仓库对你的研究有帮助，请引用论文：

**Hybrid Quantum-Classical Branch-and-Price for Intra-Day Electric Vehicle Charging Scheduling via Partition Coloring**

## 9. 致谢

This work was sponsored by CPS-Yangtze Delta Region IndustrialInnovation Center of Quantum and Information Technology-MindSpore Quantum Open Fund.

## 10. 许可证

本项目采用 MIT 许可证，详见 `LICENSE`。
