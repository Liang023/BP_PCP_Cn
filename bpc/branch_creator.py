from typing import Tuple, Dict
from cg.column_pool import ColumnPool
from bpc.branching.branching_decision import BranchingDecision
from bpc.branching.imposed_vertex import ImposedVertex
from bpc.branching.forbid_vertex import ForbidVertex
from model.Vertex import Vertex
from model.a_graph import AuxiliaryGraph
from bpc.branching.same_color import SameColor
from bpc.branching.different_color import DifferentColor

class BranchCreator:
    """分支创建器：根据当前解与图状态生成分支规则。

    规则1：在一个分区中若选择了多个顶点，选取该分区贡献值最大的顶点，
          创建“强制该顶点/禁止该顶点”的二叉分支。
    规则2：在不同分区的两顶点之间，若共同出现的分数值为非整数，
          对这两顶点创建“同色/异色”的二叉分支。
    """

    def __init__(self, solution: Dict[int, float], column_pool: ColumnPool, a_graph: AuxiliaryGraph):
        self.solution = solution
        self.column_pool = column_pool
        self.checked_vertex=None
        self.a_graph=a_graph

    def create_branch(self)->Tuple[BranchingDecision,BranchingDecision]:
        """根据规则依次尝试生成分支决策。"""
        if self.check_branch_rule1():
            return self.create_branch_rule1(self.checked_vertex)
        elif self.check_branch_rule2():
            return self.create_branch_rule2()
        else:
            return None
    
    def check_branch_rule1(self)->bool:
        """规则1检测：某分区被部分选中多个顶点时进行分支。

        计算每个分区当前被“上色”的顶点集合及其分数贡献，若某分区
        含多个顶点被选中，则选择贡献最大的顶点作为分支对象。
        """
        # 统计每个顶点在当前解中的“选择权重”，以及每个分区被选中的顶点集合
        verteices_value: Dict[Vertex, float] = {}
        vetices_num_colored_for_each_partition: Dict[object, list] = {}

        for column, value in self.solution.items():
            if value <= 0:
                continue
            # solution 的键是列对象，列中保存了顶点列表
            for vertex in column.vertex_list:
                # 有些辅助顶点可能还没有分区信息，直接跳过
                if vertex.associated_partition is None:
                    continue

                partition = vertex.associated_partition
                if partition not in vetices_num_colored_for_each_partition:
                    vetices_num_colored_for_each_partition[partition] = []
                if vertex not in vetices_num_colored_for_each_partition[partition]:
                    vetices_num_colored_for_each_partition[partition].append(vertex)

                if vertex not in verteices_value:
                    verteices_value[vertex] = 0.0
                verteices_value[vertex] += value

        # 若当前解中没有任何带分区信息的被选顶点，则无法按规则1分支
        if not vetices_num_colored_for_each_partition:
            return False

        # 找到当前被选顶点数量最多的分区
        max_num_colored_partition = max(
            vetices_num_colored_for_each_partition.items(),
            key=lambda x: len(x[1]),
        )

        # 该分区若被选中的顶点数不超过 1，则不触发规则1
        if len(max_num_colored_partition[1]) <= 1:
            return False

        # 在该分区内选择“贡献值”最大的顶点作为分支对象
        max_value = -1.0
        best_vertex: Vertex | None = None
        candidate_vertices = set(max_num_colored_partition[1])

        for vertex, value in verteices_value.items():
            if vertex not in candidate_vertices:
                continue
            if value > max_value:
                max_value = value
                best_vertex = vertex

        if best_vertex is None:
            return False

        self.checked_vertex = best_vertex
        return True

    
    def create_branch_rule1(self,checked_vertex:Vertex)->Tuple[BranchingDecision,BranchingDecision]:
        """创建规则1的二叉分支：强制该顶点 / 禁止该顶点。"""
        return ImposedVertex(checked_vertex),ForbidVertex(checked_vertex)
    
    def check_branch_rule2(self)->bool:
        """规则2检测：跨分区两顶点的联合选择值为非整数时分支。"""
        max_fraction=0
        for vertex_v in self.a_graph.vertices_map.values():
            for vertex_u in self.a_graph.vertices_map.values():
                # 有些顶点（例如辅助图中的合并顶点）可能还没有设置所属分区，需跳过
                if vertex_v.associated_partition is None or vertex_u.associated_partition is None:
                    continue
                if vertex_v.associated_partition.id == vertex_u.associated_partition.id:
                    continue
                gamma=0
                for column in self.solution.keys():
                    if vertex_v in column.vertex_list and vertex_u in column.vertex_list:
                        gamma+=self.solution[column]
                if gamma != int(gamma) and gamma>max_fraction:  # Check if gamma is fractional
                    max_fraction=gamma
                    checked_vertex_v=vertex_v
                    checked_vertex_u=vertex_u
        if max_fraction>0:
            self.checked_vertex_v=checked_vertex_v
            self.checked_vertex_u=checked_vertex_u
            return True        
        return False
    
    def create_branch_rule2(self)->Tuple[BranchingDecision,BranchingDecision]:
        """创建规则2的二叉分支：同色 / 异色。"""
        # SameColor / DifferentColor 的构造函数只需要传入顶点对，
        # 辅助图由之后的 a_graph_update 提供。
        return (
            SameColor((self.checked_vertex_v, self.checked_vertex_u)),
            DifferentColor((self.checked_vertex_v, self.checked_vertex_u)),
        )