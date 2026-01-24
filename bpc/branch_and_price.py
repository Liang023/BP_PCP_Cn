"""分支定价算法核心实现 + 不同求解器变体封装。

本文件提供一个通用的 BranchAndPriceCore，将具体的 MasterProblem
和 ExactPricingSolver 作为参数传入，从而支持：
- Gurobi 精确定价（基线）；
- Optuna+QAIA 启发式定价；
- Greedy+QAIA 启发式定价。

这样三种通路共享一份分支定价逻辑，便于维护和对比实验。
"""

import heapq
import math
from typing import List, Optional, Dict, Any, Type

import gurobipy

from model.a_graph import AuxiliaryGraph
from bpc.bpc_node import BPCNode
from cg.column_generation import ColumnGeneration
from cg.pricing.pricing_problem import PricingProblem
from bpc.branch_creator import BranchCreator
from cg.column_independent_set import ColumnIndependentSet
from model.graph import Graph
from cg.column_pool import ColumnPool
from cg.master.master_problem import MasterProblem as MasterProblemGurobi
from cg.pricing.exact_pricing_solver import (
    ExactPricingSolver as ExactPricingSolverGurobi,
)


class BranchAndPriceCore:
    """分支定价算法核心实现（与具体定价器/主问题解耦）。

    通过传入不同的 master_problem_cls / pricing_solver_cls / 日志前缀，
    即可复用同一套分支定价逻辑。
    """

    def __init__(
        self,
        graph: Graph,
        time_limit: int,
        *,
        master_problem_cls: Type,
        pricing_solver_cls: Type,
        pricing_name: str,
        log_prefix: str,
        artificial_creator: str,
    ) -> None:
        self.graph = graph
        self.time_limit = time_limit

        self.master_problem_cls = master_problem_cls
        self.pricing_solver_cls = pricing_solver_cls
        self.pricing_name = pricing_name
        self.log_prefix = log_prefix
        self.artificial_creator = artificial_creator

        # 使用最小堆作为优先队列，按 objective_value 排序
        self.node_queue: List[BPCNode] = []

        # 算法状态跟踪
        self.best_solution: Optional[Dict[str, Any]] = None
        # 最优解对应的充电桩维度解：(ColumnIndependentSet, charger_id) -> 值
        self.best_charger_solution: Optional[Dict[object, float]] = None
        self.best_objective: float = float("inf")  # 上界
        self.global_lower_bound: float = float("-inf")  # 全局下界
        self.optimal: bool = False
        self.current_node: Optional[BPCNode] = None

        # 统计信息
        self.nodes_processed: int = 0
        self.nodes_created: int = 0
        self.nodes_pruned: int = 0
        self.total_solve_time: float = 0.0
        # 额外统计
        self.master_solve_time: float = 0.0  # 所有节点上 RMP 求解累计时间
        self.pricing_solve_time: float = 0.0  # 所有节点上定价子问题累计时间
        self.pricing_calls: int = 0  # 定价子问题被调用次数

    def solve(self) -> Dict[str, Any]:
        """执行分支定价算法。"""
        import time

        start_time = time.time()
        time_end = start_time + self.time_limit
        # 终止原因标记：用于更精细地区分 optimal / time_limit 等状态
        terminated_by_time = False
        terminated_by_pricing_timeout = False

        if self.log_prefix:
            print(f"开始分支定价算法 ({self.log_prefix} 通路)...")
        else:
            print("开始分支定价算法...")
        print(f"时间限制: {self.time_limit}秒")

        # 生成并添加根节点
        root_node = self.generate_root_node()
        self.add_node(root_node)
        path: List[int] = []
        print(f"根节点已添加: ID={root_node.nodeid}")
        try:
            while not self.is_queue_empty():
                # 全局时间限制：超过 time_limit 后直接跳出循环，返回当前最优解与 gap
                if time.time() >= time_end:
                    print("\n全局时间上限已到，提前终止搜索，返回当前最优解与当前 gap。")
                    terminated_by_time = True
                    break
                # 获取下一个要处理的节点
                self.current_node = self.get_next_node()
                self.nodes_processed += 1

                print(f"\n处理节点 {self.current_node.nodeid}")

                # 1. 剪枝测试：当前节点下界大于等于当前最优上界
                if self.is_prunable_node(self.current_node):
                    continue

                # 2. 求解当前节点的线性松弛问题（列生成）
                if not self.process_node(self.current_node, time_end):
                    # 列生成阶段触发 Gurobi 超时：将节点放回队列，整体算法退出
                    self.add_node(self.current_node)
                    terminated_by_pricing_timeout = True
                    break

                path.append(self.current_node.nodeid)
                print(f"  搜索路径: {path}")
                print(
                    f"  列生成求解结果: 目标值={self.current_node.objective_value:.4f}， "
                    f"下界={self.global_lower_bound:.4f}， 上界={self.best_objective:.4f}"
                )

                # 3. 再次检查剪枝条件（求解后目标值可能改变）
                if self.is_prunable_node(self.current_node):
                    continue

                # 4. 可行性检查：目前只把“解为空”视为不可行
                if self.is_infeasible_solution(self.current_node):
                    print("  剪枝: 解为空")
                    self.nodes_pruned += 1
                    continue

                # 5. 检查解的整数性
                if self.is_integer_solution(self.current_node.solution):
                    print("  找到整数解，更新最优解")
                    self.update_best_solution(
                        self.current_node.objective_value,
                        self.current_node.solution,
                        self.current_node.charger_solution,
                    )
                    continue

                print("  解不是整数，开始分支...")
                self.branch_node(self.current_node)

                # 更新全局下界（当前所有活跃节点中的最小值）
                active_nodes_bounds = [
                    node.objective_value for node in self.node_queue
                ]
                if active_nodes_bounds:
                    self.global_lower_bound = min(active_nodes_bounds)

                # 每处理一定数量的节点输出进度
                if self.nodes_processed % 10 == 0:
                    stats = self.get_statistics()
                    print(
                        f"  进度: 已处理 {stats['nodes_processed']} 个节点, "
                        f"剩余 {stats['nodes_remaining']} 个, "
                        f"当前最优 {stats['best_objective']:.4f}, "
                        f"当前列数: {stats['column_num']}"
                    )

            self.total_solve_time = time.time() - start_time

            # 更新全局下界
            self.update_global_lower_bound()

            # 输出最终结果
            stats = self.get_statistics()
            print(f"\n{'=' * 50}")
            if self.log_prefix:
                print(f"分支定价算法完成 ({self.log_prefix} 通路)!")
            else:
                print("分支定价算法完成!")
            print(f"{'=' * 50}")
            # 根据终止原因输出状态说明
            if self.optimal:
                print("状态: 已证明最优 (所有节点已处理完毕)")
            elif terminated_by_time or terminated_by_pricing_timeout:
                if self.best_solution:
                    print("状态: 时间限制终止，已找到当前最优可行解")
                else:
                    print("状态: 时间限制终止，尚未找到可行解")
            else:
                if self.best_solution:
                    print("状态: 非时间终止，但仅找到可行解 (未证最优)")
                else:
                    print("状态: 非时间终止，且未找到可行解")
            print(f"最优目标值: {stats['best_objective']:.6f}")
            print(f"全局下界: {stats['global_lower_bound']:.6f}")
            print(f"优化间隙: {stats['gap']:.4%}")
            print(f"处理节点数: {stats['nodes_processed']}")
            print(f"创建节点数: {stats['nodes_created']}")
            print(f"剪枝节点数: {stats['nodes_pruned']}")
            print(f"总求解时间: {stats['total_solve_time']:.2f}秒")

            # 输出最终选择的稳定集（列）及充电桩分配方案
            if self.best_solution:
                print("\n最终稳定集：")
                color_idx = 0
                # 收集所有被选中的“原始顶点”（考虑 SameColor 合并）
                selected_vertices_by_id = {}
                # 按颜色记录展开后的原始顶点，用于后续“颜色=桩”的分配
                color_vertices = {}

                for col, val in self.best_solution.items():
                    # 只看列对象，过滤掉非 0/1 解
                    if not isinstance(col, ColumnIndependentSet):
                        continue
                    if val < 0.5:
                        continue

                    # 展开当前颜色类中的顶点到“原始顶点”
                    ag = getattr(col.associated_pricing_problem, "auxiliary_graph", None)
                    merged_map = getattr(ag, "merged_vertices_map", {}) if ag is not None else {}

                    expanded_vertex_ids = []
                    expanded_vertices = []
                    for v in col.vertex_list:
                        base_vertices = merged_map.get(v, [v])
                        for bv in base_vertices:
                            expanded_vertex_ids.append(bv.id)
                            expanded_vertices.append(bv)
                            if getattr(bv, "associated_partition", None) is None:
                                continue
                            selected_vertices_by_id[bv.id] = bv

                    expanded_vertex_ids.sort()

                    # 记录该颜色对应的原始顶点集合
                    color_vertices[color_idx] = expanded_vertices

                    tag = (
                        "人工"
                        if getattr(col, "is_artificial_column", False)
                        else "真实"
                    )
                    print(
                        f"  {tag}列: 原始顶点 {expanded_vertex_ids}"
                    )
                    color_idx += 1

                if color_idx == 0:
                    print("  （最优解中所有列的取值都小于阈值）")

                # 使用一个独立的整数规划模型，对每辆车选中的候选进行充电桩分配，
                # 保证同一桩上任意两辆车的时间区间不重叠。
                if selected_vertices_by_id:
                    print("\n充电桩分配方案（整数充电桩分配 IP）：")

                    num_chargers = max(int(getattr(self.graph, "num_chargers", 1)), 1)

                    # 为每个分区找出在最优颜色类中被选中的那个顶点
                    partition_vertex: Dict[int, Any] = {}
                    for v in selected_vertices_by_id.values():
                        part = getattr(v, "associated_partition", None)
                        if part is None:
                            continue
                        partition_vertex[part.id] = v

                    if not partition_vertex:
                        print("\n充电桩分配方案：无被调度的车辆。")
                    else:
                        # 预先构建“每辆车内部候选索引”映射
                        candidate_index: Dict[int, int] = {}
                        for p in self.graph.partitions:
                            for idx, v in enumerate(p.vertex_list):
                                candidate_index[v.id] = idx

                        # 构建并求解 y[p,c]∈{0,1} 的 IP
                        model = gurobipy.Model("charger_assign")
                        model.Params.LogToConsole = 0

                        y: Dict[tuple[int, int], Any] = {}
                        for p_id in partition_vertex.keys():
                            for c in range(num_chargers):
                                y[(p_id, c)] = model.addVar(
                                    vtype=gurobipy.GRB.BINARY,
                                    name=f"y_{p_id}_{c}",
                                )

                        # 每辆车必须恰好分配到一个桩
                        for p_id in partition_vertex.keys():
                            model.addConstr(
                                gurobipy.quicksum(
                                    y[(p_id, c)] for c in range(num_chargers)
                                )
                                == 1,
                                name=f"assign_part_{p_id}",
                            )

                        # 时间重叠的车辆对在同一桩上不能同时出现
                        parts = sorted(partition_vertex.keys())
                        for i in range(len(parts)):
                            p_i = parts[i]
                            v_i = partition_vertex[p_i]
                            s_i = float(getattr(v_i, "start_time", 0.0))
                            e_i = float(getattr(v_i, "end_time", 0.0))
                            if e_i <= s_i:
                                continue
                            for j in range(i + 1, len(parts)):
                                p_j = parts[j]
                                v_j = partition_vertex[p_j]
                                s_j = float(getattr(v_j, "start_time", 0.0))
                                e_j = float(getattr(v_j, "end_time", 0.0))
                                if e_j <= s_j:
                                    continue

                                latest_start = max(s_i, s_j)
                                earliest_end = min(e_i, e_j)
                                if latest_start >= earliest_end:
                                    continue

                                # 时间有重叠，则对每个桩 c: y[p_i,c] + y[p_j,c] <= 1
                                for c in range(num_chargers):
                                    model.addConstr(
                                        y[(p_i, c)] + y[(p_j, c)] <= 1,
                                        name=f"no_overlap_p{p_i}_p{p_j}_c{c}",
                                    )

                        # 这里只需要一个可行解即可，目标可以设为 0
                        model.setObjective(0.0, gurobipy.GRB.MINIMIZE)
                        model.optimize()

                        if model.status not in (
                            gurobipy.GRB.OPTIMAL,
                            gurobipy.GRB.SUBOPTIMAL,
                        ):
                            print("  警告: 充电桩分配 IP 未找到可行解。")
                            print("\n充电桩分配方案：无被调度的车辆。")
                        else:
                            # 根据 IP 解构建每个桩上的车辆列表
                            charger_vertices: Dict[int, list] = {
                                cid: [] for cid in range(num_chargers)
                            }
                            for (p_id, c), var in y.items():
                                if var.X >= 0.5:
                                    v = partition_vertex.get(p_id)
                                    if v is not None:
                                        charger_vertices[c].append(v)

                            has_any = False
                            for charger_id in sorted(charger_vertices.keys()):
                                verts = charger_vertices[charger_id]
                                if not verts:
                                    continue
                                has_any = True
                                print(f"  桩 {charger_id}:")

                                verts_sorted = sorted(
                                    verts,
                                    key=lambda v: (
                                        getattr(v, "start_time", 0.0),
                                        getattr(v, "end_time", 0.0),
                                        v.id,
                                    ),
                                )

                                for v in verts_sorted:
                                    veh = (
                                        v.associated_partition.id
                                        if getattr(v, "associated_partition", None)
                                        is not None
                                        else -1
                                    )
                                    cand_idx = candidate_index.get(v.id, -1)
                                    s_v = int(getattr(v, "start_time", 0.0))
                                    e_v = int(getattr(v, "end_time", 0.0))
                                    print(
                                        f"    车辆 {veh} 候选 {cand_idx}: 时间[{s_v}, {e_v}), 顶点 {v.id}"
                                    )

                            if not has_any:
                                print("\n充电桩分配方案：无被调度的车辆。")
                else:
                    print("\n充电桩分配方案：无被调度的车辆。")
            else:
                print("\n无最优解可用于输出颜色类。")

            # 更精细的状态标记：
            # - optimal: 所有节点处理完且有最优解；
            # - time_limit_with_solution: 因时间/子问题超时终止，但已找到可行解；
            # - time_limit_no_solution: 因时间/子问题超时终止，且无可行解；
            # - feasible_stopped: 非时间终止，仅找到可行解 (例如外部提前中断)；
            # - no_solution: 非时间终止且无可行解。
            if self.optimal and self.best_solution:
                status = "optimal"
            elif (terminated_by_time or terminated_by_pricing_timeout) and self.best_solution:
                status = "time_limit_with_solution"
            elif (terminated_by_time or terminated_by_pricing_timeout) and not self.best_solution:
                status = "time_limit_no_solution"
            elif self.best_solution:
                status = "feasible_stopped"
            else:
                status = "no_solution"

            return {
                "status": status,
                "objective_value": self.best_objective,
                "solution": self.best_solution,
                "statistics": stats,
            }
        except Exception as e:  # noqa: B902
            self.total_solve_time = time.time() - start_time
            import traceback

            traceback.print_exc()
            print(f"求解过程中出现错误: {e}")
            return {
                "status": "error",
                "error": str(e),
                "statistics": self.get_statistics(),
            }

    def branch_node(self, current_node: BPCNode) -> None:
        """对当前节点进行分支。"""
        branch_creator = BranchCreator(
            current_node.solution,
            current_node.column_pool,
            current_node.a_graph,
        )
        branches = branch_creator.create_branch()

        print(f"  创建了 {len(branches)} 个分支")
        for i, branch in enumerate(branches):
            a_graph = current_node.a_graph.copy()
            branch.a_graph_update(a_graph)

            column_pool = current_node.column_pool.copy()
            branch.column_filter(column_pool)

            new_node = BPCNode(
                parent=current_node,
                a_graph=a_graph,
                column_pool=column_pool,
                objective_value=current_node.objective_value,
                solution=current_node.solution,
            )
            self.add_node(new_node)
            print(f"    添加分支节点 {i + 1}: ID={new_node.nodeid}")

    def process_node(self, current_node: BPCNode, time_end: float) -> bool:
        """处理当前节点：求解线性松弛问题（列生成）。"""
        if self.log_prefix:
            print(f"  开始列生成求解 ({self.log_prefix} 通路)...")
        else:
            print("  开始列生成求解...")

        pricing_problem = PricingProblem(
            auxiliary_graph=current_node.a_graph,
            name=self.pricing_name,
            dualcosts=[],
        )
        master_problem = self.master_problem_cls(
            graph=self.graph,
            pricing_problem=pricing_problem,
            column_pool=current_node.column_pool,
            a_graph=current_node.a_graph,
        )
        pricing_solver = self.pricing_solver_cls(
            current_node.a_graph,
            pricing_problem=pricing_problem,
        )
        column_generation = ColumnGeneration(
            master_problem,
            pricing_problem,
            pricing_solver,
            current_node.column_pool,
            self.best_objective,
            self.global_lower_bound,
        )

        try:
            (
                current_node.solution,
                current_node.objective_value,
            ) = column_generation.solve(time_end)
            # 从当前节点的 MasterProblem 提取充电桩维度解
            current_node.charger_solution = {}
            for key, var in getattr(master_problem, "charger_var_map", {}).items():
                try:
                    val = float(var.X)
                except Exception:
                    continue
                if val > 1e-6:
                    current_node.charger_solution[key] = val

            # 聚合列生成阶段的统计信息
            self.master_solve_time += column_generation.masterSolveTime
            self.pricing_solve_time += column_generation.pricingSolveTime
            self.pricing_calls += column_generation.pricingCallCount
            return True
        except gurobipy.GurobiError as e:  # type: ignore[attr-defined]
            # 10001 是 Gurobi 自己的 TimeLimit 错误码，
            # gurobipy.GRB.TIME_LIMIT 是我们在 solveMaster 中抛出的状态码。
            if e.errno in (10001, gurobipy.GRB.TIME_LIMIT):
                print("  列生成求解超时 (RMP 或定价达到时间上限)")
                self.nodes_pruned += 1
                return False
            raise

    def is_prunable_node(self, current_node: BPCNode) -> bool:
        """检查节点是否可以剪枝。"""
        if math.ceil(current_node.objective_value) >= self.best_objective:
            print(
                f"  剪枝: {math.ceil(current_node.objective_value)} >= "
                f"{self.best_objective:.4f}"
            )
            self.nodes_pruned += 1
            return True
        return False

    def update_global_lower_bound(self) -> None:
        """更新全局下界。"""
        if len(self.node_queue) == 0:
            self.optimal = True
            self.global_lower_bound = self.best_objective
            print("所有节点已处理完毕，达到最优解")
        else:
            self.optimal = False
            active_nodes_bounds = [
                node.objective_value for node in self.node_queue
            ]
            if active_nodes_bounds:
                self.global_lower_bound = min(active_nodes_bounds)
            print(f"算法终止，剩余 {len(self.node_queue)} 个未处理节点")

    def is_infeasible_solution(self, current_node: BPCNode) -> bool:
        """判断当前节点是否“真不可行”。

        目前只把“解为空”视为不可行；是否含人工列不在此处剪枝，
        以便在含人工列的节点上仍可继续分支 / 列生成。
        """

        return not bool(current_node.solution)

    def generate_root_node(self) -> BPCNode:
        """生成根节点。"""
        a_graph = self._create_auxiliary_graph()
        root_column_pool = self._add_artificial_columns(a_graph)
        return BPCNode(
            parent=None,
            a_graph=a_graph,
            column_pool=root_column_pool,
            objective_value=0,
            solution={},
        )

    def _create_auxiliary_graph(self) -> AuxiliaryGraph:
        """创建辅助图。"""
        return AuxiliaryGraph(
            graph=self.graph,
            vertices_map=self.graph.vertex_map,
            auxiliary_edges=None,
            merged_vertices_map=None,
        )

    def _add_artificial_columns(self, a_graph: AuxiliaryGraph) -> ColumnPool:
        """为每个分区添加人工列以确保主问题可行。"""
        root_column_pool = ColumnPool()

        for partition in self.graph.partitions:
            vertex = partition.vertex_list[0]

            artificial_column = ColumnIndependentSet(
                vertex_list=[vertex],
                associated_pricing_problem="artificial",
                is_artificial=True,
                creator=self.artificial_creator,
                value=1000.0,
            )
            root_column_pool.addColumn(artificial_column)

        return root_column_pool

    def is_integer_solution(
        self, solution: Dict[ColumnIndependentSet, Any]
    ) -> bool:
        """检查解是否为整数解（所有列变量接近 0 或 1）。"""
        if not solution:
            return False

        tolerance = 1e-6

        for column_independent_set, value in solution.items():
            if isinstance(value, (int, float)):
                if not (
                    abs(value - 0) < tolerance
                    or abs(value - 1) < tolerance
                ):
                    print(
                        "    非整数变量: "
                        f"{column_independent_set.readable_name} = {value:.6f}"
                    )
                    return False

        return True

    def add_node(self, node: BPCNode) -> None:
        """向优先队列添加节点。"""
        heapq.heappush(self.node_queue, node)
        self.nodes_created += 1

    def get_next_node(self) -> Optional[BPCNode]:
        """从优先队列中取出目标值最小的节点。"""
        if self.node_queue:
            return heapq.heappop(self.node_queue)
        return None

    def is_queue_empty(self) -> bool:
        """检查队列是否为空。"""
        return len(self.node_queue) == 0

    def queue_size(self) -> int:
        """获取队列中节点数量。"""
        return len(self.node_queue)

    def prune_nodes(self) -> int:
        """剪枝：移除下界大于等于当前最优解的节点。"""
        if self.best_objective == float("inf"):
            return 0

        pruned_count = 0
        remaining_nodes: List[BPCNode] = []

        while self.node_queue:
            node = heapq.heappop(self.node_queue)
            if node.objective_value < self.best_objective:
                remaining_nodes.append(node)
            else:
                pruned_count += 1

        self.node_queue = remaining_nodes
        heapq.heapify(self.node_queue)

        self.nodes_pruned += pruned_count
        return pruned_count

    def update_best_solution(
        self,
        objective_value: float,
        solution: Dict[str, Any],
        charger_solution: Optional[Dict[object, float]] = None,
    ) -> bool:
        """更新最优解并相应剪枝。"""
        if objective_value < self.best_objective:
            self.best_objective = objective_value
            self.best_solution = solution.copy()
            if charger_solution is not None:
                self.best_charger_solution = charger_solution.copy()

            pruned = self.prune_nodes()
            if pruned > 0:
                print(f"  更新最优解后剪枝了 {pruned} 个节点")

            return True
        return False

    def get_statistics(self) -> Dict[str, Any]:
        """获取算法运行统计信息。"""
        column_num = 0
        if self.current_node and self.current_node.solution:
            for column in self.current_node.solution.keys():
                column_num = column._next_column_id
                break
        solver_time = self.master_solve_time + self.pricing_solve_time

        return {
            # 树规模相关
            "nodes_processed": self.nodes_processed,
            "nodes_created": self.nodes_created,
            "nodes_pruned": self.nodes_pruned,
            "nodes_remaining": self.queue_size(),
            # 目标与界
            "best_objective": self.best_objective,
            "global_lower_bound": self.global_lower_bound,
            "gap": (self.best_objective - self.global_lower_bound)
            / max(abs(self.best_objective), 1e-6),
            # 时间相关
            "total_solve_time": self.total_solve_time,  # T_total
            "solver_time": solver_time,  # T_solver = RMP + pricing
            "master_solve_time": self.master_solve_time,  # T_RMP
            "pricing_solve_time": self.pricing_solve_time,  # T_pricing
            # 定价与列
            "pricing_calls": self.pricing_calls,  # N_p
            "generated_columns": column_num,  # N_c（等价于当前全局列编号）
            "column_num": column_num,  # 保留旧字段，向后兼容
        }


class BranchAndPrice(BranchAndPriceCore):
    """Gurobi 精确定价版本的分支定价算法（基线）。"""

    def __init__(self, graph: Graph, time_limit: int) -> None:
        super().__init__(
            graph=graph,
            time_limit=time_limit,
            master_problem_cls=MasterProblemGurobi,
            pricing_solver_cls=ExactPricingSolverGurobi,
            pricing_name="main_pricing",
            log_prefix="Gurobi",
            artificial_creator="artificial_initialization",
        )
