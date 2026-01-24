from cg.column_independent_set import ColumnIndependentSet
from cg.pricing.pricing_problem import PricingProblem
from bpc.branching.branching_decision import BranchingDecision
import gurobipy as grb
from typing import Dict
from model.a_graph import AuxiliaryGraph
import time
import os
import itertools

class ExactPricingSolver:
    """
    精确定价求解器：基于当前辅助图与对偶信息，求解带冲突约束的最大权稳定集，
    以此生成 reduced cost 为负的列（独立集）。

    - build_model: 搭建子问题模型（二进制变量、冲突约束、目标）。
    - set_objective/solve: 设置目标并调用 Gurobi 求解（支持解池）。
    - generate_columns: 从解池提取解，构造列，并可在调试模式下校验 reduced cost。
    """
    solution = None

    def __init__(
        self, auxiliary_graph: AuxiliaryGraph, pricing_problem: PricingProblem
    ):
        self.pricing_problem = pricing_problem
        self.auxiliary_graph = auxiliary_graph
        self.model = grb.Model("sub")
        # x_vc: 当前辅助图中每个顶点 v、每个充电桩 c 的选取变量
        # y_c: 充电桩是否被使用的辅助变量
        self.x_vars: Dict[tuple[int, int], grb.Var] = {}
        self.y_vars: Dict[int, grb.Var] = {}
        self.cons = {}
        self.pool_sol_num = 10
        self.dual = pricing_problem.dualcosts
        # 调试模式：设置环境变量 BPC_DEBUG=1 启用断言校验
        self.debug = bool(int(os.getenv("BPC_DEBUG", "0")))
        # 初始化并构建 Gurobi 模型
        self.build_model()

    def build_model(self):
        """构建带充电桩维度的子问题模型。

        决策变量：
        - x_{v,c} ∈ {0,1}: 辅助图顶点 v 是否在充电桩 c 上被选中；
        - y_c ∈ {0,1}: 充电桩 c 是否被使用的辅助变量。

        约束：
        1) 每辆车恰好选择一个 (候选顶点, 充电桩) 组合：
              ∑_{v∈vehicle i} ∑_c x_{v,c} = 1
        2) 对于存在冲突边 (u,v) 的不同车辆顶点对和每个桩 c：
              x_{u,c} + x_{v,c} <= y_c
        3) 任意顶点在桩 c 上被使用时，必须启用该桩：
              x_{v,c} <= y_c
        4) 使用的充电桩数量不超过 num_chargers：
              ∑_c y_c <= num_chargers

        目标（在 set_objective 中重置）：
        - 在原有 max ∑_v w_v x_v 基础上，加上对 ∑_c y_c 的惩罚项，
          以体现“尽量少用充电桩”的倾向。
        """

        num_chargers = getattr(self.auxiliary_graph.graph, "num_chargers", 1)
        num_chargers = max(int(num_chargers), 1)

        # 1) 决策变量 x_{v,c} 与 y_c
        for v in self.auxiliary_graph.vertices_map.values():
            for c in range(num_chargers):
                self.x_vars[(v.id, c)] = self.model.addVar(
                    vtype=grb.GRB.BINARY, name=f"x_{v.id}_ch{c}"
                )

        for c in range(num_chargers):
            self.y_vars[c] = self.model.addVar(
                vtype=grb.GRB.BINARY, name=f"y_ch{c}"
            )

        # 约束 1: 每辆车恰好选择一个 (顶点, 桩) 组合：∑_{v∈vehicle i} ∑_c x_{v,c} = 1

        merged_map = getattr(self.auxiliary_graph, "merged_vertices_map", {})

        # 为每个分区（车辆）收集 (变量, 系数) 项
        part_terms: Dict[int, list[tuple[grb.Var, float]]] = {
            p.id: [] for p in self.auxiliary_graph.graph.partitions
        }

        for (vid, c), var in self.x_vars.items():
            vertex = self.auxiliary_graph.vertices_map[vid]

            # 展开为其所代表的“原始顶点”集合
            if vertex in merged_map:
                base_vertices = merged_map[vertex]
            else:
                base_vertices = [vertex]

            # 统计该变量在每个分区上的系数（通常为 0 或 1）
            coeff_per_part: Dict[int, float] = {}
            for base_v in base_vertices:
                if base_v.associated_partition is None:
                    continue
                pid = base_v.associated_partition.id
                coeff_per_part[pid] = coeff_per_part.get(pid, 0.0) + 1.0

            for pid, coeff in coeff_per_part.items():
                part_terms[pid].append((var, coeff))

        self.cons = {}
        for partition in self.auxiliary_graph.graph.partitions:
            expr = grb.LinExpr()
            for var, coeff in part_terms[partition.id]:
                expr.addTerms(coeff, var)
            # 若某个分区在当前节点下已无任何候选，则该等式约束会导致
            # 子问题不可行，对应分支会在主流程中被剪枝。
            cname = f"vehicle_{partition.id}_one_candidate"
            self.cons[("vehicle", partition.id)] = self.model.addConstr(
                expr == 1.0, name=cname
            )

        # 约束 2 & 3: 冲突边与桩启用逻辑
        #   - 对于不同车辆之间存在共边的顶点对 (u, v) 和每个桩 c：
        #         x_{u,c} + x_{v,c} <= y_c
        #   - 对所有顶点 v、桩 c：
        #         x_{v,c} <= y_c
        # 

        # 2a) 冲突边对应的约束
        for edge_index, edge in enumerate(self.auxiliary_graph.auxiliary_edges):
            u = edge.source
            v = edge.target

            # 仅考虑属于不同车辆(分区)的顶点对
            if (
                u.associated_partition is None
                or v.associated_partition is None
                or u.associated_partition.id == v.associated_partition.id
            ):
                continue

            for c in range(num_chargers):
                expr_edge = grb.LinExpr()
                expr_edge.addTerms(1.0, self.x_vars[(u.id, c)])
                expr_edge.addTerms(1.0, self.x_vars[(v.id, c)])
                expr_edge.addTerms(-1.0, self.y_vars[c])
                cname_edge = f"edge_conflict_{u.id}_{v.id}_ch{c}"
                self.cons[("edge", edge_index, c)] = self.model.addConstr(
                    expr_edge <= 0.0, name=cname_edge
                )

        # 2b) 任意顶点使用桩 c 时，必须启用该桩：x_{v,c} <= y_c
        for (vid, c), var in self.x_vars.items():
            expr_link = grb.LinExpr()
            expr_link.addTerms(1.0, var)
            expr_link.addTerms(-1.0, self.y_vars[c])
            cname_link = f"link_x_{vid}_ch{c}"
            self.cons[("link", vid, c)] = self.model.addConstr(
                expr_link <= 0.0, name=cname_link
            )

        # 约束 3: 使用的充电桩数量不超过 num_chargers：∑_c y_c <= num_chargers
        expr_y = grb.LinExpr()
        for c in range(num_chargers):
            expr_y.addTerms(1.0, self.y_vars[c])
        self.cons["charger_capacity"] = self.model.addConstr(
            expr_y <= float(num_chargers), name="charger_capacity"
        )

        # 目标函数：占位，真正的目标在 set_objective 中设置
        # 这里设一个简单的线性目标以完成模型构建
        obj_expr = grb.LinExpr()
        self.model.setObjective(obj_expr, grb.GRB.MAXIMIZE)

    def solve(self, time_end: float):
        """求解子问题：启用解池并设置时间限制。

        Args:
            time_end: 全局结束时间戳（与主控共享），用于计算剩余时间。
        """
        # 设置 model 参数：使用解池存储多个可行解
        self.model.setParam("PoolSearchMode", 2)  # 系统搜索多个解
        self.model.setParam("PoolSolutions", self.pool_sol_num)  # 最大存储解数量

        # 设置求解器参数
        self.model.setParam("OutputFlag", 0)

        # 计算剩余时间，避免向 Gurobi 传入负的 TimeLimit
        time_limit = time_end - time.time()
        if time_limit < 0:
            time_limit = 0.0

        self.model.setParam("TimeLimit", time_limit)

        self.model.update()
        # 求解
        self.model.optimize()

    def set_objective(self):
        """设置子问题目标。

        在原有 max ∑_v w_v x_v 的基础上，加上对 ∑_c y_c 的惩罚项，
        体现“在收益相近时尽量少用充电桩”的倾向：

            max  ∑_{v,c} w_v x_{v,c}  -  α · ∑_c y_c

        其中 w_v = weight_v[v.id] 由对偶更新；α 为一个可调权重。
        """

        # 主项：∑_{v,c} w_v x_{v,c}
        obj_expr = grb.LinExpr()
        for (vid, c), var in self.x_vars.items():
            w_v = self.auxiliary_graph.weight_v[vid]
            obj_expr.addTerms(w_v, var)

        # 惩罚项：- α · ∑_c y_c （近似实现 "min ∑ y_c"）
        charger_penalty = 1.0  # 如需调整权重，可修改此参数
        for c, y_var in self.y_vars.items():
            obj_expr.addTerms(-charger_penalty, y_var)

        self.model.setObjective(obj_expr, grb.GRB.MAXIMIZE)

    def generate_columns(self, time_end: int, allow_zero_rc: bool = False):
        """生成列：从解池提取可用解并构造独立集列，或在调试模式下穷举所有独立集。

        当环境变量 `BPC_EXHAUSTIVE_PRICING=1` 时，不调用 Gurobi 子问题，
        而是直接在当前辅助图上暴力枚举所有独立集，计算 rc(S)，
        返回所有 rc<0 的列；适合像本例这样顶点数很小的调试场景。
        其他情况下保持原有基于 MIS 的定价逻辑不变。
        """
        # 首先同步对偶信息
        self._update_dual()

        # 默认：调用 Gurobi MIS 子问题 + 解池
        self.set_objective()
        # 构建和求解子问题
        self.solve(time_end)

        # 处理解池中的解，获取 rc<0 或 rc≈0 的可行列
        columns = []

        # 检查是否有解
        if self.model.status == grb.GRB.OPTIMAL or self.model.SolCount > 0:
            # 获取解池中的解数量
            solution_num = self.model.SolCount

            # 遍历解池中所有解
            for i in range(solution_num):
                # 设置当前解的索引
                self.model.setParam(grb.GRB.Param.SolutionNumber, i)

                obj_val = self.model.PoolObjVal  # = -rc(S)

                # 过滤条件：
                # - 默认模式（allow_zero_rc=False）：只保留 -rc(S) > 0 的列 ⇔ rc(S) < 0；
                # - 放宽模式（allow_zero_rc=True）：允许 -rc(S) ≥ 0（rc≤0）的列，
                #   但仍然要排除明显 rc>0 的解。
                if not allow_zero_rc:
                    if obj_val <= 1e-6:
                        continue
                else:
                    # 在放宽模式下，仍然丢弃明显负值的 -rc(S)（对应 rc>0）
                    if obj_val < -1e-6:
                        continue

                # 提取稳定集与对应的充电桩分配：
                # 对于每个顶点 v，查找其在哪个桩 c 上被选中 (x_{v,c}≈1)，
                # 用于后续在列对象中记录 vertex_charger_map。
                stable_set_list = []
                used_vertex_ids = set()
                vertex_charger_map: Dict[int, int] = {}
                for (vid, c), var in self.x_vars.items():
                    if abs(var.Xn - 1.0) < 1e-6 and vid not in used_vertex_ids:
                        used_vertex_ids.add(vid)
                        vertex_charger_map[vid] = int(c)
                        stable_set_list.append(
                            self.auxiliary_graph.vertices_map[vid]
                        )

                if not stable_set_list:
                    continue

                # 创建列对象
                new_column = ColumnIndependentSet(
                    vertex_list=stable_set_list,
                    value=1,
                    associated_pricing_problem=self.pricing_problem,
                    is_artificial=False,
                    creator="Exact Pricing Solver",
                )

                # 将 (顶点 -> 充电桩) 分配信息带入列对象，便于最终输出调度方案
                new_column.vertex_charger_map = vertex_charger_map

                # 计算 reduced cost（调试用）；如需打印，请取消下一行注释
                manual_rc = self._calculate_reduced_cost(new_column)
                vertex_ids = [v.id for v in stable_set_list]
                columns.append(new_column)

                # 断言校验：将校验逻辑与主流程解耦
                self._assert_reduced_cost_consistency(obj_val, new_column)

        # 在 MIS 定价基础上，额外做一次“顶点对”枚举补列，
        # 捕捉像 [2,5] 这种 rc≈0 但对整数解重要的二元独立集。
        pair_columns = self._generate_pair_columns(allow_zero_rc=allow_zero_rc)
        columns.extend(pair_columns)

        return columns

    def _update_dual(self):
        # 从 pricing_problem 上拿到最新的对偶
        self.dual_pi = self.pricing_problem.dual_pi
        self.dual_lambda = self.pricing_problem.dual_lambda
        
    def _calculate_reduced_cost(self, column: ColumnIndependentSet) -> float:
        """计算列的 reduced cost。

        注意：列中的顶点既可能是原始顶点，也可能是 SameColor
        分支产生的“合并顶点”。合并顶点在 AuxiliaryGraph.merged_vertices_map
        中记录了其对应的原始顶点集合，此时 rc 应按这些原始顶点展开累加，
        而不能直接访问合并顶点的 associated_partition（通常为 None）。
        """
        # rc(S) = sum_v (π_v e_v - λ_{n(v)}) 对于 S 中的所有“原始顶点”
        rc = 0.0
        merged_map = getattr(self.auxiliary_graph, "merged_vertices_map", {})

        for v in column.vertex_list:
            # 如果是合并顶点，按其包含的原始顶点展开
            if v in merged_map:
                base_vertices = merged_map[v]
            else:
                base_vertices = [v]

            for base_v in base_vertices:
                # 原始顶点必须有所属分区
                if base_v.associated_partition is None:
                    continue
                pi_v = self.dual_pi.get(base_v.id, 0.0)
                lambda_p = self.dual_lambda.get(base_v.associated_partition.id, 0.0)
                rc += pi_v * base_v.end_time - lambda_p

        return rc

    def _assert_reduced_cost_consistency(self, pool_obj_val: float, column: ColumnIndependentSet) -> None:
        if not self.debug:
            return
        manual_rc = self._calculate_reduced_cost(column)
        # 按你的定义: obj_val = -rc(S)
        diff = abs(pool_obj_val + manual_rc)
        assert diff <= 1e-5, (
            f"Reduced cost 不一致: "
            f"Gurobi obj={pool_obj_val:.6f}, 手算 rc={manual_rc:.6f}, 差异={diff:.6f}"
        )

    def _generate_pair_columns(self, allow_zero_rc: bool = False):
        """在当前辅助图上枚举所有“独立的顶点对”，并根据 rc 生成补充列。

        这是一个轻量级的补充定价：
        - 复杂度 O(|V|^2)，适合当前规模；
        - 不依赖 MIS 解池，能显式捕捉 rc≈0 的二元独立集，
          如小例子中的 [2,5]；
        - 过滤规则与 allow_zero_rc 一致：
          * 默认只保留 rc<0 的列；
          * 放宽模式下保留 rc≤0 的列。
        """
        vertices = list(self.auxiliary_graph.vertices_map.values())
        n = len(vertices)
        # 若顶点过多，可以在这里加一个保护阈值，例如 n>300 时直接跳过
        if n <= 1:
            return []

        # 预构建邻接表，使用辅助图上的边（包含冲突边与同分区边）
        neighbor = {v.id: set() for v in vertices}
        for edge in self.auxiliary_graph.auxiliary_edges:
            u_id = edge.source.id
            v_id = edge.target.id
            if u_id not in neighbor or v_id not in neighbor:
                continue
            neighbor[u_id].add(v_id)
            neighbor[v_id].add(u_id)

        id_to_vertex = {v.id: v for v in vertices}

        columns = []
        all_ids = [v.id for v in vertices]
        for i in range(len(all_ids)):
            vi = all_ids[i]
            for j in range(i + 1, len(all_ids)):
                vj = all_ids[j]
                # 不是独立对则跳过
                if vj in neighbor[vi]:
                    continue

                stable_set_list = [id_to_vertex[vi], id_to_vertex[vj]]
                tmp_column = ColumnIndependentSet(
                    vertex_list=stable_set_list,
                    value=1,
                    associated_pricing_problem=self.pricing_problem,
                    is_artificial=False,
                    creator="Pair Pricing",
                )

                rc = self._calculate_reduced_cost(tmp_column)

                # 过滤规则与 MIS 部分保持一致
                if not allow_zero_rc:
                    if rc >= -1e-6:  # 仅保留 rc<0
                        continue
                else:
                    if rc > 1e-6:  # 仅保留 rc≤0
                        continue

                vertex_ids = [v.id for v in stable_set_list]

                columns.append(tmp_column)

        return columns

    def get_solution(self):
        return self.solution
