# -*- coding:utf-8 -*-
"""原始路单处理：按容量拆分轮次、生成台账、生成真实道路轨迹可视化地图"""
import os
import json
import pandas as pd
from concurrent.futures import ThreadPoolExecutor, as_completed
from data_loader import DataLoader, normalize_name
from amap_route_client import AmapRouteClient
from amap_html_generator import decode_full_polyline
from config import *
from heuristic_optimizer import calc_route_cost
from time_constraint import JOB_TIME_BASE, JOB_TIME_PER_BIN

def load_original_route(shift_type):
    """读取原始路单Excel，按车辆分组，同步读取经纬度"""
    if shift_type == 'morning':
        file_path = os.path.join(DATA_DIR, FILE_MORNING_ROUTE)
    else:
        file_path = os.path.join(DATA_DIR, FILE_EVENING_ROUTE)
    df = pd.read_excel(file_path, sheet_name='Sheet1')
    groups = df.groupby('班次')
    vehicle_routes = {}
    for vehicle_name, group in groups:
        group_sorted = group.sort_values('序号')
        points = []
        for _, row in group_sorted.iterrows():
            point_name = str(row['收运点位名称']).strip()
            address = str(row['收运点位地址']) if pd.notna(row['收运点位地址']) else ''
            street = str(row['街道']) if pd.notna(row['街道']) else '未知'
            buckets = float(row['收运桶数']) if pd.notna(row['收运桶数']) else 0
            # 读取经纬度
            lng = float(row['经度']) if pd.notna(row['经度']) else 0.0
            lat = float(row['纬度']) if pd.notna(row['纬度']) else 0.0
            points.append({
                'name': point_name,
                'address': address,
                'street': street,
                'buckets': buckets,
                'lng': lng,
                'lat': lat
            })
        vehicle_routes[str(vehicle_name)] = points
    return vehicle_routes

def match_point_coords(vehicle_routes, point_list):
    """
    点位匹配：优先用“标准化名称+经纬度”精确配对，确保同坐标的不同点位不被错误合并；
    精确匹配失败时再回退到经纬度最近邻（阈值0.0001度，约10米），兼容浮点误差。
    桶数统一取底库点的 bin_num（底库口径）。
    """
    # 精确匹配索引：(标准化名称, 经度round6, 纬度round6) -> 底库点列表（保留同名同坐标的重复点）
    exact_map = {}
    for mp in point_list:
        k = (normalize_name(mp.name), round(mp.lng, 6), round(mp.lat, 6))
        exact_map.setdefault(k, []).append(mp)
    # 每个键的消费指针，保证组内一对一、不重复占用
    consume_ptr = {}

    matched_routes = {}
    match_fail_count = 0
    fail_points = []
    for vname, points in vehicle_routes.items():
        matched = []
        for p in points:
            # 跳过经纬度为空的点位
            if p['lng'] == 0 or p['lat'] == 0:
                match_fail_count += 1
                fail_points.append(p['name'])
                continue

            # 1) 名称+坐标精确匹配：组内按指针取一个尚未使用的底库点
            k = (normalize_name(p['name']), round(p['lng'], 6), round(p['lat'], 6))
            match_p = None
            if k in exact_map:
                i = consume_ptr.get(k, 0)
                if i < len(exact_map[k]):
                    match_p = exact_map[k][i]
                    consume_ptr[k] = i + 1

            # 2) 回退：经纬度最近邻
            if match_p is None:
                min_dist = 999
                nearest = None
                for mp in point_list:
                    dist = ((p['lng'] - mp.lng) ** 2 + (p['lat'] - mp.lat) ** 2) ** 0.5
                    if dist < min_dist:
                        min_dist = dist
                        nearest = mp
                if nearest is not None and min_dist < 0.0001:
                    match_p = nearest

            if match_p is not None:
                class Point:
                    pass
                new_p = Point()
                new_p.name = match_p.name
                new_p.address = match_p.address
                new_p.street = p['street']
                new_p.lng = match_p.lng
                new_p.lat = match_p.lat
                new_p.bin_num = match_p.bin_num
                new_p._idx = match_p._idx
                matched.append(new_p)
            else:
                match_fail_count += 1
                fail_points.append(p['name'])
        matched_routes[vname] = matched
    # 打印匹配统计
    total_input = sum(len(pts) for pts in vehicle_routes.values())
    total_matched = sum(len(pts) for pts in matched_routes.values())
    print(f"📊 点位匹配统计：输入 {total_input} 个，匹配成功 {total_matched} 个，失败 {match_fail_count} 个")
    if fail_points:
        print(f"❌ 未匹配点位（前10个）：{list(set(fail_points))[:10]}")
    return matched_routes

def split_route_by_capacity(points, max_bin=VEHICLE_MAX_CAPACITY):
    """按最大桶容量顺序拆分轮次，和现有算法逻辑一致"""
    rounds = []
    current_round = []
    current_bin = 0
    for p in points:
        if current_bin + p.bin_num > max_bin:
            rounds.append(current_round)
            current_round = [p]
            current_bin = p.bin_num
        else:
            current_round.append(p)
            current_bin += p.bin_num
    if current_round:
        rounds.append(current_round)
    return rounds

def process_single_shift_old(shift_type):
    """处理单个班次的完整流程：加载→匹配→拆分→统计"""
    # 加载点位底库
    loader = DataLoader(shift_type)
    point_list, _ = loader.load_points()
    for p in point_list:
        p.bin_num = p.buckets
    # 绑定矩阵索引
    for idx, p in enumerate(point_list):
        p._idx = idx + 1
    # 加载并匹配原始路单
    route_data = load_original_route(shift_type)
    matched_routes = match_point_coords(route_data, point_list)
    # 构建场站对象
    class DepotObj:
        pass
    depot = DepotObj()
    depot.lng = DEPOT_LNG
    depot.lat = DEPOT_LAT
    depot.name = DEPOT_NAME
    depot.address = DEPOT_ADDR
    depot.bin_num = 0
    depot._idx = 0
    # 构建距离时间矩阵
    amap_client = AmapRouteClient()
    dist_mat, time_mat = amap_client.build_distance_time_matrix(point_list, depot)
    # 拆分轮次并计算统计
    vehicles_result = {}
    for vname, points in matched_routes.items():
        rounds = split_route_by_capacity(points)
        round_stats = []
        for r_points in rounds:
            cost = calc_route_cost(r_points, dist_mat, time_mat, depot_idx=0)
            round_stats.append({
                'points': r_points,
                'total_bin': cost['bin'],
                'total_dist': cost['dist'],
                'total_time': cost['time'],
                'point_count': len(r_points)
            })
        # 车辆级汇总
        total_bin = sum(r['total_bin'] for r in round_stats)
        total_dist = sum(r['total_dist'] for r in round_stats)
        total_time = sum(r['total_time'] for r in round_stats)
        total_point = sum(r['point_count'] for r in round_stats)
        streets = set()
        for r in round_stats:
            for p in r['points']:
                streets.add(p.street)
        vehicles_result[vname] = {
            'rounds': round_stats,
            'total_bin': total_bin,
            'total_dist': total_dist,
            'total_time': total_time,
            'total_point': total_point,
            'streets': streets
        }
    return vehicles_result

def export_old_ledger_excel(vehicles_data, shift_name, output_path):
    """导出原始路单车辆台账，格式与现有一致，新增总计行；新增平均装载率"""
    rows = []
    total_dist_all = 0
    total_bin_all = 0
    total_point_all = 0
    total_time_all = 0
    total_round_all = 0
    total_collect_all = 0
    for vname, data in vehicles_data.items():
        round_cnt = len(data['rounds'])
        point_cnt = data['total_point']
        bin_cnt = data['total_bin']
        dist_km = round(data['total_dist'] / 1000, 2)
        drive_min = round(data['total_time'] / 60, 2)
        # 计算收运时长
        collect_min = sum(
            JOB_TIME_BASE + p.bin_num * JOB_TIME_PER_BIN
            for r in data['rounds']
            for p in r['points']
        )
        collect_min = round(collect_min, 2)
        total_work = round(drive_min + collect_min, 2)
        street_str = '、'.join(sorted(data['streets']))

        # ========== 新增：计算单车平均装载率 ==========
        if round_cnt > 0:
            avg_load_rate = round((bin_cnt / (round_cnt * VEHICLE_MAX_CAPACITY)) * 100, 2)
        else:
            avg_load_rate = 0.0

        rows.append({
            '班次': shift_name,
            '车辆编号': vname,
            '轮次总数': round_cnt,
            '点位总数量': point_cnt,
            '总桶数': round(bin_cnt, 2),
            '平均装载率(%)': avg_load_rate,  # 新增列
            '总行驶距离(km)': dist_km,
            '总行驶时长(分钟)': drive_min,
            '总收运时长(分钟)': collect_min,
            '总作业时长(分钟)': total_work,
            '所属街道': street_str
        })
        total_dist_all += dist_km
        total_bin_all += bin_cnt
        total_point_all += point_cnt
        total_time_all += drive_min
        total_round_all += round_cnt
        total_collect_all += collect_min

    # 新增总计行
    total_work_all = round(total_time_all + total_collect_all, 2)
    all_streets = set()
    for data in vehicles_data.values():
        all_streets.update(data['streets'])
    all_street_str = '、'.join(sorted(all_streets))

    # ========== 新增：班次整体平均装载率 ==========
    if total_round_all > 0:
        total_avg_load_rate = round((total_bin_all / (total_round_all * VEHICLE_MAX_CAPACITY)) * 100, 2)
    else:
        total_avg_load_rate = 0.0

    rows.append({
        '班次': '总计',
        '车辆编号': '',
        '轮次总数': total_round_all,
        '点位总数量': total_point_all,
        '总桶数': round(total_bin_all, 2),
        '平均装载率(%)': total_avg_load_rate,  # 新增列
        '总行驶距离(km)': round(total_dist_all, 2),
        '总行驶时长(分钟)': round(total_time_all, 2),
        '总收运时长(分钟)': round(total_collect_all, 2),
        '总作业时长(分钟)': total_work_all,
        '所属街道': all_street_str
    })
    df = pd.DataFrame(rows)
    df.to_excel(output_path, index=False, engine='openpyxl')
    print(f"✅ {shift_name}台账已导出：{output_path}")

def generate_old_route_html(morning_vehicles, evening_vehicles, output_path):
    """生成原始路单可视化HTML：界面与新路单一致，真实道路轨迹，支持班次/车辆/轮次/点位筛选与流动动画"""
    amap_client = AmapRouteClient()
    print("=" * 60)
    print("正在获取真实道路轨迹，生成老收运路线可视化地图...")

    station_info = {
        "id": "station",
        "name": DEPOT_NAME,
        "address": DEPOT_ADDR,
        "street": "场站",
        "lng": DEPOT_LNG,
        "lat": DEPOT_LAT,
        "type": "station"
    }

    # 收集某班次所有车辆的轮次点位与路段任务
    def collect(vehicles, id_prefix):
        vehicle_plist = []
        tasks = []
        task_index = 0
        for vidx, (vname, data) in enumerate(vehicles.items(), 1):
            rounds_data = []
            for ridx, r in enumerate(data['rounds'], 1):
                rp = [dict(station_info, seq=0)]
                seq = 0
                for p in r['points']:
                    seq += 1
                    rp.append({
                        "id": f"{id_prefix}_{vidx}_{ridx}_{seq}",
                        "name": p.name,
                        "address": p.address,
                        "street": p.street,
                        "lng": p.lng,
                        "lat": p.lat,
                        "demand": round(p.bin_num, 2),
                        "seq": seq,
                        "timeConstraint": False,
                        "timeConstraintText": ""
                    })
                rounds_data.append((r, rp))
                for i in range(len(rp) - 1):
                    s, e = rp[i], rp[i + 1]
                    key = f"{s['lng']:.6f},{s['lat']:.6f}_{e['lng']:.6f},{e['lat']:.6f}"
                    tasks.append({
                        "cache_key": key,
                        "start": s,
                        "end": e,
                        "key_idx": task_index % amap_client.key_count
                    })
                    task_index += 1
            vehicle_plist.append((vname, rounds_data))
        return vehicle_plist, tasks

    morning_plist, m_tasks = collect(morning_vehicles, "m")
    evening_plist, e_tasks = collect(evening_vehicles, "e")
    tasks = m_tasks + e_tasks
    total_segments = len(tasks)
    print(f"共需处理 {total_segments} 段道路轨迹，{amap_client.key_count} 线程并发...")

    # 多线程获取真实轨迹（大量命中本地缓存，缓存无轨迹才重新请求）
    traj_cache = {}
    processed = 0
    empty_count = 0
    decode_fail_count = 0
    fallback_count = 0
    with ThreadPoolExecutor(max_workers=amap_client.key_count) as executor:
        futures = {}
        for task in tasks:
            if task["cache_key"] in traj_cache:
                processed += 1
                continue
            fut = executor.submit(
                amap_client.query_pair,
                task["start"]["lng"], task["start"]["lat"],
                task["end"]["lng"], task["end"]["lat"],
                task["key_idx"],
                need_polyline=True
            )
            futures[fut] = task["cache_key"]
        for fut in as_completed(futures):
            key = futures[fut]
            task = next((t for t in tasks if t["cache_key"] == key), None)
            fallback_path = []
            if task:
                fallback_path = [
                    [task["start"]["lng"], task["start"]["lat"]],
                    [task["end"]["lng"], task["end"]["lat"]]
                ]
            try:
                res = fut.result()
                polyline_str = res.get("polyline", "")
                if not polyline_str:
                    empty_count += 1
                    traj_cache[key] = fallback_path
                    fallback_count += 1
                else:
                    path = decode_full_polyline(polyline_str)
                    if not path:
                        decode_fail_count += 1
                        traj_cache[key] = fallback_path
                        fallback_count += 1
                    else:
                        traj_cache[key] = path
            except Exception as ex:
                print(f"❌ 路段请求异常: {ex}")
                traj_cache[key] = fallback_path
                fallback_count += 1
            processed += 1
            if processed % 100 == 0:
                print(f"  进度: {processed}/{total_segments} | 空轨迹:{empty_count} | 解码失败:{decode_fail_count} | 兜底:{fallback_count}")

    print(f"\n📊 轨迹处理汇总：总路段 {total_segments}，空轨迹 {empty_count}，解码失败 {decode_fail_count}，直线兜底 {fallback_count}")

    # 统一街道颜色映射（跨班次一致）
    all_street_set = set()
    for vehicles in (morning_vehicles, evening_vehicles):
        for data in vehicles.values():
            all_street_set.update(data['streets'])
    all_streets = sorted(all_street_set)
    street_color_map = {s: ROUTE_COLORS[i % len(ROUTE_COLORS)] for i, s in enumerate(all_streets)}

    # 组装前端数据
    all_vehicles = []

    def assemble(vehicle_plist, shift_type):
        prefix = "早班" if shift_type == "morning" else "晚班"
        for vidx, (vname, rounds_data) in enumerate(vehicle_plist, 1):
            rounds = []
            for ridx, (r, rp) in enumerate(rounds_data, 1):
                segments = []
                for i in range(len(rp) - 1):
                    s, e = rp[i], rp[i + 1]
                    key = f"{s['lng']:.6f},{s['lat']:.6f}_{e['lng']:.6f},{e['lat']:.6f}"
                    segments.append(traj_cache.get(key, [
                        [s['lng'], s['lat']],
                        [e['lng'], e['lat']]
                    ]))
                cover_streets = list({p['street'] for p in rp if p['id'] != 'station'})
                main_street = rp[1]['street'] if len(rp) > 1 else (cover_streets[0] if cover_streets else "")
                rounds.append({
                    "round_id": ridx,
                    "round_name": f"第{ridx}轮",
                    "points": rp,
                    "segments": segments,
                    "point_count": len(rp) - 1,
                    "total_demand": round(r['total_bin'], 2),
                    "cover_streets": cover_streets,
                    "color": street_color_map.get(main_street, ROUTE_COLORS[0])
                })
            all_vehicles.append({
                "vehicle_id": f"{shift_type}_{vidx}",
                "shift_name": f"{prefix}{vidx}",
                "shift_type": shift_type,
                "color": ROUTE_COLORS[(vidx - 1) % len(ROUTE_COLORS)],
                "rounds": rounds
            })

    assemble(morning_plist, "morning")
    assemble(evening_plist, "evening")

    # ========== 完整HTML页面（与新路单界面一致） ==========
    html_content = f"""
<!DOCTYPE html>
<html lang="zh-CN">
<head>
    <meta charset="UTF-8">
    <meta name="viewport" content="width=device-width, initial-scale=1.0">
    <title>老收运路线总览地图</title>
    <script type="text/javascript" src="https://webapi.amap.com/maps?v=2.0&key={AMAP_JS_KEY}&plugin=AMap.Scale,AMap.ToolBar,AMap.MapType,AMap.MoveAnimation"></script>
    <style>
        * {{ margin: 0; padding: 0; box-sizing: border-box; font-family: "Microsoft YaHei", sans-serif; }}
        html,body {{ width: 100%; height: 100%; overflow: hidden; }}
        #map {{ width: 100%; height: 100%; }}
        .control-bar {{
            position: absolute;
            top: 15px;
            left: 15px;
            background: #fff;
            padding: 12px 18px;
            border-radius: 8px;
            box-shadow: 0 2px 12px rgba(0,0,0,0.15);
            z-index: 100;
            display: flex;
            align-items: center;
            gap: 15px;
            font-size: 13px;
            flex-wrap: wrap;
            max-width: calc(100% - 350px);
        }}
        .control-bar label {{ color: #333; font-weight: 500; }}
        .control-bar select {{
            padding: 5px 10px;
            border: 1px solid #ddd;
            border-radius: 4px;
            font-size: 13px;
            min-width: 120px;
            cursor: pointer;
        }}
        .control-bar select:disabled {{
            background: #f5f5f5;
            color: #999;
            cursor: not-allowed;
        }}
        .control-bar .btn {{
            padding: 6px 14px;
            background: #1e88e5;
            color: #fff;
            border-radius: 4px;
            cursor: pointer;
            font-size: 13px;
            user-select: none;
        }}
        .control-bar .btn:hover {{ background: #1565c0; }}
        .control-bar .btn.stop {{ background: #e53935; }}
        .info-panel {{
            position: absolute;
            top: 15px;
            right: 15px;
            width: 300px;
            background: #fff;
            border-radius: 8px;
            box-shadow: 0 2px 12px rgba(0,0,0,0.15);
            z-index: 100;
            overflow: hidden;
        }}
        .panel-header {{
            background: #1e88e5;
            color: #fff;
            padding: 12px 16px;
            font-size: 15px;
            font-weight: bold;
        }}
        .panel-body {{ padding: 16px; }}
        .stat-row {{
            display: flex;
            justify-content: space-between;
            margin-bottom: 10px;
            font-size: 13px;
        }}
        .stat-row .label {{ color: #666; }}
        .stat-row .value {{ color: #333; font-weight: 500; word-break: break-all; text-align: right; max-width: 180px; }}
        .divider {{
            height: 1px;
            background: #eee;
            margin: 12px 0;
        }}
        .legend-title {{ font-size: 13px; color: #333; margin-bottom: 8px; font-weight: 500; }}
        .legend-item {{
            display: flex;
            align-items: center;
            margin-bottom: 6px;
            font-size: 12px;
            color: #666;
        }}
        .legend-color {{
            width: 20px;
            height: 4px;
            margin-right: 8px;
            border-radius: 2px;
        }}
        .legend-dot {{
            width: 12px;
            height: 12px;
            border-radius: 50%;
            background: #fff;
            border: 2px solid #666;
            margin-right: 8px;
            display: flex;
            align-items: center;
            justify-content: center;
            font-size: 10px;
            color: #333;
        }}
        .legend-station {{
            width: 20px;
            height: 20px;
            border-radius: 50%;
            background: #1e88e5;
            margin-right: 8px;
            display: flex;
            align-items: center;
            justify-content: center;
            color: #fff;
            font-size: 11px;
            font-weight: bold;
        }}
        .legend-special {{
            width: 12px;
            height: 12px;
            border-radius: 50%;
            background: #fff;
            border: 2px solid #d9001b;
            margin-right: 8px;
        }}
        .info-window {{
            padding: 10px 14px;
            font-size: 13px;
            line-height: 1.8;
            min-width: 240px;
        }}
        .info-window .title {{
            font-weight: bold;
            font-size: 14px;
            margin-bottom: 6px;
            color: #1e88e5;
            border-bottom: 1px solid #eee;
            padding-bottom: 4px;
        }}
        .info-window .row {{ display: flex; justify-content: space-between; }}
        .info-window .label {{ color: #666; margin-right: 10px; }}
        .info-window .value {{ color: #333; font-weight: 500; }}
    </style>
</head>
<body>
<div id="map"></div>
<div class="control-bar">
    <label>班次：</label>
    <select id="shiftTypeSelect" onchange="onShiftTypeChange()">
        <option value="all">全部班次</option>
        <option value="morning">早班</option>
        <option value="evening">晚班</option>
    </select>
    <label>车辆：</label>
    <select id="shiftSelect" onchange="onShiftChange()">
        <option value="all">全部车辆</option>
    </select>
    <label>轮次：</label>
    <select id="roundSelect" onchange="onRoundChange()">
        <option value="all">全部轮次</option>
    </select>
    <label>点位：</label>
    <select id="pointSelect" onchange="onPointChange()" disabled>
        <option value="">-- 选择点位 --</option>
    </select>
    <span class="btn" id="animateBtn" onclick="toggleAnimate()">▶ 路线流动动画</span>
    <span class="btn" onclick="fitView()">⤢ 适配视野</span>
</div>
<div class="info-panel">
    <div class="panel-header" id="panelTitle">全部班次总览</div>
    <div class="panel-body">
        <div class="stat-row">
            <span class="label">投入车辆</span>
            <span class="value" id="statVehicle">-- 辆</span>
        </div>
        <div class="stat-row">
            <span class="label">收运趟次</span>
            <span class="value" id="statRound">-- 趟</span>
        </div>
        <div class="stat-row">
            <span class="label">收运点位</span>
            <span class="value" id="statPoint">-- 个</span>
        </div>
        <div class="stat-row">
            <span class="label">总收运量</span>
            <span class="value" id="statDemand">-- 桶</span>
        </div>
        <div class="stat-row">
            <span class="label">覆盖街道</span>
            <span class="value" id="statStreet">--</span>
        </div>
        <div class="divider"></div>
        <div class="legend-title">图例说明</div>
        <div class="legend-item">
            <div class="legend-dot">1</div>
            <span>收运点位（数字为作业顺序）</span>
        </div>
        <div class="legend-item">
            <div class="legend-special"></div>
            <span>特殊时间约束点位</span>
        </div>
        <div class="legend-item">
            <div class="legend-color" style="background: #1e88e5;"></div>
            <span>收运路线（同街道同色）</span>
        </div>
        <div class="legend-item">
            <div class="legend-station">站</div>
            <span>收运站（DEPOT）</span>
        </div>
    </div>
</div>
<script type="text/javascript">
    const allVehicles = {json.dumps(all_vehicles, ensure_ascii=False)};
    const stationInfo = {json.dumps(station_info, ensure_ascii=False)};
    const map = new AMap.Map('map', {{
        zoom: 13,
        center: [stationInfo.lng, stationInfo.lat],
        viewMode: '2D',
        resizeEnable: true
    }});
    map.addControl(new AMap.Scale());
    map.addControl(new AMap.ToolBar({{ position: 'RB' }}));
    map.addControl(new AMap.MapType({{
        defaultType: 0,
        showRoad: true,
        showTraffic: false,
        showSatellite: true
    }}));

    let allPolylines = [];
    let allMarkers = [];
    let stationMarker = null;
    let isAnimating = false;
    let animateMarkers = [];
    let currentFullPaths = [];
    // 全局动画控制器
    let moveAnimation = null;

    // ========== 初始化下拉框 ==========
    function initSelects() {{
        onShiftTypeChange();
    }}

    // ========== 总班次切换 ==========
    function onShiftTypeChange() {{
        const typeVal = document.getElementById('shiftTypeSelect').value;
        const shiftSelect = document.getElementById('shiftSelect');
        shiftSelect.innerHTML = '<option value="all">全部车辆</option>';

        const targetVehicles = allVehicles.filter(v =>
            typeVal === 'all' || v.shift_type === typeVal
        );
        targetVehicles.forEach(v => {{
            const option = document.createElement('option');
            option.value = v.vehicle_id;
            option.textContent = v.shift_name;
            shiftSelect.appendChild(option);
        }});

        stopAnimate();
        renderRoutes();
        updatePanel();
        updatePointSelect();
    }}

    function onShiftChange() {{
        const shiftVal = document.getElementById('shiftSelect').value;
        const roundSelect = document.getElementById('roundSelect');
        roundSelect.innerHTML = '<option value="all">全部轮次</option>';
        if (shiftVal !== 'all') {{
            const vehicle = allVehicles.find(v => v.vehicle_id === shiftVal);
            if (vehicle) {{
                vehicle.rounds.forEach(r => {{
                    const option = document.createElement('option');
                    option.value = r.round_id;
                    option.textContent = r.round_name;
                    roundSelect.appendChild(option);
                }});
            }}
        }}
        stopAnimate();
        renderRoutes();
        updatePanel();
        updatePointSelect();
    }}

    function onRoundChange() {{
        stopAnimate();
        renderRoutes();
        updatePanel();
        updatePointSelect();
    }}

    // 更新点位下拉选择
    function updatePointSelect() {{
        const pointSelect = document.getElementById('pointSelect');
        pointSelect.innerHTML = '<option value="">-- 选择点位 --</option>';
        const shiftVal = document.getElementById('shiftSelect').value;
        const roundVal = document.getElementById('roundSelect').value;
        if (shiftVal === 'all' || roundVal === 'all') {{
            pointSelect.disabled = true;
            return;
        }}
        pointSelect.disabled = false;
        const vehicle = allVehicles.find(v => v.vehicle_id === shiftVal);
        if (!vehicle) return;
        const round = vehicle.rounds.find(r => String(r.round_id) === String(roundVal));
        if (!round) return;
        round.points.forEach(point => {{
            if (point.id === 'station') return;
            const option = document.createElement('option');
            option.value = point.id;
            option.textContent = point.seq + '. ' + point.name;
            pointSelect.appendChild(option);
        }});
    }}

    // 点位选择跳转并显示信息
    function onPointChange() {{
        const pointId = document.getElementById('pointSelect').value;
        if (!pointId) return;
        const shiftVal = document.getElementById('shiftSelect').value;
        const roundVal = document.getElementById('roundSelect').value;
        const vehicle = allVehicles.find(v => v.vehicle_id === shiftVal);
        if (!vehicle) return;
        const round = vehicle.rounds.find(r => String(r.round_id) === String(roundVal));
        if (!round) return;
        const targetPoint = round.points.find(p => p.id === pointId);
        if (!targetPoint) return;
        map.setZoomAndCenter(16, [targetPoint.lng, targetPoint.lat]);
        const targetMarker = allMarkers.find(m => {{
            const pos = m.getPosition();
            return Math.abs(pos.getLng() - targetPoint.lng) < 0.001
                && Math.abs(pos.getLat() - targetPoint.lat) < 0.001;
        }});
        if (targetMarker) {{
            targetMarker.emit('click');
        }}
    }}

    // 拼接轮次完整路径
    function concatFullPath(segments) {{
        const full = [];
        segments.forEach((seg, idx) => {{
            if (!seg || seg.length < 2) return;
            if (idx === 0) {{
                full.push(...seg);
            }} else {{
                full.push(...seg.slice(1));
            }}
        }});
        return full;
    }}

    function renderRoutes() {{
        allPolylines.forEach(line => line.setMap(null));
        allMarkers.forEach(m => m.setMap(null));
        allPolylines = [];
        allMarkers = [];
        currentFullPaths = [];

        const typeVal = document.getElementById('shiftTypeSelect').value;
        const shiftVal = document.getElementById('shiftSelect').value;
        const roundVal = document.getElementById('roundSelect').value;

        let typeFiltered = allVehicles.filter(v =>
            typeVal === 'all' || v.shift_type === typeVal
        );

        let targetVehicles = [];
        if (shiftVal === 'all') {{
            targetVehicles = typeFiltered;
        }} else {{
            const v = typeFiltered.find(item => item.vehicle_id === shiftVal);
            if (v) targetVehicles = [v];
        }}

        targetVehicles.forEach(vehicle => {{
            let targetRounds = [];
            if (shiftVal === 'all' || roundVal === 'all') {{
                targetRounds = vehicle.rounds;
            }} else {{
                const r = vehicle.rounds.find(item => String(item.round_id) === String(roundVal));
                if (r) targetRounds = [r];
            }}
            targetRounds.forEach(round => {{
                const fullPath = concatFullPath(round.segments);
                currentFullPaths.push({{
                    path: fullPath,
                    color: round.color
                }});
                round.segments.forEach(seg => {{
                    if(!seg || seg.length < 2) return;
                    const polyline = new AMap.Polyline({{
                        path: seg,
                        strokeColor: round.color,
                        strokeWeight: 4,
                        strokeOpacity: 0.85,
                        lineJoin: 'round',
                        showDir: true,
                        dirColor: '#ffffff'
                    }});
                    polyline.setMap(map);
                    allPolylines.push(polyline);
                }});
                round.points.forEach(point => {{
                    if (point.id === 'station') return;
                    const hasConstraint = point.timeConstraint || false;
                    const borderColor = hasConstraint ? '#d9001b' : round.color;
                    const markerContent = `
                        <div style="
                            width: 22px;
                            height: 22px;
                            border-radius: 50%;
                            background: #ffffff;
                            border: 2px solid ${{borderColor}};
                            color: ${{borderColor}};
                            font-size: 11px;
                            font-weight: bold;
                            display: flex;
                            align-items: center;
                            justify-content: center;
                            box-shadow: 0 1px 3px rgba(0,0,0,0.2);
                        ">${{point.seq}}</div>
                    `;
                    const marker = new AMap.Marker({{
                        position: [point.lng, point.lat],
                        content: markerContent,
                        offset: new AMap.Pixel(-11, -11),
                        zIndex: hasConstraint ? 200 : 100
                    }});
                    marker.on('click', () => {{
                        let constraintHtml = '';
                        if (point.timeConstraint && point.timeConstraintText) {{
                            constraintHtml = `<div style="color:#d9001b;margin-top:6px;font-weight:500;">⏰ ${{point.timeConstraintText}}</div>`;
                        }}
                        const infoContent = `
                            <div class="info-window">
                                <div class="title">${{point.name}}</div>
                                <div class="row"><span class="label">所属班次：</span><span class="value">${{vehicle.shift_name}}</span></div>
                                <div class="row"><span class="label">收运轮次：</span><span class="value">${{round.round_name}}</span></div>
                                <div class="row"><span class="label">所属街道：</span><span class="value">${{point.street}}</span></div>
                                <div class="row"><span class="label">作业顺序：</span><span class="value">第 ${{point.seq}} 个</span></div>
                                <div class="row"><span class="label">点位地址：</span><span class="value">${{point.address}}</span></div>
                                <div class="row"><span class="label">收运量：</span><span class="value">${{point.demand}} 桶</span></div>
                                ${{constraintHtml}}
                                <div class="row"><span class="label">经度：</span><span class="value">${{point.lng.toFixed(6)}}</span></div>
                                <div class="row"><span class="label">纬度：</span><span class="value">${{point.lat.toFixed(6)}}</span></div>
                            </div>
                        `;
                        const infoWindow = new AMap.InfoWindow({{
                            content: infoContent,
                            offset: new AMap.Pixel(0, -20)
                        }});
                        infoWindow.open(map, marker.getPosition());
                    }});
                    marker.setMap(map);
                    allMarkers.push(marker);
                }});
            }});
        }});
        if (!stationMarker) {{
            const stationContent = `
                <div style="
                    width: 32px;
                    height: 32px;
                    border-radius: 50%;
                    background: #1e88e5;
                    color: #fff;
                    font-size: 14px;
                    font-weight: bold;
                    display: flex;
                    align-items: center;
                    justify-content: center;
                    box-shadow: 0 2px 8px rgba(30,136,229,0.4);
                    border: 2px solid #fff;
                ">站</div>
            `;
            stationMarker = new AMap.Marker({{
                position: [stationInfo.lng, stationInfo.lat],
                content: stationContent,
                offset: new AMap.Pixel(-16, -16),
                zIndex: 9999,
                title: stationInfo.name
            }});
            stationMarker.setMap(map);
        }}
        if (allMarkers.length > 0) {{
            map.setFitView(allMarkers.concat([stationMarker]), false, [80, 320, 80, 80]);
        }}
    }}

    function toggleAnimate() {{
        if (isAnimating) {{
            stopAnimate();
        }} else {{
            startAnimate();
        }}
    }}

    // ========== 标准MoveAnimation动画 ==========
    function startAnimate() {{
        if (currentFullPaths.length === 0) {{
            alert("当前没有可播放的路线");
            return;
        }}
        stopAnimate();
        isAnimating = true;
        document.getElementById('animateBtn').textContent = '⏹ 停止动画';
        document.getElementById('animateBtn').classList.add('stop');

        // 创建全局动画控制器
        moveAnimation = new AMap.MoveAnimation();

        currentFullPaths.forEach(item => {{
            const path = item.path;
            const color = item.color;
            if (!path || path.length < 2) return;

            // 转换为标准LngLat对象数组
            const lngLatPath = path.map(p => new AMap.LngLat(p[0], p[1]));

            // 每条路径3个流光，错开1.5秒出发
            for (let i = 0; i < 3; i++) {{
                setTimeout(() => {{
                    if (!isAnimating) return;
                    createFlowMarker(lngLatPath, color);
                }}, i * 1500);
            }}
        }});
    }}

    function createFlowMarker(path, color) {{
        const marker = new AMap.Marker({{
            map: map,
            position: path[0],
            zIndex: 500,
            content: `<div style="
                width: 18px;
                height: 18px;
                border-radius: 50%;
                background: ${{color}};
                box-shadow: 0 0 10px ${{color}}, 0 0 20px ${{color}};
                border: 3px solid #fff;
            "></div>`,
            offset: new AMap.Pixel(-9, -9)
        }});
        animateMarkers.push(marker);
        moveMarkerAlong(marker, path, color);
    }}

    function moveMarkerAlong(marker, path, color) {{
        if (!isAnimating) {{
            map.remove(marker);
            return;
        }}
        // 标准MoveAnimation调用：speed单位 米/秒，15m/s ≈ 54km/h
        moveAnimation.moveAlong(marker, path, {{
            speed: 15,
            easing: 'linear'
        }}, () => {{
            // 动画结束无缝循环
            if (isAnimating) {{
                moveMarkerAlong(marker, path, color);
            }}
        }});
    }}

    function stopAnimate() {{
        isAnimating = false;
        if (moveAnimation) {{
            try {{ moveAnimation.stopMove(); }} catch(e) {{}}
        }}
        animateMarkers.forEach(m => {{
            try {{ map.remove(m); }} catch(e) {{}}
        }});
        animateMarkers = [];
        moveAnimation = null;
        document.getElementById('animateBtn').textContent = '▶ 路线流动动画';
        document.getElementById('animateBtn').classList.remove('stop');
    }}

    function fitView() {{
        if (allMarkers.length > 0) {{
            map.setFitView(allMarkers.concat([stationMarker]), false, [80, 320, 80, 80]);
        }}
    }}

    function updatePanel() {{
        const typeVal = document.getElementById('shiftTypeSelect').value;
        const shiftVal = document.getElementById('shiftSelect').value;
        const roundVal = document.getElementById('roundSelect').value;

        let title = '';
        let vehicleCount = 0;
        let roundCount = 0;
        let pointCount = 0;
        let totalDemand = 0;
        let allStreets = new Set();

        let typeFiltered = allVehicles.filter(v =>
            typeVal === 'all' || v.shift_type === typeVal
        );

        if (shiftVal === 'all') {{
            if (typeVal === 'all') title = '全部班次总览';
            else if (typeVal === 'morning') title = '早班全部车辆';
            else title = '晚班全部车辆';
            vehicleCount = typeFiltered.length;
            typeFiltered.forEach(v => {{
                roundCount += v.rounds.length;
                v.rounds.forEach(r => {{
                    pointCount += r.point_count;
                    totalDemand += r.total_demand;
                    r.cover_streets.forEach(s => allStreets.add(s));
                }});
            }});
        }} else {{
            const vehicle = typeFiltered.find(v => v.vehicle_id === shiftVal);
            if (!vehicle) return;
            vehicleCount = 1;
            if (roundVal === 'all') {{
                title = vehicle.shift_name + ' 全部轮次';
                roundCount = vehicle.rounds.length;
                vehicle.rounds.forEach(r => {{
                    pointCount += r.point_count;
                    totalDemand += r.total_demand;
                    r.cover_streets.forEach(s => allStreets.add(s));
                }});
            }} else {{
                const round = vehicle.rounds.find(r => String(r.round_id) === String(roundVal));
                if (!round) return;
                title = vehicle.shift_name + ' · ' + round.round_name;
                roundCount = 1;
                pointCount = round.point_count;
                totalDemand = round.total_demand;
                round.cover_streets.forEach(s => allStreets.add(s));
            }}
        }}
        document.getElementById('panelTitle').textContent = title;
        document.getElementById('statVehicle').textContent = vehicleCount + ' 辆';
        document.getElementById('statRound').textContent = roundCount + ' 趟';
        document.getElementById('statPoint').textContent = pointCount + ' 个';
        document.getElementById('statDemand').textContent = totalDemand.toFixed(1) + ' 桶';
        document.getElementById('statStreet').textContent = Array.from(allStreets).join('、');
    }}

    window.onload = function() {{
        initSelects();
        renderRoutes();
        updatePanel();
    }};
</script>
</body>
</html>
    """
    with open(output_path, "w", encoding="utf-8") as f:
        f.write(html_content)
    print(f"✅ 可视化地图已生成：{output_path}")

def process_old_routes():
    """主入口：处理早晚班原始路单并输出所有文件"""
    output_dir = os.path.join(OUTPUT_DIR, "老收运路线")
    os.makedirs(output_dir, exist_ok=True)
    print("===== 处理早班原始路单 =====")
    morning_vehicles = process_single_shift_old('morning')
    export_old_ledger_excel(morning_vehicles, '早班', os.path.join(output_dir, "早班台账.xlsx"))
    print("\n===== 处理晚班原始路单 =====")
    evening_vehicles = process_single_shift_old('evening')
    export_old_ledger_excel(evening_vehicles, '晚班', os.path.join(output_dir, "晚班台账.xlsx"))
    generate_old_route_html(morning_vehicles, evening_vehicles, os.path.join(output_dir, "老收运路线可视化.html"))
    print(f"\n✅ 原始路单处理完成，文件仍保存至：{output_dir}")

if __name__ == "__main__":
    process_old_routes()
