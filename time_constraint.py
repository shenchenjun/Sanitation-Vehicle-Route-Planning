# -*- coding:utf-8 -*-
"""
时间约束处理模块
- 特殊点位时间规则配置
- 到达时间估算（优先高德真实时长，兜底20km/h估算）
- 路径顺序调整（优先/延后/避开禁行时段）
- 合规性校验
"""
import math
from config import DEPOT_LNG, DEPOT_LAT

# ===================== 特殊点位时间约束配置 =====================
TIME_CONSTRAINTS = {
    "morning": [
        {
            "name_group": "车站西路小区",
            "address_list": ["奎照路30弄6号", "车站西路303弄1号"],
            "type": "forbidden_interval",
            "forbidden_start": "10:00",
            "forbidden_end": "10:30",
            "strategy": "nearest",
            "bind_group": True
        },
        {
            "name_group": "海运小区",
            "address_list": ["广灵四路365弄20号"],
            "type": "latest_finish",
            "deadline": "12:00",
            "strategy": "prioritize",
            "bind_group": False
        }
    ],
    "evening": [
        {
            "name_group": "华二车站北路小区",
            "address_list": ["车站北路624弄22号", "车站北路624弄34号"],
            "type": "latest_finish",
            "deadline": "21:00",
            "strategy": "prioritize",
            "bind_group": True
        },
        {
            "name_group": "虹祺花苑",
            "address_list": ["宝山路888弄1号"],
            "type": "earliest_start",
            "earliest_time": "21:00",
            "strategy": "delay",
            "bind_group": False
        }
    ]
}

# ===================== 作业时间参数 =====================
# 每个点位基础作业时间（分钟）：停车、起步、开箱等固定操作
JOB_TIME_BASE = 1.5
# 每桶垃圾增量作业时间（分钟）：倾倒、整理、装车
JOB_TIME_PER_BIN = 1
# 兜底估算平均车速（km/h），无真实时长时使用
AVG_SPEED_KMH = 20


# ===================== 基础工具函数 =====================
def time_str_to_min(time_str):
    """HH:MM 转换为当天0点起的分钟数"""
    h, m = map(int, time_str.split(":"))
    return h * 60 + m

def min_to_time_str(minutes):
    """分钟数转回 HH:MM 格式"""
    return f"{int(minutes)//60:02d}:{int(minutes)%60:02d}"

def match_point_constraint(point, shift_type):
    """匹配点位对应的时间约束规则，匹配不到返回None"""
    constraints = TIME_CONSTRAINTS.get(shift_type, [])
    p_name = getattr(point, 'name', '')
    p_addr = getattr(point, 'address', '')
    for cons in constraints:
        if p_name == cons["name_group"] or p_addr in cons["address_list"]:
            return cons
    return None

# ===================== 到达时间估算核心函数 =====================
def estimate_arrival_times(route_points, shift_start_time, time_matrix=None, depot_idx=0):
    """
    估算路线上每个点位的到达时间（分钟）
    :param route_points: 有序点位列表（PointData对象）
    :param shift_start_time: 班次出发时间字符串
    :param time_matrix: 可选，高德时间矩阵（秒）
    :param depot_idx: 场站在矩阵中的索引
    :return: 到达时间列表
    """
    start_min = time_str_to_min(shift_start_time)
    arrival_times = []
    current_time = start_min
    prev_idx = depot_idx

    for i, p in enumerate(route_points):
        # 1. 行驶时间：优先查时间矩阵
        if time_matrix is not None:
            p_idx = getattr(p, '_idx', i + 1)
            drive_sec = time_matrix[prev_idx][p_idx]
            drive_min = drive_sec / 60.0
        else:
            # 兜底：球面距离 + 20km/h 估算
            prev_lng = DEPOT_LNG if prev_idx == depot_idx else route_points[i-1].lng
            prev_lat = DEPOT_LAT if prev_idx == depot_idx else route_points[i-1].lat
            lat_avg = math.radians((p.lat + prev_lat) / 2)
            dx = (p.lng - prev_lng) * 11.32 * math.cos(lat_avg)
            dy = (p.lat - prev_lat) * 11.32
            dist_km = math.sqrt(dx*dx + dy*dy)
            drive_min = (dist_km / AVG_SPEED_KMH) * 60

        current_time += drive_min
        arrival_times.append(round(current_time, 1))

        # 2. 作业时间
        job_min = JOB_TIME_BASE + getattr(p, 'bin_num', 0) * JOB_TIME_PER_BIN
        current_time += job_min
        prev_idx = getattr(p, '_idx', i + 1)

    return arrival_times

# ===================== 路径顺序调整 =====================
def adjust_route_by_time_constraint(route_points, shift_type, shift_start_time, time_matrix=None):
    """
    根据时间约束调整点位顺序
    :param route_points: 原始轮次点位列表
    :param shift_type: morning / evening
    :param shift_start_time: 班次出发时间
    :param time_matrix: 高德时间矩阵
    :return: 调整后的点位列表
    """
    if not route_points:
        return []

    # 1. 点位分类
    prioritize = []    # 需要提前做的
    normal = []        # 无约束的
    delay = []         # 需要延后做的
    forbidden = []     # 有禁止时间段的

    for p in route_points:
        cons = match_point_constraint(p, shift_type)
        if not cons:
            normal.append(p)
            continue
        if cons["type"] == "latest_finish":
            prioritize.append(p)
        elif cons["type"] == "earliest_start":
            delay.append(p)
        elif cons["type"] == "forbidden_interval":
            # ========== 修复：禁止时段点位先归入普通组，确保在初始路线中 ==========
            normal.append(p)
            forbidden.append(p)

    # 2. 初始排序：优先组 -> 普通组 -> 延后组（所有点位都包含在内）
    initial_route = prioritize + normal + delay

    # 3. 处理禁止时间段的点位
    if forbidden:
        arrival = estimate_arrival_times(initial_route, shift_start_time, time_matrix)
        forbid_cons = match_point_constraint(forbidden[0], shift_type)
        forbid_start = time_str_to_min(forbid_cons["forbidden_start"])
        forbid_end = time_str_to_min(forbid_cons["forbidden_end"])

        for fp in forbidden:
            # ========== 修复：安全查找，找不到就跳过，避免StopIteration ==========
            fp_idx = None
            for i, p in enumerate(initial_route):
                if p.address == fp.address:
                    fp_idx = i
                    break
            if fp_idx is None:
                print(f"  ⚠️  时间调整：点位 {fp.name}({fp.address}) 未在路线中找到，跳过")
                continue

            arr_time = arrival[fp_idx]
            if forbid_start <= arr_time <= forbid_end:
                # 落在禁止区间，判断往哪边调更近
                dist_before = arr_time - forbid_start
                dist_after = forbid_end - arr_time

                if dist_before < dist_after:
                    # 往前移到优先组末尾
                    target_pos = len(prioritize)
                    if fp_idx > target_pos:
                        moved_point = initial_route.pop(fp_idx)
                        initial_route.insert(target_pos, moved_point)
                else:
                    # 往后移到普通组末尾
                    target_pos = len(prioritize) + len(normal)
                    if fp_idx < target_pos:
                        moved_point = initial_route.pop(fp_idx)
                        initial_route.insert(target_pos, moved_point)

    # 4. 同一小区点位绑定：确保同组点位相邻
    for cons in TIME_CONSTRAINTS.get(shift_type, []):
        if not cons.get("bind_group", False):
            continue
        group_points = [p for p in initial_route
                        if p.name == cons["name_group"] or p.address in cons["address_list"]]
        if len(group_points) <= 1:
            continue
        # 移除原位置
        for p in group_points:
            if p in initial_route:
                initial_route.remove(p)
        # 插入到第一个点原来的位置
        first_pos = 0
        for i, p in enumerate(initial_route):
            if p.name == cons["name_group"] or p.address in cons["address_list"]:
                first_pos = i
                break
        for i, gp in enumerate(group_points):
            initial_route.insert(first_pos + i, gp)

    return initial_route

# ===================== 合规性校验 =====================
def validate_route_time(route_points, shift_type, shift_start_time, time_matrix=None):
    """
    校验路线是否满足所有时间约束
    :return: 不满足的点位列表
    """
    if not route_points:
        return []
    arrival_times = estimate_arrival_times(route_points, shift_start_time, time_matrix)
    issues = []

    for i, p in enumerate(route_points):
        cons = match_point_constraint(p, shift_type)
        if not cons:
            continue
        arr = arrival_times[i]
        if cons["type"] == "forbidden_interval":
            fs = time_str_to_min(cons["forbidden_start"])
            fe = time_str_to_min(cons["forbidden_end"])
            if fs <= arr <= fe:
                issues.append({
                    "name": p.name, "address": p.address,
                    "issue": f"落在禁止时段 {cons['forbidden_start']}-{cons['forbidden_end']}",
                    "arrival": min_to_time_str(arr)
                })
        elif cons["type"] == "latest_finish":
            dl = time_str_to_min(cons["deadline"])
            if arr > dl:
                issues.append({
                    "name": p.name, "address": p.address,
                    "issue": f"晚于最晚完成时间 {cons['deadline']}",
                    "arrival": min_to_time_str(arr)
                })
        elif cons["type"] == "earliest_start":
            es = time_str_to_min(cons["earliest_time"])
            if arr < es:
                issues.append({
                    "name": p.name, "address": p.address,
                    "issue": f"早于最早开始时间 {cons['earliest_time']}",
                    "arrival": min_to_time_str(arr)
                })
    return issues
