from cg.column_independent_set import ColumnIndependentSet


class ColumnPool:
    """列池：用于存储已经生成的列，并避免重复列。

    为防止列生成过程中不断重复添加相同顶点集的列，维护一个
    "signature" 集合（按顶点 id 排序后的元组），如果新列的
    signature 已存在，则不再加入列池。
    """

    def __init__(self):
        self.columns = []
        # 记录每个列的顶点集合签名，用于去重
        self._signatures = set()

    def _column_signature(self, column: ColumnIndependentSet):
        """根据顶点 id 生成列的签名，用于判断是否重复。"""
        return tuple(sorted(v.id for v in column.vertex_list))

    def addColumn(self, column: ColumnIndependentSet) -> bool:
        """尝试向列池加入列。

        返回值:
            True  - 成功加入（是新列）
            False - 已存在等价列，未加入
        """
        sig = self._column_signature(column)
        if sig in self._signatures:
            # 已经存在等价列，跳过
            return False
        self._signatures.add(sig)
        self.columns.append(column)
        return True

    def removeColumn(self, column: ColumnIndependentSet):
        sig = self._column_signature(column)
        if sig in self._signatures:
            self._signatures.remove(sig)
        if column in self.columns:
            self.columns.remove(column)

    def copy(self):
        column_pool = ColumnPool()
        column_pool.columns = self.columns.copy()
        column_pool._signatures = self._signatures.copy()
        return column_pool
    

    
    
    
