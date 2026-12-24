# -*- coding: utf-8 -*-
"""
数据加载模块
- 按班次加载点位底库和历史路单
- 解析备注字段特殊要求
- 过滤无效点位（无坐标等，不过滤桶数为0）
- 历史运营数据预处理（深度学习训练用）
"""
import pandas as pd
import numpy as np
import re
import os
from typing import List, Dict, Tuple, Optional
import config


# 历史表街道全称 → 点位底库简称
STREET_FULL_TO_SHORT = {
    "江湾镇街道": "江湾",
    "凉城新村街道": "凉城",
    "广中路街道": "广中",
    "嘉兴路街道": "嘉兴",
    "北外滩街道": "北外滩",
    "四川北路街道": "川北",
    "欧阳路街道": "欧阳",
}


def normalize_name(name):
    """点位名称标准化：全角括号转半角、去除所有空白（含换行/制表符），历史与底库两侧统一口径"""
    if name is None:
        return ""
    s = str(name)
    s = s.replace("（", "(").replace("）", ")")
    s = re.sub(r"\s+", "", s)
    return s.strip()


def normalize_street(street):
    """街道标准化：全称转简称，已是简称则原样返回"""
    s = str(street).strip() if street is not None else ""
    return STREET_FULL_TO_SHORT.get(s, s)


class PointData:
    """单个收运点位数据"""
    def __init__(self, idx: int, name: str, address: str, street: str,
                 lng: float, lat: float, enter_community: str,
                 buckets: float, remark: str):
        self.idx = idx                    # 原始序号
        self.name = name
        self.address = address
        self.street = street
        self.lng = lng
        self.lat = lat
        self.enter_community = enter_community  # 是/否
        self.buckets = buckets            # 收运桶数
        self.remark = str(remark) if pd.notna(remark) else ''
        # 解析后的备注约束
        self.constraints = self._parse_remark()

    def _parse_remark(self) -> Dict:
        """解析备注字段，提取特殊约束"""
        c = {
            'only_shift': None,        # 仅限早班/晚班
            'priority': False,         # 必须优先收运
            'no_large_vehicle': False, # 禁止大车进入
            'entrance': None,          # 指定小区门进出
            'detour': None,            # 特殊绕行要求
            'no_parking': False,       # 禁停
            'time_window': None,       # 时间窗要求
            'same_community': False,   # 同一小区一起收运
            'collect_point': None,     # 集中收运点
            'raw': self.remark
        }
        r = self.remark
        if not r or r == 'nan':
            return c
        if '仅限早班' in r:
            c['only_shift'] = 'morning'
        elif '仅限晚班' in r:
            c['only_shift'] = 'evening'
        if '优先' in r or '先收' in r:
            c['priority'] = True
        if '禁止大车' in r or '大车不能进' in r:
            c['no_large_vehicle'] = True
        if '禁停' in r:
            c['no_parking'] = True
        if '同一小区' in r or '一起收运' in r:
            c['same_community'] = True
        # 提取指定门/路进出
        m = re.search(r'从(.+?)(进出|进行收运|收运)', r)
        if m:
            c['entrance'] = m.group(1)
        # 提取集中收运
        m = re.search(r'到(.+?)集中收运', r)
        if m:
            c['collect_point'] = m.group(1)
        # 提取时间窗
        m = re.search(r'避开(\d{1,2}:\d{2})-(\d{1,2}:\d{2})', r)
        if m:
            c['time_window'] = (m.group(1), m.group(2))
        return c

    def to_dict(self) -> Dict:
        return {
            '序号': self.idx,
            '收运点位名称': self.name,
            '收运点位地址': self.address,
            '街道': self.street,
            '经度': self.lng,
            '纬度': self.lat,
            '是否进入小区': self.enter_community,
            '收运桶数': self.buckets,
            '备注': self.remark
        }


class DataLoader:
    """数据加载器"""

    def __init__(self, shift: str = 'morning'):
        """
        shift: 'morning' 或 'evening'
        """
        self.shift = shift
        self.points_file = config.MORNING_POINTS_FILE if shift == 'morning' else config.EVENING_POINTS_FILE
        self.history_file = config.MORNING_HISTORY_FILE if shift == 'morning' else config.EVENING_HISTORY_FILE
        self.station = None          # 收运站信息
        self.all_points = []         # 所有原始点位
        self.valid_points = []       # 有效点位（过滤后）
        self.filtered_points = []    # 被过滤点位
        self.streets = []            # 街道列表
        self.history_sequences = []  # 历史作业序列（训练用）

    def load_points(self) -> Tuple[List[PointData], List[Dict]]:
        """加载点位底库，返回(有效点位列表, 被过滤点位列表)"""
        print(f'[{self.shift}] 加载点位表: {self.points_file}')
        df = pd.read_excel(self.points_file)

        # 收运站（序号0）
        station_row = df[df['序号'] == 0].iloc[0]
        self.station = PointData(
            idx=0,
            name=station_row['收运点位名称'],
            address=station_row['收运点位地址'],
            street='收运站',
            lng=float(station_row['经度']),
            lat=float(station_row['纬度']),
            enter_community='',
            buckets=0,
            remark=station_row.get('备注', '')
        )

        # 有效点位（排除收运站）
        points_df = df[df['序号'] != 0].copy()
        print(f'[{self.shift}] 原始点位数: {len(points_df)}')

        for _, row in points_df.iterrows():
            p = PointData(
                idx=int(row['序号']),
                name=str(row['收运点位名称']),
                address=str(row['收运点位地址']),
                street=str(row['街道']) if pd.notna(row['街道']) else '未知',
                lng=float(row['经度']) if pd.notna(row['经度']) else np.nan,
                lat=float(row['纬度']) if pd.notna(row['纬度']) else np.nan,
                enter_community=str(row['是否进入小区']) if pd.notna(row['是否进入小区']) else '否',
                buckets=float(row['收运桶数']) if pd.notna(row['收运桶数']) else 0,
                remark=row.get('备注', '')
            )
            self.all_points.append(p)

            # 过滤规则：仅过滤经纬度缺失、备注仅限其他班次
            # 【已修改】不再过滤收运桶数为0的点位
            filter_reason = None
            if np.isnan(p.lng) or np.isnan(p.lat):
                filter_reason = '经纬度缺失'
            # 班次限制
            elif p.constraints['only_shift'] and p.constraints['only_shift'] != self.shift:
                filter_reason = f"备注仅限{p.constraints['only_shift']}收运"

            if filter_reason:
                self.filtered_points.append({**p.to_dict(), '过滤原因': filter_reason})
            else:
                self.valid_points.append(p)

        self.streets = sorted(list(set(p.street for p in self.valid_points)))

        print(f'[{self.shift}] 有效点位数: {len(self.valid_points)}')
        print(f'[{self.shift}] 被过滤点位数: {len(self.filtered_points)}')
        print(f'[{self.shift}] 覆盖街道: {self.streets}')

        # 按街道统计
        street_stats = {}
        for p in self.valid_points:
            street_stats[p.street] = street_stats.get(p.street, 0) + 1
        print(f'[{self.shift}] 各街道点位数: {street_stats}')

        return self.valid_points, self.filtered_points

    def get_distance_matrix_input(self) -> List[Dict]:
        """
        构造距离矩阵输入表
        第0行=收运站，后面依次是有效点位
        """
        result = [{'lng': self.station.lng, 'lat': self.station.lat, 'name': self.station.name, 'idx': -1}]
        for p in self.valid_points:
            result.append({'lng': p.lng, 'lat': p.lat, 'name': p.name, 'idx': p.idx})
        return result

    def load_history_sequences(self) -> List[List[Dict]]:
        """
        加载历史运营数据，按日期+班次分组，按收运时间排序，形成完整作业序列
        【已修改】历史表只有"班次"列（如"早班1"），没有单独的"车辆编号"列，
        直接用"日期+班次"分组，班次本身已包含车辆信息
        返回: [ [ {name, address, street, time, buckets}, ... ], ... ]
        """
        if not os.path.exists(self.history_file):
            print(f'[{self.shift}] 历史数据文件不存在: {self.history_file}')
            return []

        print(f'[{self.shift}] 加载历史数据: {self.history_file}')
        df = pd.read_excel(self.history_file)
        print(f'[{self.shift}] 历史记录总数: {len(df)}')
        print(f'[{self.shift}] 历史表列名: {list(df.columns)}')

        # 按日期+班次分组（班次列已包含车辆编号，如"早班1"）
        sequences = []
        grouped = df.groupby(['日期', '班次'])
        for (date, vehicle), group in grouped:
            # 按收运时间排序
            group = group.sort_values('收运时间').dropna(subset=['收运时间'])
            if len(group) < config.MIN_POINTS_PER_ROUND:
                continue  # 过滤过短序列
            seq = []
            for _, row in group.iterrows():
                seq.append({
                    'name': normalize_name(row['收运点位名称']),  # 标准化名称，训练按此匹配
                    'raw_name': str(row['收运点位名称']),
                    'address': str(row['收运点位地址']),
                    'street': normalize_street(row['所属街道']),  # 全称转简称
                    'time': row['收运时间'],
                    'buckets': float(row['收运量（桶数）']) if pd.notna(row['收运量（桶数）']) else 0
                })
            sequences.append(seq)

        self.history_sequences = sequences
        print(f'[{self.shift}] 有效历史序列数: {len(sequences)}')
        return sequences

    def split_sequences_by_round(self, sequences: List[List[Dict]],
                                 gap_minutes: int = 30) -> List[List[Dict]]:
        """
        将长序列按时间间隔拆分成轮次子序列（单轮单街道）
        gap_minutes: 间隔超过此值视为轮次分隔
        """
        round_seqs = []
        for seq in sequences:
            if len(seq) < 2:
                if len(seq) >= config.MIN_POINTS_PER_ROUND:
                    round_seqs.append(seq)
                continue
            current_round = [seq[0]]
            for i in range(1, len(seq)):
                gap = (seq[i]['time'] - seq[i-1]['time']).total_seconds() / 60
                # 时间间隔过大 或 街道变化（单轮单街道）
                if gap > gap_minutes or seq[i]['street'] != current_round[0]['street']:
                    if len(current_round) >= config.MIN_POINTS_PER_ROUND:
                        round_seqs.append(current_round)
                    current_round = [seq[i]]
                else:
                    current_round.append(seq[i])
            if len(current_round) >= config.MIN_POINTS_PER_ROUND:
                round_seqs.append(current_round)
        print(f'[{self.shift}] 拆分后轮次序列数: {len(round_seqs)}')
        return round_seqs

    def get_street_points(self, street: str) -> List[PointData]:
        """获取指定街道的所有有效点位"""
        return [p for p in self.valid_points if p.street == street]

    def get_priority_points(self) -> List[PointData]:
        """获取需要优先收运的点位"""
        return [p for p in self.valid_points if p.constraints['priority']]
