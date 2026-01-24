import sys
import os
import time
import datetime
from contextlib import redirect_stdout, redirect_stderr

# 添加项目根目录到Python路径
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

# 使用 Tanxin 版本的分支定价入口
from bpc.branch_and_price_qaia import BranchAndPrice
from pcp_reader import PCPReader

# 通过这里的名称选择 QUBO 求解器（基于 qaia）：
#   - "SimCIM"（默认）、"CAC"、"CFC","LQA","NMFA","ASB""BSB","DSB","TSB","USB","LSB","SFC",/"BSB","DSB","NMFA"


QUBO_SOLVER_NAME = "SimCIM"  


def run_branch_and_price(pcp_path: str, time_limit: int = 60):
    """对给定 PCP 实例运行 Tanxin 版本的分支定价，并返回结果字典。"""
    reader = PCPReader()
    print(f"正在读取PCP文件: {pcp_path}")
    graph = reader.read_pcp_file(pcp_path)

    for v in graph.vertices[:5]:
        print(v.id, v.associated_partition.id, v.end_time)

    print(f"成功读取图: {len(graph.vertices)}顶点, {len(graph.edges)}边, {len(graph.partitions)}分区")

    bp = BranchAndPrice(graph, time_limit=time_limit)
    result = bp.solve()
    return result

if __name__ == "__main__":
    # 项目根目录
    project_root = os.path.dirname(os.path.dirname(os.path.abspath(__file__))) 

    # 使用当前 QUBO 求解方法名作为结果子目录名
    solver_name_for_path = QUBO_SOLVER_NAME if QUBO_SOLVER_NAME else "SimCIM"
    result_dir = os.path.join(project_root, "result", solver_name_for_path)
    os.makedirs(result_dir, exist_ok=True)

    # 在这里手动调整 V 的大小，例如 20、40、60 等
    V_SIZE = 100
    Charger_NUM = 10  
    SEEDS = [1,2,3]  
    TIME_LIMIT = 3600 
    candidate = 10
 
    # 根据上面的 QUBO_SOLVER_NAME 设置环境变量，供 ExactPricingSolver 读取
    if QUBO_SOLVER_NAME:
        os.environ["BPC_QAIA_ALGO"] = QUBO_SOLVER_NAME
    else:
        os.environ.pop("BPC_QAIA_ALGO", None)

    for seed in SEEDS:
        instance_name = f"ev_V{V_SIZE}_C{Charger_NUM}_T24_dur3_vpc{candidate}_s{seed}.pcp"
        pcp_path = os.path.join(project_root, "data", "pcp_instances", instance_name)

        timestamp = datetime.datetime.now().strftime("%Y%m%d_%H%M%S")
        # 日志文件名中也包含求解方法名，便于区分
        log_path = os.path.join(
            result_dir,
            f"bp_run_{solver_name_for_path}_V{V_SIZE}_s{seed}_{timestamp}.log",
        )

        # 将标准输出和错误输出重定向到日志文件，并统计单个算例运行时间
        with open(log_path, "w", encoding="utf-8") as log_file, \
                redirect_stdout(log_file), \
                redirect_stderr(log_file):

            print(f"日志文件路径: {log_path}")
            print(f"正在求解 Tanxin 实例: {instance_name}")

            start_time = time.time()
            try:
                result = run_branch_and_price(pcp_path, time_limit=TIME_LIMIT)
                status = result.get("status", "unknown")
                obj = result.get("objective_value", None)
                print(f"实例 {instance_name} 求解状态: {status}, 目标值: {obj}")

                # 与 Gurobi 通路一致的性能指标统计
                stats = result.get("statistics", {})
                print("\n=== 性能指标统计 ===")
                if stats:
                    print(f"Total Runtime T_total (s): {stats.get('total_solve_time', 0.0):.4f}")
                    print(f"Solver Time T_solver (s): {stats.get('solver_time', 0.0):.4f}")
                    print(f"RMP Time T_RMP (s): {stats.get('master_solve_time', 0.0):.4f}")
                    print(f"Pricing Time T_pricing (s): {stats.get('pricing_solve_time', 0.0):.4f}")
                    print(f"Pricing Calls N_p: {stats.get('pricing_calls', 'N/A')}")
                    print(f"Generated Columns N_c: {stats.get('generated_columns', 'N/A')}")
                    print(f"B&P Nodes N_n (processed): {stats.get('nodes_processed', 'N/A')}")
                else:
                    print("统计信息不可用")
            except Exception as e:
                print(f"实例 {instance_name} 求解过程中出现错误: {e}")
            end_time = time.time()

            elapsed = end_time - start_time
            print(f"实例 {instance_name} 总运行时间: {elapsed:.2f} 秒")
