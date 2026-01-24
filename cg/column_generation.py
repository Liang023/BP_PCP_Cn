from cg.master.master_problem import MasterProblem
from cg.pricing.pricing_problem import PricingProblem
from cg.pricing.exact_pricing_solver import ExactPricingSolver
from cg.column_pool import ColumnPool
from Config import Config

import time
import math
from typing import List
from cg.column_independent_set import ColumnIndependentSet


class ColumnGeneration:
    """
    列生成主流程控制器：在主问题与子问题之间迭代，持续引入具有负 reduced cost 的列，
    直到满足终止条件（收敛或界限达到）。

    - invokeMaster: 将新列加入 RMP，求解主问题并获取对偶与目标值；
    - invokePricing: 用对偶更新定价问题，求解并返回新列；
    - check_termination: 依据上下界与容差判断是否停止迭代。
    """
    def __init__(
        self,
        master: MasterProblem,
        pricing_problem: PricingProblem,
        pricing_solver: ExactPricingSolver,
        column_pool: ColumnPool,
        upper_bound: float,
        lower_bound: float
    ):
        self.master = master
        self.pricing_problem = pricing_problem
        self.pricing_solver = pricing_solver
        self.column_pool = column_pool
        self.upper_bound = upper_bound
        self.lower_bound = lower_bound
        self.lower_bound = 0.0
        # 统计信息：主问题与定价子问题累计求解时间、调用次数、生成列数量
        self.masterSolveTime = 0.0
        self.dual: List[float] = []
        self.pricingSolveTime = 0.0
        self.pricingCallCount = 0
        self.generatedColumnCount = 0
        self.masterObjective = 0.0
        self.iteration = 0
        self.solution = None
        self.new_columns = []
        self.config = Config()
    def solve(self, time_end: int):
        """执行列生成迭代直至终止，返回解与主问题目标值。"""
        self.new_columns = self.column_pool.columns
        while True:
            self.iteration += 1
            self.invokeMaster(self.new_columns, time_end)
            if self.check_termination():
                break

            # 第 1 步：严格 rc<0 的定价，生成候选新列
            raw_columns = self.invokePricing(time_end, self.dual, allow_zero_rc=False)

            effective_new_columns = []
            for column in raw_columns:
                if self.column_pool.addColumn(column):
                    effective_new_columns.append(column)

            if effective_new_columns:
                # 找到了新的 rc<0 列，继续下一轮列生成
                self.new_columns = effective_new_columns
                continue

            # 第 2 步：在严格 rc<0 已经没有新列的情况下，
            # 再放宽一次 rc≈0 的定价，尝试引入“平价备选列”。
            relaxed_new_columns = []
            raw_columns_relaxed = self.invokePricing(time_end, self.dual, allow_zero_rc=True)
            for column in raw_columns_relaxed:
                if self.column_pool.addColumn(column):
                    relaxed_new_columns.append(column)

            if relaxed_new_columns:
                # 放宽 rc 后得到了新列，继续迭代
                self.new_columns = relaxed_new_columns
                continue

            # 两种定价都未产生新列，列生成在本节点收敛
            break
        self.solution = self.master.solution
        return self.solution,self.masterObjective
    
    def check_termination(self):
        """终止判定。

        注意：RMP 的 masterObjective 只有在“列已经生成完毕（没有 rc<0 的列）”
        时才是对完整主问题的有效下界。

        这里不再在列生成迭代内部用 `masterObjective >= upper_bound` 提前停止，
        否则会在尚未跑定价、列集不完整时就拿一个虚高的下界去剪枝节点，
        像本例节点 3 那样直接错过 τ=11 的更优解。

        列生成的终止完全依靠外层 while 循环的 `foundNewColumn` 逻辑：
        当定价找不到新列（rc<0）时，循环自然结束，此时 masterObjective
        才可作为该节点的 LP 下界交给分支定价框架做剪枝。
        """
        return False
            
    def invokeMaster(self,new_columns:List[ColumnIndependentSet], time_end: int):
        """将新列加入 RMP 并求解主问题，更新对偶与目标值。"""
        c_time = time.time()
        for column in new_columns:
            self.master.add_column_to_rmp(column)
            
        solution, duals, obj_val = self.master.solveMaster(time_end)
        # 累计主问题求解耗时
        self.masterSolveTime += time.time() - c_time
        dual_pi, dual_lambda = duals
        self.masterObjective = obj_val
        self.dual = duals
    
    def invokePricing(self, time_end: int, dual, allow_zero_rc: bool = False):
        """用对偶更新定价问题并求解，返回新列。

        Args:
            time_end: 全局时间上限。
            dual: (dual_pi, dual_lambda)。
            allow_zero_rc: 是否在本轮定价中放宽接受 rc≈0 的列。
        """
        c_time = time.time()
        # 记录一次定价调用
        self.pricingCallCount += 1
        dual_pi, dual_lambda = dual
        self.pricing_problem.update_pricing_problem(dual_pi, dual_lambda)
        new_columns = self.pricing_solver.generate_columns(time_end, allow_zero_rc=allow_zero_rc)
        # 累计定价求解耗时与生成列数量
        self.pricingSolveTime += time.time() - c_time
        if new_columns:
            self.generatedColumnCount += len(new_columns)
        return new_columns

    def _current_solution_near_integer(self) -> bool:
        """简单判定当前主问题解是否接近整数。

        这里实现一个非常保守的近似：
        - 若 master.solution 为空，直接返回 False；
        - 否则检查列变量值是否大部分在 {0,1} 附近。

        注意：这是一个启发式，仅用于触发一次 allow_zero_rc，
        不会影响算法的正确性界限，只影响性能和是否更早发现某些 rc≈0 列。
        """
        sol = getattr(self.master, "solution", None)
        if not sol:
            return False

        z_values = list(sol.values())
        if not z_values:
            return False

        near_int = 0
        for val in z_values:
            if abs(val - 0.0) <= 1e-4 or abs(val - 1.0) <= 1e-4:
                near_int += 1

        ratio = near_int / len(z_values)
        return ratio >= 0.9