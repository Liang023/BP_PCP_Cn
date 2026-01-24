from __future__ import annotations

from typing import Dict, Any, List, Tuple

import gurobipy as grb

from cg.pricing.pricing_problem import PricingProblem
from cg.column_pool import ColumnPool
from cg.column_independent_set import ColumnIndependentSet
from model.a_graph import AuxiliaryGraph
from model.graph import Graph


class MasterProblem:
    """Restricted Master Problem (RMP) 封装。

    - 变量：τ 以及每个列 S 在每个充电桩 c 上的使用变量 ζ_{S,c}
    - 约束：
      * 每个分区（车辆）至少被覆盖一次：∑_{S,c} a_{p,S} ζ_{S,c} ≥ 1
      * 每个顶点 v 的完成时间：∑_{S,c} e_v · a_{v,S} ζ_{S,c} ≤ τ

    这里 RMP 只关心“列 S 自身是否被选”，桩维度通过 ζ_{S,c}
    复制列变量来表示，不改变对偶与 reduced cost 结构。
    """

    def __init__(
        self,
        graph: Graph,
        pricing_problem: PricingProblem,
        column_pool: ColumnPool,
        a_graph: AuxiliaryGraph,
    ) -> None:
        self.graph = graph
        self.pricing_problem = pricing_problem
        self.column_pool = column_pool
        self.a_graph = a_graph

        self._rmp = grb.Model("master")
        self._rmp.Params.LogToConsole = 0
        self._rmp.Params.DualReductions = 0

        # 外层键：associated_pricing_problem；内层键：ColumnIndependentSet
        # 值：该列在各桩上的变量列表 [ζ_{S,0}, ..., ζ_{S,C-1}]
        self.varMap: Dict[Any, Dict[ColumnIndependentSet, List[grb.Var]]] = {}

        # (列, charger_id) -> ζ_{S,c} 变量
        self.charger_var_map: Dict[Tuple[ColumnIndependentSet, int], grb.Var] = {}

        # 每个分区的覆盖约束、每个顶点的时间约束
        self.each_partition_colored_once_constraint: Dict[int, grb.Constr] = {}
        self.vertex_time_constraints: Dict[int, grb.Constr] = {}

        # τ 变量
        self.tau: grb.Var | None = None

        # 人工列变量集合，用于 big-M 目标
        self.artificial_vars: List[grb.Var] = []

        # 当前解与目标
        self.solution: Dict[ColumnIndependentSet, float] | None = None
        self.objective: float = 0.0

        # 对偶变量
        self.dual_pi: Dict[int, float] = {}
        self.dual_lambda: Dict[int, float] = {}

        self._build_constraints()

    # ------------------------------------------------------------------
    # 模型构建
    # ------------------------------------------------------------------
    def _build_constraints(self) -> None:
        """创建 τ、分区覆盖约束和顶点时间约束。"""

        # 1) τ 变量
        self.tau = self._rmp.addVar(
            lb=0.0, vtype=grb.GRB.CONTINUOUS, name="tau"
        )
        # 2) 每个分区恰好被覆盖一次：∑ ζ_{S,c} = 1
        #    这保证每辆车只被调度一次（不会在多个列/桩中重复出现）。
        for part in self.graph.partitions:
            lhs = grb.LinExpr()
            constr = self._rmp.addConstr(lhs == 1.0, name=f"cover_part_{part.id}")
            self.each_partition_colored_once_constraint[part.id] = constr

        # 3) 顶点完成时间约束：∑ e_v · ζ_{S,c} ≤ τ
        for v in self.graph.vertices:
            lhs = -self.tau
            constr = self._rmp.addConstr(lhs <= 0.0, name=f"vertex_time_{v.id}")
            self.vertex_time_constraints[v.id] = constr

        # 4) 针对“同一充电桩上的冲突边”建立容量约束：
        #    对每条辅助边 (u,v) 及每个桩 c，
        #        ∑_{S: u∈S 或 v∈S} ζ_{S,c} ≤ 1
        #    这样即使 u、v 分别来自不同列，也不能同时落在同一桩上，
        #    从而消除你在日志中看到的“同桩时间重叠”现象。
        self.edge_capacity_constraints: Dict[Tuple[int, int], grb.Constr] = {}
        num_chargers = max(int(getattr(self.graph, "num_chargers", 1)), 1)
        for edge_idx, _edge in enumerate(self.a_graph.auxiliary_edges):
            for c in range(num_chargers):
                lhs = grb.LinExpr()
                constr = self._rmp.addConstr(
                    lhs <= 1.0, name=f"edge_cap_{edge_idx}_ch{c}"
                )
                self.edge_capacity_constraints[(edge_idx, c)] = constr

        self._rmp.update()

    # ------------------------------------------------------------------
    # 列增广
    # ------------------------------------------------------------------
    def _collect_column_coeffs(
        self, column_independent_set: ColumnIndependentSet
    ) -> Tuple[Dict[int, float], Dict[int, float]]:
        """汇总列 S 在各分区、顶点时间约束中的系数。"""

        merged_map = getattr(self.a_graph, "merged_vertices_map", {})

        part_terms: Dict[int, float] = {}
        time_terms: Dict[int, float] = {}

        for vertex in column_independent_set.vertex_list:
            base_vertices = merged_map.get(vertex, [vertex])
            for base_v in base_vertices:
                if base_v.associated_partition is None:
                    continue

                part_id = base_v.associated_partition.id
                part_terms[part_id] = part_terms.get(part_id, 0.0) + 1.0

                # 顶点时间约束中 e_v 的系数
                v_id = base_v.id
                if v_id in self.vertex_time_constraints:
                    time_terms[v_id] = time_terms.get(v_id, 0.0) + float(
                        getattr(base_v, "end_time", 0.0)
                    )

        return part_terms, time_terms

    def add_column_to_rmp(self, column_independent_set: ColumnIndependentSet) -> None:
        """将一个列 S 加入 RMP，并为每个桩创建 ζ_{S,c} 变量。"""

        pp_key = column_independent_set.associated_pricing_problem

        # 若该列已经存在于 varMap 中则直接返回
        if pp_key in self.varMap and column_independent_set in self.varMap[pp_key]:
            return

        part_terms, time_terms = self._collect_column_coeffs(column_independent_set)

        num_chargers = getattr(self.graph, "num_chargers", 1)
        num_chargers = max(int(num_chargers), 1)

        # 该列涉及到的“原始顶点 ID”集合（考虑 SameColor 展开）
        merged_map = getattr(self.a_graph, "merged_vertices_map", {})
        vertex_ids: set[int] = set()
        for vertex in column_independent_set.vertex_list:
            base_vertices = merged_map.get(vertex, [vertex])
            for base_v in base_vertices:
                vertex_ids.add(base_v.id)

        # 确保键存在
        if pp_key not in self.varMap:
            self.varMap[pp_key] = {}

        charger_vars: List[grb.Var] = []

        for c in range(num_chargers):
            col_obj = grb.Column()

            # 分区覆盖约束系数
            for part_id, coeff in part_terms.items():
                constr_part = self.each_partition_colored_once_constraint[part_id]
                col_obj.addTerms(coeff, constr_part)

            # 顶点时间约束系数
            for v_id, coeff_et in time_terms.items():
                constr_time = self.vertex_time_constraints[v_id]
                col_obj.addTerms(coeff_et, constr_time)

            # 冲突边-充电桩容量约束系数：
            # 若该列包含某条边 (u,v) 的任一端点，则在对应桩 c 的边容量约束中
            # 其系数为 1（由于列本身是 MIS，不会同时含有 u 和 v）。
            for edge_idx, edge in enumerate(self.a_graph.auxiliary_edges):
                u_id = edge.source.id
                v_id = edge.target.id
                if (u_id not in vertex_ids) and (v_id not in vertex_ids):
                    continue
                constr_cap = self.edge_capacity_constraints.get((edge_idx, c))
                if constr_cap is not None:
                    col_obj.addTerms(1.0, constr_cap)

            # 列变量 ζ_{S,c} 的目标系数为 0，仅由 τ 作为目标
            var = self._rmp.addVar(
                lb=0.0,
                vtype=grb.GRB.CONTINUOUS,
                obj=0.0,
                name=f"column_{getattr(column_independent_set, 'columnid', id(column_independent_set))}_ch{c}",
                column=col_obj,
            )

            charger_vars.append(var)
            self.charger_var_map[(column_independent_set, c)] = var

            # 人工列变量需要记录，以便 big-M 目标惩罚
            if getattr(column_independent_set, "is_artificial", False) or getattr(
                column_independent_set, "is_artificial_column", False
            ):
                self.artificial_vars.append(var)

        self.varMap[pp_key][column_independent_set] = charger_vars
        self._rmp.update()

    # ------------------------------------------------------------------
    # 求解与对偶
    # ------------------------------------------------------------------
    def solveMaster(self, time_end: float) -> Tuple[Dict[ColumnIndependentSet, float], Tuple[Dict[int, float], Dict[int, float]], float]:
        """求解主问题并返回 (solution, (dual_pi, dual_lambda), tau_value)。"""

        import time as _time

        # 时间限制（不能为负）
        time_limit = max(0.0, float(time_end - _time.time()))
        self._rmp.Params.TimeLimit = time_limit

        # 精度与方法
        self._rmp.Params.OptimalityTol = 1e-9
        self._rmp.Params.FeasibilityTol = 1e-9
        self._rmp.Params.BarConvTol = 1e-9
        self._rmp.Params.Method = 1  # 对偶单纯形

        # 第一步：带 big-M 惩罚的目标，用于得到当前节点的原始解
        bigM = 100.0
        if self.artificial_vars:
            obj_expr = self.tau + bigM * grb.quicksum(self.artificial_vars)
        else:
            obj_expr = self.tau
        self._rmp.setObjective(obj_expr, grb.GRB.MINIMIZE)
        self._rmp.update()

        self._rmp.optimize()

        status = self._rmp.status

        # 若在时间限制内完全没有找到可行解，则直接抛出异常，后续不能访问 X 属性
        if status == grb.GRB.TIME_LIMIT and self._rmp.SolCount == 0:
            raise grb.GurobiError(
                grb.GRB.TIME_LIMIT,
                "Time limit reached without solution",
            )

        # 仅当模型是最优或在时间限制内至少找到一个可行解时，才允许继续访问变量取值
        if status not in (
            grb.GRB.OPTIMAL,
            grb.GRB.TIME_LIMIT,
        ):
            # 其他异常状态直接抛出
            raise grb.GurobiError(status, "Master problem did not solve to optimal")

        tau_value = float(self.tau.X) if self.tau is not None else float("inf")

        # 提取当前列的取值（对所有状态一致）
        self.solution = {}
        for pp_key, var_dict in self.varMap.items():
            for col, var_list in var_dict.items():
                total_val = sum(v.X for v in var_list)
                if total_val > 1e-6:
                    self.solution[col] = total_val

        # 第二步：纯 τ 目标，只为获取对偶 (π, λ)
        self._rmp.setObjective(self.tau, grb.GRB.MINIMIZE)
        self._rmp.optimize()
        if self._rmp.status != grb.GRB.OPTIMAL:
            raise grb.GurobiError(
                self._rmp.status,
                "Tau-only master problem for duals is not optimal",
            )

        self._get_dual_variables()
        return self.solution, (self.dual_pi, self.dual_lambda), tau_value

    def _get_dual_variables(self) -> None:
        """读取对偶变量 π_v（时间约束）与 λ_p（分区覆盖）。"""

        # 顶点层面的 π_v
        self.dual_pi = {}
        for v in self.graph.vertices:
            constr = self.vertex_time_constraints.get(v.id)
            if constr is not None:
                self.dual_pi[v.id] = float(constr.Pi)

        # 分区层面的 λ_p
        self.dual_lambda = {}
        for part in self.graph.partitions:
            constr = self.each_partition_colored_once_constraint.get(part.id)
            if constr is not None:
                self.dual_lambda[part.id] = float(constr.Pi)

    # ------------------------------------------------------------------
    # 解读当前 RMP 解中的“被选中列”
    # ------------------------------------------------------------------
    def get_integer_solution_independent_sets(self, threshold: float = 0.5) -> List[Dict[str, Any]]:
        """返回当前主问题解中被选中的列（按阈值聚合 ζ_{S,c}）。"""

        results: List[Dict[str, Any]] = []

        for pp_key, var_dict in self.varMap.items():
            for col, var_list in var_dict.items():
                val = sum(v.X for v in var_list)
                if val >= threshold:
                    vertex_ids = [v.id for v in col.vertex_list]
                    vertex_partition_pairs = [
                        (v.id, v.associated_partition.id)
                        for v in col.vertex_list
                        if v.associated_partition is not None
                    ]
                    results.append(
                        {
                            "column_id": getattr(col, "columnid", None),
                            "value": float(val),
                            "vertex_ids": vertex_ids,
                            "vertex_partition_pairs": vertex_partition_pairs,
                        }
                    )

        return results