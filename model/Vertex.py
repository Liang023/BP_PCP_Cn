from model.Partition import Partition


class Vertex:
    # 类级别的计数器，用于生成唯一的顶点ID
    _next_vertex_id = 0

    def __init__(self):
        # 顶点ID（与 PCP 文件中的顶点编号一一对应）
        self.id = Vertex._next_vertex_id
        Vertex._next_vertex_id += 1

        # 所属分区（车辆），由 PCPReader 设置
        self.associated_partition: Partition | None = None

        # 该顶点对应候选区间的“开始时间 s_v”
        self.start_time: float = 0.0

        # 该顶点对应候选区间的“最晚完成时间 e_v”
        # 对于普通 PCP 随机实例，若没有 meta 文件，则保持默认 0.0
        self.end_time: float = 0.0

    def set_associated_partition(self, partition: Partition):
        self.associated_partition = partition

    def __eq__(self, other):
        if not isinstance(other, Vertex):
            return False
        return self.id == other.id

    def __hash__(self):
        return hash(self.id)

    def __str__(self):
        return f"Vertex(id={self.id})"

    def __repr__(self):
        return f"Vertex(id={self.id})"

