import json
import random
from pathlib import Path
from typing import List, Dict, Union, Optional


def generate_ev_instance(
    time_horizon: int,
    duration: int,
    num_vehicles: int,
    num_chargers: int,
    min_candidates_per_vehicle: int = 1,
    max_candidates_per_vehicle: int = 3,
    seed: int = 42,
) -> Dict:
    """生成一个与 ev_V8_C1_T24.json 同结构的 EV 调度算例。

    参数:
        time_horizon: 总时间长度，例如 24。
        duration: 每辆车的充电时长（统一），例如 3。
        num_vehicles: 车辆数量。
        num_chargers: 充电桩数量（这里只写入 JSON，不在这里构造冲突约束）。
        min_candidates_per_vehicle: 每辆车最少候选区间数。
        max_candidates_per_vehicle: 每辆车最多候选区间数。
        seed: 随机数种子，方便复现实验。

    返回:
        一个可以直接 json.dump 的字典，结构与示例文件一致。
    """

    if seed is not None:
        random.seed(seed)

    assert 0 < duration <= time_horizon, "duration 必须在 (0, time_horizon] 内"
    assert 1 <= min_candidates_per_vehicle <= max_candidates_per_vehicle

    vehicles: List[Dict] = []

    for vid in range(num_vehicles):
        num_cand = random.randint(min_candidates_per_vehicle, max_candidates_per_vehicle)
        candidates = []
        used_starts = set()

        for cid in range(num_cand):
            # 随机选择一个合法的 start，使得 end = start + duration 不超过 time_horizon
            start = random.randint(0, time_horizon - duration)
            # 可选：避免同一辆车内部完全重复的起始时间
            while start in used_starts and len(used_starts) < (time_horizon - duration + 1):
                start = random.randint(0, time_horizon - duration)
            used_starts.add(start)

            end = start + duration
            candidates.append({
                "candidate_id": cid,
                "start": start,
                "end": end,
            })

        vehicles.append({
            "id": vid,
            "duration": duration,
            "candidates": candidates,
        })

    instance = {
        "time_horizon": time_horizon,
        "duration": duration,
        "num_vehicles": num_vehicles,
        "num_chargers": num_chargers,
        "vehicles": vehicles,
    }

    return instance


def save_ev_instance(
    output_path: Union[str, Path],
    time_horizon: int,
    duration: int,
    num_vehicles: int,
    num_chargers: int,
    min_candidates_per_vehicle: int = 1,
    max_candidates_per_vehicle: int = 3,
    seed: Optional[int] = None,
) -> None:
    """生成实例并保存到 JSON 文件。"""
    instance = generate_ev_instance(
        time_horizon=time_horizon,
        duration=duration,
        num_vehicles=num_vehicles,
        num_chargers=num_chargers,
        min_candidates_per_vehicle=min_candidates_per_vehicle,
        max_candidates_per_vehicle=max_candidates_per_vehicle,
        seed=seed,
    )

    output_path = Path(output_path)
    output_path.parent.mkdir(parents=True, exist_ok=True)

    with output_path.open("w", encoding="utf-8") as f:
        json.dump(instance, f, ensure_ascii=False, indent=2)

    print(f"已写出 EV 实例到: {output_path}")


def generate_batch_ev_instances(
    output_dir: Union[str, Path],
    time_horizon: int,
    duration: int,
    num_chargers: int,
    target_total_candidates_list: List[int],
    candidates_per_vehicle: int,
    seeds_per_scale: int = 5,
) -> None:
    """按给定的目标候选区间总数列表，批量生成 EV 调度算例。

    说明:
        - 在 pcp 图模型中，点数 num_vertices 对应的是 "所有车辆候选区间的总数"。
        - 这里通过指定每辆车的候选区间数 candidates_per_vehicle，
          令 num_vehicles = target_total_candidates / candidates_per_vehicle，
          从而得到类似 random_instances 中 n20, n40, n60, n120 等规模。

    参数:
        output_dir: 输出目录。
        time_horizon: 时间长度 T（如 24）。
        duration: 充电时长（如 3）。
        num_chargers: 充电桩数量（此处只写入 JSON）。
        target_total_candidates_list: 目标候选区间总数列表，如 [20, 40, 60, 70, 80, 90, 100, 120]。
        candidates_per_vehicle: 每辆车的候选区间数（固定为同一个值，方便控制规模）。
        seeds_per_scale: 每个规模要生成多少个不同随机算例（类似 s1..s5）。
    """

    output_dir = Path(output_dir)
    output_dir.mkdir(parents=True, exist_ok=True)

    for total_candidates in target_total_candidates_list:
        assert (
            total_candidates % candidates_per_vehicle == 0
        ), f"total_candidates={total_candidates} 不能被 candidates_per_vehicle={candidates_per_vehicle} 整除"

        num_vehicles = total_candidates // candidates_per_vehicle

        for s in range(1, seeds_per_scale + 1):
            file_name = (
                f"ev_V{total_candidates}_C{num_chargers}_T{time_horizon}_"
                f"dur{duration}_vpc{candidates_per_vehicle}_s{s}.json"
            )
            output_path = output_dir / file_name

            save_ev_instance(
                output_path=output_path,
                time_horizon=time_horizon,
                duration=duration,
                num_vehicles=num_vehicles,
                num_chargers=num_chargers,
                min_candidates_per_vehicle=candidates_per_vehicle,
                max_candidates_per_vehicle=candidates_per_vehicle,
                seed=s,
            )

if __name__ == "__main__":
    # 先批量生成 EV 实例
    generate_batch_ev_instances(
        output_dir=Path(__file__).parent / "ev_scheduling1",
        time_horizon=24,
        duration=3,
        num_chargers=10,
        target_total_candidates_list=[100],
        candidates_per_vehicle=10,
        seeds_per_scale=1,
    )