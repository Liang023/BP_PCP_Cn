"""
辅助图类 - 用于分支定价算法中的列生成
"""
from typing import List, Dict, Optional
from model.Edge import Edge
from model.Vertex import Vertex
from model.graph import Graph



class AuxiliaryGraph:
    """
    辅助图类
    
    在分支定价算法中，辅助图用于定价问题的求解。
    它在原图的基础上添加了同分区内顶点间的边，确保每个分区最多选择一个顶点。
    支持两类关键操作：
    - same_color: 合并顶点，使其在模型中共享同一颜色/选择状态；
    - different_color: 在两顶点间添加边，禁止同时选择。
    """
    
    def __init__(self, 
                 graph: Graph, 
                 vertices_map: Dict[int, Vertex],
                 auxiliary_edges: Optional[List[Edge]] = None,
                 merged_vertices_map: Optional[Dict[Vertex, List[Vertex]]] = None):
        """
        初始化辅助图
        
        Args:
            graph: 原始图对象
            vertices_map: 顶点ID到顶点对象的映射
            auxiliary_edges: 辅助边列表，如果为None则自动生成
            merged_vertices_map: 合并顶点映射，用于分支操作
        """
        self.graph = graph

        if merged_vertices_map is None:
            self.merged_vertices_map = {}
        else:
            self.merged_vertices_map = merged_vertices_map
        
        self.vertices_map = vertices_map.copy()
        
        if auxiliary_edges is None:
            self.auxiliary_edges = graph.edges.copy()
            self._get_auxiliary_edges()
        else:
            self.auxiliary_edges = auxiliary_edges
        # 初始化权重字典，使用顶点ID作为键
        self.weight_v = {v.id: 0.0 for v in vertices_map.values()}

    def _get_auxiliary_edges(self):
        """生成辅助边。

        目前包含两类自动补充的冲突边：
        1) 同一分区（同一车辆）内部的候选点两两相连，保证每车最多选一个候选；
        2) 不同分区之间、时间区间有重叠的候选点两两相连，
           确保任意两辆在时间上冲突的车不能同时被选到同一颜色 / 同一充电桩。

        注意：原始 Graph.edges（来自 PCP 文件）已经写死的边会被优先保留，
        这里补充的只是在这些基础上“缺失”的冲突关系。
        """
        vertex_list = list(self.vertices_map.values())
        n = len(vertex_list)

        for i in range(n):
            for j in range(i + 1, n):
                vertex_i = vertex_list[i]
                vertex_j = vertex_list[j]

                part_i = getattr(vertex_i.associated_partition, "id", None)
                part_j = getattr(vertex_j.associated_partition, "id", None)
                if part_i is None or part_j is None:
                    continue

                # ------------------------------------------------------------------
                # 1) 同一分区内的候选：强制冲突（补全缺失的边）
                # ------------------------------------------------------------------
                if part_i == part_j:
                    aux_edge = Edge(vertex_i, vertex_j, conflict_type=1)
                    if not any(
                        (e.source == vertex_i and e.target == vertex_j)
                        or (e.source == vertex_j and e.target == vertex_i)
                        for e in self.auxiliary_edges
                    ):
                        self.auxiliary_edges.append(aux_edge)
                    continue

                # ------------------------------------------------------------------
                # 2) 不同分区之间时间重叠的候选：自动添加跨车冲突边
                # ------------------------------------------------------------------
                s_i, e_i = getattr(vertex_i, "start_time", 0.0), getattr(
                    vertex_i, "end_time", 0.0
                )
                s_j, e_j = getattr(vertex_j, "start_time", 0.0), getattr(
                    vertex_j, "end_time", 0.0
                )

                # 只有在两个区间都有“正长度”时才考虑时间冲突，
                # 以免对普通 PCP 实例（s=e=0）误判。
                if e_i <= s_i or e_j <= s_j:
                    continue

                # 时间区间 [s_i, e_i) 与 [s_j, e_j) 是否有交集：
                # max(s_i, s_j) < min(e_i, e_j) 表示真重叠
                latest_start = max(s_i, s_j)
                earliest_end = min(e_i, e_j)
                if latest_start >= earliest_end:
                    continue

                # 若当前图中还没有连接这两个顶点的边，则补一条 type=2 的冲突边
                if not any(
                    (e.source == vertex_i and e.target == vertex_j)
                    or (e.source == vertex_j and e.target == vertex_i)
                    for e in self.auxiliary_edges
                ):
                    aux_edge = Edge(vertex_i, vertex_j, conflict_type=2)
                    self.auxiliary_edges.append(aux_edge)
    
    def get_auxiliary_edges(self) -> List[Edge]:
        """
        获取辅助边列表
        
        Returns:
            辅助边列表
        """
        return self.auxiliary_edges
    
    def update_weightf(self, dual_pi, dual_lambda):
        for vertex in self.graph.vertices:
            part_id = vertex.associated_partition.id
            e_v = vertex.end_time
            pi_v = dual_pi.get(vertex.id, 0.0)
            lambda_p = dual_lambda.get(part_id, 0.0)
            c_v = pi_v * e_v - lambda_p
            self.weight_v[vertex.id] = -c_v

        # 合并顶点：权重等于其包含的原始顶点权重之和
        for vertex in self.merged_vertices_map.keys():
            self.weight_v[vertex.id] = sum(
                self.weight_v[merged_vertex.id]
                for merged_vertex in self.merged_vertices_map[vertex]
            )
    def remove_other_vertices_in_partition(self, vertex: Vertex):
        """
        移除同分区中的其他顶点
        
        当强制选择某个顶点时，需要移除同分区中的其他顶点，
        确保该分区只能使用这一个顶点的颜色。
        
        Args:
            vertex: 被保留的顶点
        """
        removed_vertices = []
        
        if vertex in self.merged_vertices_map.keys():
            # 如果是合并顶点，移除不在合并集合中的其他顶点
            for v in self.graph.partitions[vertex.associated_partition.id].vertex_list:
                if v not in self.merged_vertices_map[vertex]:
                    removed_vertices.append(v)
        else:
            # 普通顶点，移除同分区的其他所有顶点
            for v in self.graph.partitions[vertex.associated_partition.id].vertex_list:
                if v != vertex:
                    removed_vertices.append(v)
        
        # 批量移除顶点
        for v in removed_vertices:
            self.remove_vertex(v)
            
    def remove_vertex(self, vertex: Vertex):
        """
        从辅助图中移除指定顶点
        
        移除顶点及其相关的所有边和权重信息。
        若为合并顶点，则移除其包含的所有原始顶点及相关边。
        
        Args:
            vertex: 要移除的顶点
        """
        if vertex in self.merged_vertices_map.keys():
            # 移除合并顶点及其包含的所有顶点
            for v in self.merged_vertices_map[vertex]:
                if v.id in self.vertices_map:
                    del self.vertices_map[v.id]
                if v.id in self.weight_v:
                    del self.weight_v[v.id]
                self.auxiliary_edges = [
                    e for e in self.auxiliary_edges 
                    if e.source != v and e.target != v
                ]
            # 移除合并顶点本身
            del self.merged_vertices_map[vertex]
        else:
            # 移除普通顶点
            if vertex.id in self.vertices_map:
                del self.vertices_map[vertex.id]
            if vertex.id in self.weight_v:
                del self.weight_v[vertex.id]
            self.auxiliary_edges = [
                e for e in self.auxiliary_edges 
                if e.source != vertex and e.target != vertex
            ]
            # print(len(self.vertices_map), sorted(self.vertices_map.keys()))
    def same_color(self, vertex_v: Vertex, vertex_u: Vertex):
        """
        强制两个顶点使用相同颜色
        
        创建一个新的合并顶点来代表这两个顶点，并更新所有相关的边。
        新的合并顶点会记录其包含的原始顶点，供后续操作（如权重、移除）使用。
        
        Args:
            vertex_v: 第一个顶点
            vertex_u: 第二个顶点
        """
        # 创建新的合并顶点
        vertex_z = Vertex()
        # 将新顶点加入当前顶点映射与权重字典，避免后续定价模型中访问不到其权重
        self.vertices_map[vertex_z.id] = vertex_z
        self.weight_v[vertex_z.id] = 0.0
        
        # 更新所有边，将涉及到这两个顶点的边都指向新顶点
        for edge in self.auxiliary_edges:
            if edge.source == vertex_v or edge.source == vertex_u:
                edge.source = vertex_z
            if edge.target == vertex_v or edge.target == vertex_u:
                edge.target = vertex_z
        
        # 移除原来的两个顶点
        self.remove_vertex(vertex_v)
        self.remove_vertex(vertex_u)
        
        # 在合并映射中记录这个操作
        if vertex_z not in self.merged_vertices_map:
            self.merged_vertices_map[vertex_z] = []
        self.merged_vertices_map[vertex_z].extend([vertex_v, vertex_u])
        
    def different_color(self, vertex_v: Vertex, vertex_u: Vertex):
        """
        强制两个顶点使用不同颜色
        
        在两个顶点之间添加边，确保它们不能同时被选择。
        
        Args:
            vertex_v: 第一个顶点
            vertex_u: 第二个顶点
        """
        # 在两个顶点之间添加边
        new_edge = Edge(vertex_v, vertex_u)
        
        # 检查是否已存在该边
        edge_exists = any(
            (e.source == vertex_v and e.target == vertex_u) or 
            (e.source == vertex_u and e.target == vertex_v)
            for e in self.auxiliary_edges
        )
        
        if not edge_exists:
            self.auxiliary_edges.append(new_edge)
    
    def copy(self):
        return AuxiliaryGraph(
            graph=self.graph,
            vertices_map=self.vertices_map.copy(),
            auxiliary_edges=self.auxiliary_edges.copy(),
            merged_vertices_map=self.merged_vertices_map.copy()
        )