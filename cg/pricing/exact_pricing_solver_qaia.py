"""基于 QAIA 的 QUBO 定价求解器。

- 变量：对每个辅助图顶点 v 以及每个充电桩 c，构造二进制变量 x_{v,c}∈{0,1}；
- 约束 1（车辆选择）：对每个分区 p，所有 (v,c) 满足
      ∑_{v∈p}∑_c a_{p,v} x_{v,c} = 1（a_{p,v} 处理 SameColor 合并情况）；
- 约束 2（冲突边）：对每条跨车冲突边 (u,v) 及任意桩 c，
      不允许 x_{u,c}=x_{v,c}=1，通过 QUBO 惩罚 x_{u,c} x_{v,c} 实现；
- 目标：在上述约束的惩罚项基础上，最大化
      ∑_{v,c} w_v x_{v,c}，其中 w_v 由 AuxiliaryGraph.weight_v 给出
      （即来自主问题的对偶信息）。

- 不再显式建 y_c 变量与 ∑ y_c 的惩罚，而是专注于“列结构”本身；
- 使用 QAIA 库（SimCIM / ASB / TSB 等）在 QUBO 上做连续动力学近似搜索。
"""

from typing import Dict, List, Tuple, Optional
import os
import time

import numpy as np

from cg.column_independent_set import ColumnIndependentSet
from cg.pricing.pricing_problem import PricingProblem
from model.a_graph import AuxiliaryGraph
from qaia import (
	CAC,
	CFC,
	LQA,
	NMFA,
	ASB,
	BSB,
	DSB,
	TSB,
	USB,
	LSB,
	SFC,
	SimCIM,
)


class ExactPricingSolver:

	solution = None

	def __init__(
		self, auxiliary_graph: AuxiliaryGraph, pricing_problem: PricingProblem
	):
		self.pricing_problem = pricing_problem
		self.auxiliary_graph = auxiliary_graph
		self.debug = bool(int(os.getenv("BPC_DEBUG", "0")))

		# QUBO 相关参数（可通过环境变量调整）
		self.qubo_lambda_part = float(
			os.getenv("BPC_QUBO_LAMBDA_PART", "10.0")
		)
		self.qubo_lambda_conflict = float(
			os.getenv("BPC_QUBO_LAMBDA_CONFLICT", "10.0")
		)
		self.greedy_iters = int(os.getenv("BPC_GREEDY_ITERS", "80"))
		self.greedy_batch = int(os.getenv("BPC_GREEDY_BATCH", "8"))
		self.greedy_restarts = int(os.getenv("BPC_GREEDY_RESTARTS", "1"))

		# SB 系列（ASB/BSB/DSB）专用的时间步长与 xi
		self.sb_dt = float(os.getenv("BPC_QAIA_DT", "0.5"))
		self.sb_xi = float(os.getenv("BPC_QAIA_XI", "0.05"))

		# QAIA 算法选择
		self.qaia_algo_name = os.getenv("BPC_QAIA_ALGO", "SimCIM").strip()
		self.qaia_backend = os.getenv("BPC_QAIA_BACKEND", "cpu-float32").strip()

		# 预处理：构造 x_{v,c} 变量索引、分区表达式、冲突对等
		self._build_variable_index()
		# 对偶相关量由 PricingProblem 在每次定价前更新
		self._update_dual()
		self._update_weights_from_auxgraph()

	def _build_variable_index(self) -> None:
		"""基于当前辅助图构造 QUBO 变量索引及约束结构。

		- 为每个顶点 v 与每个充电桩 c 创建 x_{v,c} 变量；
		- 基于 merged_vertices_map 构造“每个分区的线性组合”系数；
		- 为每条跨车冲突边 (u,v)、每个桩 c 记录对应的变量索引对。
		"""
		self.num_chargers = max(
			int(getattr(self.auxiliary_graph.graph, "num_chargers", 1)), 1
		)
		self.vertices = list(self.auxiliary_graph.vertices_map.values())
		self.merged_map = getattr(self.auxiliary_graph, "merged_vertices_map", {})

		self.var_index: Dict[Tuple[int, int], int] = {}
		self.index_to_key: List[Tuple[int, int]] = []

		idx = 0
		for v in self.vertices:
			for c in range(self.num_chargers):
				self.var_index[(v.id, c)] = idx
				self.index_to_key.append((v.id, c))
				idx += 1

		self.num_vars = idx

		# ------------------------------------------------------------------
		# 为“每个分区恰好一个候选”约束预计算系数：
		#   对每个分区 p，表达式为
		#       E_p(x) = ∑_{(v,c)} a_{p,v} x_{v,c} - 1 = 0
		#   其中 a_{p,v} 按 merged_vertices_map 展开基顶点计数。
		# ------------------------------------------------------------------
		self.partition_terms: Dict[int, List[Tuple[int, float]]] = {}
		for part in self.auxiliary_graph.graph.partitions:
			self.partition_terms[part.id] = []

		# 先按 (变量 -> 各分区系数) 收集
		for (vid, c), index in self.var_index.items():
			vertex = self.auxiliary_graph.vertices_map[vid]
			if vertex in self.merged_map:
				base_vertices = self.merged_map[vertex]
			else:
				base_vertices = [vertex]

			coeff_per_part: Dict[int, float] = {}
			for base_v in base_vertices:
				if base_v.associated_partition is None:
					continue
				pid = base_v.associated_partition.id
				coeff_per_part[pid] = coeff_per_part.get(pid, 0.0) + 1.0

			for pid, coeff in coeff_per_part.items():
				self.partition_terms[pid].append((index, coeff))

		# ------------------------------------------------------------------
		# 冲突对：对每条跨车冲突边 (u,v) 及每个桩 c，记录 (x_{u,c}, x_{v,c})。
		# ------------------------------------------------------------------
		self.edge_x_pairs: List[Tuple[int, int]] = []
		for edge in self.auxiliary_graph.auxiliary_edges:
			u = edge.source
			v = edge.target
			if (
				u.associated_partition is None
				or v.associated_partition is None
				or u.associated_partition.id == v.associated_partition.id
			):
				# 仅考虑不同分区之间的冲突边
				continue
			for c in range(self.num_chargers):
				idx_u = self.var_index.get((u.id, c))
				idx_v = self.var_index.get((v.id, c))
				if idx_u is None or idx_v is None:
					continue
				if idx_u == idx_v:
					continue
				self.edge_x_pairs.append((min(idx_u, idx_v), max(idx_u, idx_v)))

		# 去重
		self.edge_x_pairs = sorted(set(self.edge_x_pairs))

		# ------------------------------------------------------------------
		# 为后续贪心修复准备的顶点级结构（不改变 QUBO 的构建方式）：
		#   - vertex_list / vertex_id_to_index ：辅助图顶点及其索引；
		#   - vertex_edge_pairs              ：基于辅助图边的冲突对 (i,j)；
		#   - base_vertices_by_vindex        ：SameColor 展开的原始顶点列表；
		#   - partition_vertex_indices       ：每个分区对应的顶点索引集合。
		# 这些仅用于 QUBO 解出来之后的贪心修复步骤。
		# ------------------------------------------------------------------
		self.vertex_list = list(self.vertices)
		self.vertex_id_to_index: Dict[int, int] = {
			v.id: idx for idx, v in enumerate(self.vertex_list)
		}

		# 辅助图边映射到顶点索引对，用于稳定集修复
		vertex_edge_set: set[Tuple[int, int]] = set()
		for edge in self.auxiliary_graph.auxiliary_edges:
			u_id = edge.source.id
			v_id = edge.target.id
			if u_id not in self.vertex_id_to_index or v_id not in self.vertex_id_to_index:
				continue
			ui = self.vertex_id_to_index[u_id]
			vi = self.vertex_id_to_index[v_id]
			if ui == vi:
				continue
			vertex_edge_set.add((min(ui, vi), max(ui, vi)))
		self.vertex_edge_pairs: List[Tuple[int, int]] = sorted(vertex_edge_set)

		# SameColor 合并展开到原始顶点
		self.base_vertices_by_vindex: List[List[object]] = []
		for v in self.vertex_list:
			if v in self.merged_map:
				self.base_vertices_by_vindex.append(list(self.merged_map[v]))
			else:
				self.base_vertices_by_vindex.append([v])

		# 每个分区包含的顶点索引集合
		self.partition_vertex_indices: Dict[int, List[int]] = {}
		graph_partitions = getattr(self.auxiliary_graph.graph, "partitions", [])
		for part in graph_partitions:
			self.partition_vertex_indices[part.id] = []

		for vidx, base_vertices in enumerate(self.base_vertices_by_vindex):
			for base_v in base_vertices:
				if getattr(base_v, "associated_partition", None) is None:
					continue
				pid = base_v.associated_partition.id
				if pid in self.partition_vertex_indices:
					self.partition_vertex_indices[pid].append(vidx)

	def _update_dual(self) -> None:
		"""从 PricingProblem 同步最新对偶值。"""
		self.dual_pi = self.pricing_problem.dual_pi
		self.dual_lambda = self.pricing_problem.dual_lambda

	def _update_weights_from_auxgraph(self) -> None:
		"""从 AuxiliaryGraph 同步顶点权重 w_v（以顶点 ID 为键）。"""
		self.weights_v: Dict[int, float] = dict(self.auxiliary_graph.weight_v)
		# 同时为顶点级贪心修复构造权重向量
		if hasattr(self, "vertex_list"):
			self.vertex_weights: List[float] = [
				float(self.weights_v.get(v.id, 0.0)) for v in self.vertex_list
			]

	def _add_equality_constraint_qubo(
		self,
		Q: np.ndarray,
		terms: List[Tuple[int, float]],
		rhs: float,
		penalty: float,
	) -> None:
		"""将 (∑ a_i z_i - rhs)^2 * penalty 展开到 QUBO 矩阵。

		其中 z_i∈{0,1}，不会引入新的松弛变量；
		对角项与二次项都直接累加到 Q 中，常数项忽略。
		"""
		if not terms or penalty <= 0.0:
			return

		# 线性（对角）与二次项
		for i, a_i in terms:
			# z_i^2 = z_i，因此对角系数为 penalty * (a_i^2 - 2*rhs*a_i)
			Q[i, i] += penalty * (a_i * a_i - 2.0 * rhs * a_i)

		for idx1 in range(len(terms)):
			i, a_i = terms[idx1]
			for idx2 in range(idx1 + 1, len(terms)):
				j, a_j = terms[idx2]
				coef = 2.0 * penalty * a_i * a_j
				Q[i, j] += coef
				Q[j, i] += coef

	def _build_qubo_matrix(self) -> np.ndarray:
		"""根据当前权重与约束构造 QUBO 矩阵 Q（能量 x^T Q x）。"""
		n = self.num_vars
		Q = np.zeros((n, n), dtype=float)

		# 1) 目标项：-∑_{v,c} w_v x_{v,c}
		for index, (vid, _c) in enumerate(self.index_to_key):
			w_v = float(self.weights_v.get(vid, 0.0))
			if w_v != 0.0:
				Q[index, index] += -w_v

		# 2) 分区等式约束：对每个分区 p，E_p(x)=0
		for pid, terms in self.partition_terms.items():
			if not terms:
				continue
			self._add_equality_constraint_qubo(
				Q,
				terms,
				rhs=1.0,
				penalty=self.qubo_lambda_part,
			)

		# 3) 冲突惩罚：λ_conflict * ∑ x_{u,c} x_{v,c}
		lam_c = self.qubo_lambda_conflict
		if lam_c > 0.0:
			for i, j in self.edge_x_pairs:
				Q[i, j] += lam_c
				Q[j, i] += lam_c

		return Q

	def _solve_qubo_with_qaia(
		self,
		Q: np.ndarray,
		time_end: float,
	) -> np.ndarray:
		"""调用 QAIA 库在给定 QUBO 上做近似求解。

		返回一个 0/1 比特向量（长度等于 Q 的维度）。
		"""
		n = Q.shape[0]
		if n == 0:
			return np.zeros(0, dtype=np.int8)

		algo = (self.qaia_algo_name or "").strip()
		algo_map = {
			"SimCIM": SimCIM,
			"CAC": CAC,
			"CFC": CFC,
			"LQA": LQA,
			"NMFA": NMFA,
			"ASB": ASB,
			"BSB": BSB,
			"DSB": DSB,
			"TSB": TSB,
			"USB": USB,
			"LSB": LSB,
			"SFC": SFC,
		}

		cls = algo_map.get(algo)
		if cls is None:
			raise RuntimeError(f"[ExactPricingSolver-QUBO] 未识别的 QAIA 算法名称: {algo}")

		# 从 QUBO Q 中构造 Ising 形式的 (J, h)
		h = np.diag(Q).astype(float).copy()
		J = Q.astype(float).copy()
		idx_diag = np.diag_indices_from(J)
		J[idx_diag] = 0.0

		scaling = float(
			max(
				1.0,
				float(np.abs(h).max(initial=0.0)),
				float(np.abs(J).max(initial=0.0)),
			)
		)
		h = h / scaling
		J = J / scaling * 2.0

		n_iters = max(10, self.greedy_iters)
		batch_size = max(1, self.greedy_batch)
		n_restarts = max(1, self.greedy_restarts)

		best_bits: Optional[np.ndarray] = None
		best_val = float("inf")

		for _ in range(n_restarts):
			if time.time() >= time_end:
				break

			try:
				if algo in {"ASB", "BSB", "DSB"}:
					solver = cls(
						J,
						h=h,
						n_iter=int(n_iters),
						batch_size=int(batch_size),
						dt=self.sb_dt,
						xi=self.sb_xi,
						backend=self.qaia_backend or "cpu-float32",
					)
				else:
					solver = cls(
						J,
						h=h,
						n_iter=int(n_iters),
						batch_size=int(batch_size),
						backend=self.qaia_backend or "cpu-float32",
					)
				solver.update()
			except Exception as e:  # noqa: BLE001
				raise RuntimeError(
					f"[ExactPricingSolver-QUBO] QAIA 算法 {algo} 执行失败: {e}"
				) from e

			x_cont = getattr(solver, "x", None)
			if x_cont is None:
				raise RuntimeError(
					f"[ExactPricingSolver-QUBO] QAIA 算法 {algo} 未产生自旋解 x"
				)

			try:
				import torch  # type: ignore
				if "torch" in str(type(x_cont)):
					x_np = x_cont.detach().cpu().numpy()
				else:
					x_np = np.asarray(x_cont, dtype=float)
			except Exception:  # noqa: BLE001
				x_np = np.asarray(x_cont, dtype=float)

			if x_np.ndim == 1:
				x_np = x_np.reshape(-1, 1)

			batch = x_np.shape[1]
			for b in range(batch):
				spin = np.sign(x_np[:, b])
				bits = ((spin + 1.0) / 2.0).astype(np.int8)
				# 能量：x^T Q x
				val = float(bits @ (Q @ bits))
				if val < best_val:
					best_val = val
					best_bits = bits

		if best_bits is None:
			best_bits = np.zeros(n, dtype=np.int8)

		return best_bits

	def _repair_to_stable_set_vertex(self, vertex_bits: np.ndarray) -> np.ndarray:
		"""在顶点层面基于权重消除辅助图边上的冲突，得到稳定集近似。

		该步骤不改变 QUBO 的构建方式，只在 QUBO 解出后做一次贪心修复，
		逻辑与 origin.py 中的 `_repair_to_stable_set` 一致：
		若一条边两端都被选中，则保留权重较大的一端。
		"""
		if not getattr(self, "vertex_edge_pairs", None):
			return vertex_bits

		bits = vertex_bits.copy()
		for ui, vi in self.vertex_edge_pairs:
			if bits[ui] == 1 and bits[vi] == 1:
				w_ui = float(self.vertex_weights[ui]) if hasattr(self, "vertex_weights") else 0.0
				w_vi = float(self.vertex_weights[vi]) if hasattr(self, "vertex_weights") else 0.0
				if w_ui >= w_vi:
					bits[vi] = 0
				else:
					bits[ui] = 0
		return bits

	def _repair_to_feasible_set(self, bits_vc: np.ndarray) -> np.ndarray:
		"""将 QUBO 得到的 x_{v,c} 比特向量修复为顶点级可行解。

		步骤：
		1) 先将 (v,c) 维度的比特聚合到顶点层面：若某顶点在任意桩上被选中，
		   则认为该顶点被选中；
		2) 调用 `_repair_to_stable_set_vertex` 基于辅助图边消除冲突；
		3) 按分区保证“每个分区恰好一个候选”，与 origin.py 的
		   `_repair_to_feasible_set` 思路一致：
		   - 若该分区未选任何顶点，则在候选中选权重最大的一个；
		   - 若选了多个，则仅保留权重最大的一个。

		注意：第 3 步可能会重新引入少量冲突，但整体上会在
		QUBO 解的基础上得到一个结构更规整的列，满足“每车一个候选”。
		"""
		if not getattr(self, "vertex_list", None):
			return np.zeros(0, dtype=np.int8)

		n_vertices = len(self.vertex_list)
		vertex_bits = np.zeros(n_vertices, dtype=np.int8)
		# (v,c) 比特 → 顶点比特（按 OR 聚合）
		for index, b in enumerate(bits_vc):
			if b != 1:
				continue
			vid, _c = self.index_to_key[index]
			v_idx = self.vertex_id_to_index.get(vid)
			if v_idx is not None:
				vertex_bits[v_idx] = 1

		# 1) 基于辅助图边先修复为稳定集
		bits = self._repair_to_stable_set_vertex(vertex_bits)

		# 2) 保证每个分区恰好一个候选（贪心修复）
		if getattr(self, "partition_vertex_indices", None):
			for pid, idx_list in self.partition_vertex_indices.items():
				if not idx_list:
					continue
				selected = [i for i in idx_list if bits[i] == 1]
				if len(selected) == 0:
					# 该分区尚未选中任何顶点：在候选中选权重最大的顶点
					best_idx = max(
						idx_list,
						key=lambda i: float(self.vertex_weights[i]) if hasattr(self, "vertex_weights") else 0.0,
					)
					bits[best_idx] = 1
				elif len(selected) > 1:
					# 该分区选中了多个顶点：仅保留权重最大的一个
					best_idx = max(
						selected,
						key=lambda i: float(self.vertex_weights[i]) if hasattr(self, "vertex_weights") else 0.0,
					)
					for i in selected:
						if i != best_idx:
							bits[i] = 0

		return bits

	def _calculate_reduced_cost(self, column: ColumnIndependentSet) -> float:
		"""根据当前对偶值精确计算 reduced cost。"""
		rc = 0.0
		merged_map = getattr(self.auxiliary_graph, "merged_vertices_map", {})

		for v in column.vertex_list:
			if v in merged_map:
				base_vertices = merged_map[v]
			else:
				base_vertices = [v]

			for base_v in base_vertices:
				if base_v.associated_partition is None:
					continue
				pi_v = self.dual_pi.get(base_v.id, 0.0)
				lambda_p = self.dual_lambda.get(base_v.associated_partition.id, 0.0)
				rc += pi_v * base_v.end_time - lambda_p
		return rc

	def generate_columns(self, time_end: int, allow_zero_rc: bool = False):
		"""在 QUBO 上近似求解子问题，并生成列。

		与精确定价版本保持接口一致：
		- 默认只返回 rc<0 的列；
		- 当 allow_zero_rc=True 时，允许返回 rc≤0 的列。
		"""
		self._update_dual()
		self._update_weights_from_auxgraph()

		remain_time = time_end - time.time()
		if remain_time <= 0.0 or self.num_vars == 0:
			return []

		Q = self._build_qubo_matrix()
		bits_vc = self._solve_qubo_with_qaia(Q, time_end=time_end)

		columns: List[ColumnIndependentSet] = []

		# 先对 QUBO 解做一次顶点级贪心修复，得到“稳定集+每车一个候选”的解
		vertex_bits = self._repair_to_feasible_set(bits_vc)
		stable_vertices: List[object] = [
			self.vertex_list[i]
			for i, b in enumerate(vertex_bits)
			if b == 1
		]

		if stable_vertices:
			new_column = ColumnIndependentSet(
				vertex_list=stable_vertices,
				value=1,
				associated_pricing_problem=self.pricing_problem,
				is_artificial=False,
				creator="Exact Pricing Solver (QUBO QAIA)",
			)

			rc = self._calculate_reduced_cost(new_column)
			if not allow_zero_rc:
				if rc < -1e-6:
					columns.append(new_column)
			else:
				if rc <= 1e-6:
					columns.append(new_column)

		# 轻量级“顶点对”补列，与精确定价器保持一致
		pair_columns = self._generate_pair_columns(allow_zero_rc=allow_zero_rc)
		columns.extend(pair_columns)

		self.solution = columns[0] if columns else None
		return columns

	def _generate_pair_columns(self, allow_zero_rc: bool = False) -> List[ColumnIndependentSet]:
		"""在当前辅助图上枚举所有“独立的顶点对”，并根据 rc 生成补充列。"""
		vertices = list(self.auxiliary_graph.vertices_map.values())
		n = len(vertices)
		if n <= 1:
			return []

		neighbor = {v.id: set() for v in vertices}
		for edge in self.auxiliary_graph.auxiliary_edges:
			u_id = edge.source.id
			v_id = edge.target.id
			if u_id not in neighbor or v_id not in neighbor:
				continue
			neighbor[u_id].add(v_id)
			neighbor[v_id].add(u_id)

		id_to_vertex = {v.id: v for v in vertices}

		columns: List[ColumnIndependentSet] = []
		all_ids = [v.id for v in vertices]
		for i in range(len(all_ids)):
			vi = all_ids[i]
			for j in range(i + 1, len(all_ids)):
				vj = all_ids[j]
				if vj in neighbor[vi]:
					continue

				stable_set_list = [id_to_vertex[vi], id_to_vertex[vj]]
				tmp_column = ColumnIndependentSet(
					vertex_list=stable_set_list,
					value=1,
					associated_pricing_problem=self.pricing_problem,
					is_artificial=False,
					creator="Pair Pricing (QUBO QAIA)",
				)

				rc = self._calculate_reduced_cost(tmp_column)

				if not allow_zero_rc:
					if rc >= -1e-6:
						continue
				else:
					if rc > 1e-6:
						continue

				columns.append(tmp_column)

		return columns

	def get_solution(self):
		return self.solution
