import json
import os


def intervals_conflict(a, b):
    # a, b: dict with 'start', 'end'
    return not (a["end"] <= b["start"] or b["end"] <= a["start"])


def ev_json_to_pcp(ev_json_path: str, pcp_path: str):
    with open(ev_json_path, "r", encoding="utf-8") as f:
        data = json.load(f)

    vehicles = data["vehicles"]
    num_partitions = data["num_vehicles"]
    num_chargers = data["num_chargers"]

    # 为每个 candidate 分配一个全局顶点ID
    vertex_partition = []  # Q[v]
    vertex_info = []  # (vehicle_id, candidate_dict)
    vertex_end = []   # e_v: 每个顶点的最晚完成时间
    vertex_start = [] # s_v: 每个顶点的开始时间
    vid = 0
    for v in vehicles:
        vid_vehicle = v["id"]
        for cand in v["candidates"]:
            vertex_partition.append(vid_vehicle)
            vertex_info.append((vid_vehicle, cand))
            vertex_start.append(cand["start"])  # 开始时间
            vertex_end.append(cand["end"])      # 这里读入 e_v
            vid += 1

    num_vertices = len(vertex_partition)

    # 构造冲突边：
    #   - 同一车辆之间的候选节点：冲突边类型 1（无论时间区间是否重叠，都视为互斥备选方案）
    #   - 不同车辆之间且时间区间冲突的候选节点：冲突边类型 2
    #
    # PCP 文件中边的格式扩展为: i j type
    # 其中 type=1 表示同车冲突，type=2 表示异车冲突。
    edges = []  # (i, j, conflict_type)
    for i in range(num_vertices):
        vi, candi = vertex_info[i]
        for j in range(i + 1, num_vertices):
            vj, candj = vertex_info[j]

            if vi == vj:
                # 同一车辆的不同候选必然视为互斥方案，标记为类型 1
                edges.append((i, j, 1))
            else:
                # 不同车辆之间，仅在时间区间冲突时连边，标记为类型 2
                if intervals_conflict(candi, candj):
                    edges.append((i, j, 2))

    num_edges = len(edges)

    # 写 .pcp 文件（老格式保持不变）
    with open(pcp_path, "w", encoding="utf-8") as f:
        # 头行: |V| |E| |Q|
        f.write(f"{num_vertices} {num_edges} {num_partitions}\n")
        # 顶点分区 Q[v]
        for q in vertex_partition:
            f.write(f"{q}\n")
        # 边: i j type
        for i, j, edge_type in edges:
            f.write(f"{i} {j} {edge_type}\n")

    # 额外写一个 meta JSON，保存每个顶点的 e_v 等信息
    meta_path = os.path.splitext(pcp_path)[0] + "_meta.json"
    meta = {
        "num_vertices": num_vertices,
        "num_edges": num_edges,
        "num_partitions": num_partitions,
        "num_chargers": num_chargers,
        "vertex_start": vertex_start,  # 按顶点ID顺序的 s_v 列表
        "vertex_end": vertex_end,      # 按顶点ID顺序的 e_v 列表
        "vertex_partition": vertex_partition,  # 再存一份便于对照
    }
    with open(meta_path, "w", encoding="utf-8") as f:
        json.dump(meta, f, indent=2, ensure_ascii=False)
    print(f"写出 PCP: {pcp_path}")
    print(f"写出 e_v 信息: {meta_path}")


def batch_ev_json_to_pcp():
    """批量将 data/ev_scheduling 下的 ev_*.json 转成 pcp_instances/*.pcp。"""

    base_dir = os.path.dirname(os.path.abspath(__file__))
    ev_dir = os.path.join(base_dir, "ev_scheduling")
    pcp_dir = os.path.join(base_dir, "pcp_instances")
    os.makedirs(pcp_dir, exist_ok=True)

    for name in sorted(os.listdir(ev_dir)):
        if not (name.startswith("ev_") and name.endswith(".json")):
            continue
        ev_path = os.path.join(ev_dir, name)
        base_name = os.path.splitext(name)[0]
        pcp_path = os.path.join(pcp_dir, base_name + ".pcp")

        print(f"转换 {ev_path} -> {pcp_path}")
        ev_json_to_pcp(ev_path, pcp_path)

if __name__ == "__main__":
    batch_ev_json_to_pcp()
    