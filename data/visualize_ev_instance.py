import json
from pathlib import Path

import matplotlib.pyplot as plt


def visualize_ev_instance(json_path: str, output_dir: Path) -> None:
    """读取单个 EV 实例 JSON，并画出所有候选区间的时间条形图，保存为 PNG。"""
    json_path = Path(json_path)
    with json_path.open("r", encoding="utf-8") as f:
        data = json.load(f)

    time_horizon = data["time_horizon"]
    vehicles = data["vehicles"]

    fig, ax = plt.subplots(
        figsize=(10, 0.6 * sum(len(v["candidates"]) for v in vehicles) + 1)
    )

    y_labels = []
    y_positions = []
    y = 0

    for v in vehicles:
        vid = v["id"]
        for cand in v["candidates"]:
            start = cand["start"]
            end = cand["end"]
            cid = cand["candidate_id"]

            # 横坐标：时间 start→end，纵坐标：当前 y 行
            ax.broken_barh([(start, end - start)], (y - 0.4, 0.8), facecolors="tab:blue")
            ax.text(
                (start + end) / 2,
                y,
                f"v{vid}-c{cid}",
                ha="center",
                va="center",
                color="white",
                fontsize=8,
            )

            y_labels.append(f"v{vid}-c{cid}")
            y_positions.append(y)
            y += 1

    # 更细的时间刻度：主刻度 1 小时，次刻度 0.5 小时
    ax.set_xlim(0, time_horizon)
    ax.set_xlabel("time")
    ax.set_yticks(y_positions)
    ax.set_yticklabels(y_labels)

    # 横纵轴虚线网格
    ax.grid(True, axis="x", linestyle="--", alpha=0.5)
    ax.grid(True, axis="y", linestyle="--", alpha=0.3)

    # 设置更密集的 x 轴刻度
    ax.set_xticks(range(0, time_horizon + 1))

    ax.set_title(json_path.name)

    plt.tight_layout()

    output_dir.mkdir(parents=True, exist_ok=True)
    out_path = output_dir / f"{json_path.stem}.png"
    fig.savefig(out_path, dpi=150, bbox_inches="tight")
    plt.close(fig)


def visualize_all_ev_instances() -> None:
    """遍历 data/ev_scheduling 下所有 ev_*.json，批量生成时间轴可视化图。"""
    base_dir = Path(__file__).parent
    ev_dir = base_dir / "ev_scheduling"
    output_dir = base_dir / "ev_scheduling_plots"

    if not ev_dir.exists():
        print(f"ev_scheduling 目录不存在: {ev_dir}")
        return

    json_files = sorted(ev_dir.glob("ev_*.json"))
    if not json_files:
        print(f"在 {ev_dir} 下没有找到 ev_*.json 文件")
        return

    for json_path in json_files:
        print(f"可视化 {json_path.name} ...")
        visualize_ev_instance(str(json_path), output_dir)
    print(f"全部完成，图片已保存到: {output_dir}")


if __name__ == "__main__":
    visualize_all_ev_instances()