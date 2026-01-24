"""QAIA 版本的分支定价入口。

该模块只是对核心分支定价逻辑的薄封装，
具体算法在 bpc.branch_and_price.BranchAndPriceCore 中实现，
这里只绑定 QAIA 版的 MasterProblem / ExactPricingSolver。
"""

from typing import Dict, Any

from model.graph import Graph

from bpc.branch_and_price import BranchAndPriceCore
from cg.master.master_problem import MasterProblem
from cg.pricing.exact_pricing_solver_qaia import ExactPricingSolver


class BranchAndPrice(BranchAndPriceCore):
	"""QAIA 通路的分支定价算法实现。"""

	def __init__(self, graph: Graph, time_limit: int) -> None:
		super().__init__(
			graph=graph,
			time_limit=time_limit,
			master_problem_cls=MasterProblem,
			pricing_solver_cls=ExactPricingSolver,
			pricing_name="main_pricing_QAIA",
			log_prefix="QAIA",
			artificial_creator="artificial_initialization_QAIA",
		)

	def solve(self) -> Dict[str, Any]:  # type: ignore[override]
		"""对外接口保持不变，直接调用核心 solve。"""
		return super().solve()
