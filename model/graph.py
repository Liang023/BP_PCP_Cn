from typing import List
from model.Edge import Edge
from model.Vertex import Vertex
from model.Partition import Partition


class Graph:
    def __init__(
        self,
        edges: List[Edge],
        vertices: List[Vertex],
        partitions: List[Partition],
        num_chargers: int = 1,
    ):
        self.edges = edges
        self.vertices = vertices
        self.partitions = partitions
        self.vertex_map = {v.id: v for v in vertices}
        # 充电桩数量（从 EV JSON / meta 中传入），默认为 1
        self.num_chargers = num_chargers




