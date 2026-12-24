# -*- coding:utf-8 -*-
"""指针网络PointerNetwork，生成路径初始解，样本不足自动回退贪心"""
import os
import random
import numpy as np
import torch
import torch.nn as nn
import torch.optim as optim
from torch.utils.data import Dataset, DataLoader
from config import *

device = torch.device("cuda" if torch.cuda.is_available() else "cpu")


def make_point_feature(p):
    """统一的点位特征归一化：坐标以场站为中心、0.05度（约5km）为尺度，桶数缩放到O(1)，训练/推理共用"""
    return [
        (p.lng - DEPOT_LNG) / 0.05,
        (p.lat - DEPOT_LAT) / 0.05,
        float(p.buckets) / 10.0,
        1.0,
    ]


class PointEmbedding(nn.Module):
    def __init__(self, in_dim=4, emb_dim=POINTER_EMB_DIM):
        super().__init__()
        self.mlp = nn.Sequential(
            nn.Linear(in_dim, emb_dim),
            nn.ReLU(),
            nn.Linear(emb_dim, emb_dim)
        )

    def forward(self, x):
        return self.mlp(x)


class PointerDecoder(nn.Module):
    def __init__(self, emb_dim):
        super().__init__()
        self.W1 = nn.Linear(emb_dim, emb_dim)
        self.W2 = nn.Linear(emb_dim, emb_dim)
        self.v = nn.Linear(emb_dim, 1)

    def forward(self, enc_out, dec_hidden, mask):
        # enc_out (B,N,D), dec_hidden (B,1,D)
        e1 = self.W1(enc_out)
        e2 = self.W2(dec_hidden).unsqueeze(1)
        u = torch.tanh(e1 + e2)
        score = self.v(u).squeeze(-1)
        score = score.masked_fill(mask, -1e9)  # 非inplace，避免反向传播版本冲突
        logp = torch.log_softmax(score, dim=-1)
        return logp, score


class PointerNet(nn.Module):
    def __init__(self, point_feat_dim=4):
        super().__init__()
        self.embedding = PointEmbedding(point_feat_dim, POINTER_EMB_DIM)
        self.lstm = nn.LSTM(POINTER_EMB_DIM, POINTER_HIDDEN_DIM, batch_first=True)
        self.decoder = PointerDecoder(POINTER_HIDDEN_DIM)

    def forward(self, point_feats, target_idx=None):
        """
        point_feats: (B,N,4)，训练时样本已按历史访问顺序排列；推理时顺序任意
        target_idx: (B,N) 目标访问点索引，训练时必传（监督信号）；推理时None走贪心解码
        返回 (选中索引序列(B,N), 每步对目标/选中点的对数概率之和(B,))
        """
        B, N, _ = point_feats.shape
        emb = self.embedding(point_feats)
        enc_out, (h0, c0) = self.lstm(emb)
        dec_hidden = h0[-1]
        mask = torch.zeros((B, N), dtype=torch.bool, device=device)
        selected = []
        log_probs_list = []
        # 起始 decoder 输入用零向量
        inp_emb = torch.zeros(B, 1, emb.size(-1), device=device)
        for t in range(N):
            logp, _ = self.decoder(enc_out, dec_hidden, mask)
            if target_idx is not None:
                step_tgt = target_idx[:, t]              # teacher forcing：真实下一个点
            else:
                step_tgt = torch.argmax(logp, dim=-1)    # 贪心解码
            selected.append(step_tgt)
            step_logp = torch.gather(logp, dim=-1, index=step_tgt.unsqueeze(-1)).squeeze(-1)
            log_probs_list.append(step_logp)
            # 非inplace更新已选点mask
            mask = mask.scatter(1, step_tgt.unsqueeze(1), True)
            # 用当前点的embedding推进LSTM
            inp_emb = torch.gather(emb, 1, step_tgt.view(B, 1, 1).expand(-1, -1, emb.size(-1)))
            _, (h0, c0) = self.lstm(inp_emb, (h0, c0))
            dec_hidden = h0[-1]
        sel_seq = torch.stack(selected, dim=-1)
        logp_total = torch.stack(log_probs_list, dim=-1).sum(-1)
        return sel_seq, logp_total


class SimpleVRPDataset(Dataset):
    def __init__(self, samples, point_dict):
        self.samples = samples
        self.point_dict = point_dict

    def __len__(self):
        return len(self.samples)

    def __getitem__(self, idx):
        s = self.samples[idx]
        name_seq = s["point_name_seq"]
        feats = []
        for name in name_seq:
            p = self.point_dict.get(name)
            if p is None:
                feats.append([0, 0, 0, 0])
                continue
            feats.append(make_point_feature(p))
        return np.array(feats, dtype=np.float32)


class DLSolverWrapper:
    def __init__(self):
        self.model = PointerNet().to(device)
        self.model_path = os.path.join(MODEL_DIR, "pointer_net.pt")
        self.sample_count = 0
        self.enough_data = False
        self.loaded = False  # 模型是否已成功加载，避免每个轮次重复读盘

    def ensure_loaded(self):
        """加载模型一次并缓存结果；模型文件不存在返回False，上层回退最近邻"""
        if not self.loaded:
            self.loaded = self.load_model()
        return self.loaded

    def check_sample(self, total_sample):
        self.sample_count = total_sample
        self.enough_data = total_sample >= MIN_TRAIN_SAMPLE
        return self.enough_data

    def train(self, train_samples, point_name_to_obj):
        # 底库未收录的历史点位直接从样本内剔除（与推理口径一致：推理只对底库点排序），
        # 保留剩余点的真实相对顺序；剔除后仍有>=10点的轮次才作为训练样本
        cleaned_samples = []
        removed_total = 0
        for s in train_samples:
            kept = [n for n in s["point_name_seq"] if n in point_name_to_obj]
            removed_total += len(s["point_name_seq"]) - len(kept)
            if len(kept) >= 10:
                cleaned_samples.append({"point_name_seq": kept})
        print(f"剔除未收录点 {removed_total} 个，保留有效轮次样本: "
              f"{len(cleaned_samples)}/{len(train_samples)}")
        train_samples = cleaned_samples
        if not self.check_sample(len(train_samples)):
            print(f"样本量{len(train_samples)} < {MIN_TRAIN_SAMPLE}，跳过训练，使用贪心初始解")
            return False
        ds = SimpleVRPDataset(train_samples, point_name_to_obj)
        # 按序列长度分桶：同一batch内样本等长，default_collate可直接stack，避免变长报错
        length_buckets = {}
        for i, s in enumerate(train_samples):
            length_buckets.setdefault(len(s["point_name_seq"]), []).append(i)
        batch_sampler = []
        for indices in length_buckets.values():
            for k in range(0, len(indices), 8):
                batch_sampler.append(indices[k:k + 8])
        random.shuffle(batch_sampler)
        dl = DataLoader(ds, batch_sampler=batch_sampler)
        opt = optim.Adam(self.model.parameters(), lr=LEARNING_RATE)
        self.model.train()
        for ep in range(TRAIN_EPOCHS):
            total_loss = 0.0
            for batch_feat in dl:
                batch_feat = batch_feat.to(device)
                B, N, _ = batch_feat.shape
                # 样本点按历史顺序排列，监督目标就是恒等排列 0,1,...,N-1
                target_idx = torch.arange(N, device=device).unsqueeze(0).repeat(B, 1)
                pred_seq, log_prob = self.model(batch_feat, target_idx)
                loss = -torch.mean(log_prob)
                opt.zero_grad()
                loss.backward()
                opt.step()
                total_loss += loss.item()
            avg_loss = total_loss / len(dl)
            if (ep+1) %10 ==0:
                print(f"epoch {ep+1} | loss:{avg_loss:.4f}")
        torch.save(self.model.state_dict(), self.model_path)
        print(f"模型已保存 {self.model_path}")
        return True

    def load_model(self):
        if os.path.exists(self.model_path):
            self.model.load_state_dict(torch.load(self.model_path, map_location=device))
            self.model.eval()
            return True
        return False

    def infer_round_order(self, point_list):
        """对单个街道/轮次的短序列推理访问顺序；模型不可用返回None，上层回退最近邻"""
        if not point_list or not self.ensure_loaded():
            return None
        feat_arr = [make_point_feature(p) for p in point_list]
        feat_tensor = torch.from_numpy(np.array([feat_arr], dtype=np.float32)).to(device)
        with torch.no_grad():
            seq_idx, _ = self.model(feat_tensor)  # target_idx=None，内部贪心解码
        idx_list = seq_idx[0].cpu().numpy().tolist()
        return [point_list[i] for i in idx_list]

    def infer_initial_order(self, point_list):
        """兼容旧接口，等价于单轮推理"""
        return self.infer_round_order(point_list)


def greedy_nearest_initial(point_list, depot_lng, depot_lat, dist_matrix):
    """贪心最近邻，兜底初始解"""
    total_n = len(point_list)
    used = [False]*total_n
    current_idx = 0
    order = []
    for _ in range(total_n):
        min_d = float("inf")
        next_i = -1
        for j in range(total_n):
            if not used[j]:
                d = dist_matrix[current_idx+1][j+1]
                if d < min_d:
                    min_d = d
                    next_i = j
        if next_i == -1:
            break
        used[next_i] = True
        order.append(point_list[next_i])
        current_idx = next_i
    return order
