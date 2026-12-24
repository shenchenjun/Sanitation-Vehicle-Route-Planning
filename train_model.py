# -*- coding:utf-8 -*-
"""独立训练脚本：用三个月历史轮次训练指针网络，输出 models/pointer_net.pt"""
from data_loader import DataLoader, normalize_name
from deep_learning_solver import DLSolverWrapper


def build_shift(shift):
    """加载单个班次，返回(轮次训练样本, 标准化名称->点位对象)"""
    loader = DataLoader(shift)
    points, _ = loader.load_points()
    name2obj = {normalize_name(p.name): p for p in points}

    full_seqs = loader.load_history_sequences()
    round_seqs = loader.split_sequences_by_round(full_seqs)

    samples = []
    for seq in round_seqs:
        name_seq = [p["name"] for p in seq]  # name 已在 load_history_sequences 中标准化
        if name_seq:
            samples.append({"point_name_seq": name_seq})
    return samples, name2obj


def run_train():
    print("===== 加载早班数据 =====")
    m_samples, m_name2obj = build_shift("morning")
    print("===== 加载晚班数据 =====")
    e_samples, e_name2obj = build_shift("evening")

    all_samples = m_samples + e_samples
    all_name2obj = {**m_name2obj, **e_name2obj}
    print(f"\n总训练轮次样本: {len(all_samples)}（早{len(m_samples)} + 晚{len(e_samples)}），"
          f"名称字典: {len(all_name2obj)}")

    solver = DLSolverWrapper()
    ok = solver.train(all_samples, all_name2obj)
    if ok:
        print("训练完成，模型已保存到 models/pointer_net.pt")
    else:
        print("训练未完成（样本不足）")


if __name__ == "__main__":
    run_train()
