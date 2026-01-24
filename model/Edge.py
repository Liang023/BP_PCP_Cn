class Edge:
    def __init__(self, source, target, conflict_type: int = 0, weight: float = 1.0):
        # 顶点
        self.source = source
        self.target = target
        # 冲突类型（可选）：
        #   0 - 未指定/默认
        #   1 - 同一车辆之间候选节点的冲突
        #   2 - 不同车辆之间候选节点的冲突
        self.conflict_type = conflict_type
        # 保留 weight 字段，避免 __str__ / __repr__ 访问未定义属性
        self.weight = weight

    def __eq__(self, other):
        if not isinstance(other, Edge):
            return False
        return ((self.source == other.source and self.target == other.target) or
                (self.source == other.target and self.target == other.source))
    
    def __hash__(self):
        # Use a tuple of sorted vertex ids to ensure same hash regardless of order
        return hash(tuple(sorted([self.source.id, self.target.id])))
    
    def __str__(self):
        return (
            f"Edge({self.source.id} -> {self.target.id}, "
            f"type={self.conflict_type}, weight={self.weight})"
        )
    
    def __repr__(self):
        return (
            f"Edge({self.source.id} -> {self.target.id}, "
            f"type={self.conflict_type}, weight={self.weight})"
        )