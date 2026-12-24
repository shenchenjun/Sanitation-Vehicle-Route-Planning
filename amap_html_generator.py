# -*- coding:utf-8 -*-
"""交互式高德地图HTML生成代码：同街道同色、早晚班总筛选、真实道路轨迹、流畅流动动画、点位弹窗"""
import os
import json
import traceback
from concurrent.futures import ThreadPoolExecutor, as_completed
from config import OUTPUT_DIR, AMAP_JS_KEY, ROUTE_COLORS
from amap_route_client import AmapRouteClient
from time_constraint import match_point_constraint

os.makedirs(OUTPUT_DIR, exist_ok=True)


def decode_polyline_single(encoded_str, debug=True, max_debug_points=5):
    """
    【兼容备用】高德压缩Polyline解码（单段）
    仅当接口返回压缩编码格式时才会调用
    """
    if not encoded_str:
        if debug:
            print("  ⚠️ 单段解码：输入字符串为空")
        return []
    coords = []
    idx = 0
    str_len = len(encoded_str)
    lat = 0
    lng = 0
    if debug:
        print(f"\n  🔧 开始压缩格式单段解码，字符串总长度: {str_len}")
        print(f"  原始字符串前100字符: {encoded_str[:100]}")
    try:
        point_idx = 0
        while idx < str_len:
            # 解码纬度偏移量
            b = 0
            shift = 0
            result = 0
            while True:
                if idx >= str_len:
                    break
                char = encoded_str[idx]
                b = ord(char) - 63
                if debug and point_idx < max_debug_points:
                    print(f"    [纬度 字符] char='{char}', ord={ord(char)}, b={b}")
                idx += 1
                result |= (b & 0x1f) << shift
                shift += 5
                if b < 0x20:
                    break
            if result & 1:
                dlat = ~(result >> 1)
            else:
                dlat = result >> 1
            lat += dlat
            # 解码经度偏移量
            shift = 0
            result = 0
            while True:
                if idx >= str_len:
                    break
                char = encoded_str[idx]
                b = ord(char) - 63
                if debug and point_idx < max_debug_points:
                    print(f"    [经度 字符] char='{char}', ord={ord(char)}, b={b}")
                idx += 1
                result |= (b & 0x1f) << shift
                shift += 5
                if b < 0x20:
                    break
            if result & 1:
                dlng = ~(result >> 1)
            else:
                dlng = result >> 1
            lng += dlng
            real_lng = lng / 1000.0
            real_lat = lat / 1000.0
            coords.append([real_lng, real_lat])
            point_idx += 1
    except Exception as e:
        print(f"\n❌ 压缩格式解码异常: {str(e)}")
        return []
    return coords


def decode_full_polyline(polyline_str):
    """
    【修正版】完整轨迹解析
    自动识别格式：
    1. 明文格式（默认）：lng,lat;lng,lat 直接拆分（高德驾车API默认返回格式）
    2. 压缩编码格式：自动 fallback 到 Polyline 解码算法
    """
    if not polyline_str:
        print("  ⚠️ 输入polyline为空字符串")
        return []
    print("\n" + "=" * 70)
    print("🔍【Polyline解析】开始")
    print(f"  原始总长度: {len(polyline_str)} 字符")
    print(f"  原始前80字符: {polyline_str[:80]}")
    all_points = []
    # ========== 格式判断：包含逗号+分号 → 明文坐标格式 ==========
    if ',' in polyline_str and ';' in polyline_str:
        print("  📌 识别格式：明文坐标串（lng,lat;lng,lat）")
        try:
            point_strs = polyline_str.split(';')
            valid_count = 0
            for p_str in point_strs:
                if not p_str:
                    continue
                parts = p_str.split(',')
                if len(parts) != 2:
                    continue
                try:
                    lng = float(parts[0])
                    lat = float(parts[1])
                    all_points.append([lng, lat])
                    valid_count += 1
                except ValueError:
                    continue
            print(f"  ✅ 解析完成，共 {valid_count} 个有效坐标点")
        except Exception as e:
            print(f"  ❌ 明文解析异常: {str(e)}")
            return []
    # ==========  fallback：压缩编码格式 ==========
    else:
        print("  📌 识别格式：压缩编码Polyline")
        segments = polyline_str.split(";")
        print(f"  按分号分割后段数: {len(segments)} 段")
        for seg_idx, seg in enumerate(segments):
            if not seg:
                continue
            seg_points = decode_polyline_single(seg, debug=(seg_idx == 0), max_debug_points=3)
            if seg_points:
                all_points.extend(seg_points)
    # ========== 整体范围校验 ==========
    if all_points:
        lngs = [p[0] for p in all_points]
        lats = [p[1] for p in all_points]
        print("\n📊【解析结果校验】")
        print(f"  总坐标点数: {len(all_points)}")
        print(f"  经度范围: [{min(lngs):.6f}, {max(lngs):.6f}]")
        print(f"  纬度范围: [{min(lats):.6f}, {max(lats):.6f}]")
        if min(lngs) < 73 or max(lngs) > 135 or min(lats) < 18 or max(lats) > 54:
            print("  ⚠️  警告：坐标范围超出中国大致范围")
        else:
            print("  ✅ 坐标范围在中国境内，正常")
        print("=" * 70 + "\n")
    else:
        print("\n❌ 解析后无有效坐标")
        print("=" * 70 + "\n")
    return all_points


def generate_amap_html(vehicles_morning, vehicles_evening, depot):
    amap_client = AmapRouteClient()
    print("=" * 60)
    print("正在获取真实道路轨迹，生成可视化地图...")
    print(f"场站基准坐标：lng={depot.lng}, lat={depot.lat}")
    # ========== 场站信息 ==========
    station_info = {
        "id": "station",
        "name": depot.name,
        "address": depot.address,
        "street": "场站",
        "lng": depot.lng,
        "lat": depot.lat,
        "type": "station"
    }
    all_vehicles = []
    traj_cache = {}

    # ========== 第一步：收集所有路段任务 ==========
    tasks = []
    task_index = 0
    # 收集早班路段
    for v_idx, vehicle in enumerate(vehicles_morning, 1):
        for r_idx, r in enumerate(vehicle["rounds"], 1):
            round_points = []
            seq = 0
            point = station_info.copy()
            point["seq"] = 0
            round_points.append(point)
            for p in r.points:
                seq += 1
                point = {
                    "id": f"m_{v_idx}_{r_idx}_{seq}",
                    "name": p.name,
                    "address": p.address,
                    "street": p.street,
                    "lng": p.lng,
                    "lat": p.lat,
                    "demand": round(p.bin_num, 2),
                    "seq": seq
                }
                # 追加时间约束标记
                cons = match_point_constraint(p, "morning")
                if cons:
                    point["timeConstraint"] = True
                    if cons["type"] == "forbidden_interval":
                        point["timeConstraintText"] = f"禁止作业：{cons['forbidden_start']}-{cons['forbidden_end']}"
                    elif cons["type"] == "latest_finish":
                        point["timeConstraintText"] = f"最晚完成：{cons['deadline']}"
                    elif cons["type"] == "earliest_start":
                        point["timeConstraintText"] = f"最早开始：{cons['earliest_time']}"
                else:
                    point["timeConstraint"] = False
                    point["timeConstraintText"] = ""
                round_points.append(point)
            for i in range(len(round_points) - 1):
                start_p = round_points[i]
                end_p = round_points[i + 1]
                key_str = f"{start_p['lng']:.6f},{start_p['lat']:.6f}_{end_p['lng']:.6f},{end_p['lat']:.6f}"
                tasks.append({
                    "cache_key": key_str,
                    "start": start_p,
                    "end": end_p,
                    "key_idx": task_index % amap_client.key_count
                })
                task_index += 1
    # 收集晚班路段
    for v_idx, vehicle in enumerate(vehicles_evening, 1):
        for r_idx, r in enumerate(vehicle["rounds"], 1):
            round_points = []
            seq = 0
            point = station_info.copy()
            point["seq"] = 0
            round_points.append(point)
            for p in r.points:
                seq += 1
                point = {
                    "id": f"e_{v_idx}_{r_idx}_{seq}",
                    "name": p.name,
                    "address": p.address,
                    "street": p.street,
                    "lng": p.lng,
                    "lat": p.lat,
                    "demand": round(p.bin_num, 2),
                    "seq": seq
                }
                # 追加时间约束标记
                cons = match_point_constraint(p, "evening")
                if cons:
                    point["timeConstraint"] = True
                    if cons["type"] == "forbidden_interval":
                        point["timeConstraintText"] = f"禁止作业：{cons['forbidden_start']}-{cons['forbidden_end']}"
                    elif cons["type"] == "latest_finish":
                        point["timeConstraintText"] = f"最晚完成：{cons['deadline']}"
                    elif cons["type"] == "earliest_start":
                        point["timeConstraintText"] = f"最早开始：{cons['earliest_time']}"
                else:
                    point["timeConstraint"] = False
                    point["timeConstraintText"] = ""
                round_points.append(point)
            for i in range(len(round_points) - 1):
                start_p = round_points[i]
                end_p = round_points[i + 1]
                key_str = f"{start_p['lng']:.6f},{start_p['lat']:.6f}_{end_p['lng']:.6f},{end_p['lat']:.6f}"
                tasks.append({
                    "cache_key": key_str,
                    "start": start_p,
                    "end": end_p,
                    "key_idx": task_index % amap_client.key_count
                })
                task_index += 1
    total_segments = len(tasks)
    print(f"\n共需处理 {total_segments} 段道路轨迹，{amap_client.key_count} 线程并发...")

    # ========== 第二步：多线程并发请求轨迹 ==========
    processed = 0
    last_report = 0
    empty_count = 0
    decode_fail_count = 0
    fallback_count = 0
    with ThreadPoolExecutor(max_workers=amap_client.key_count) as executor:
        futures = {}
        for task in tasks:
            cache_key = task["cache_key"]
            if cache_key in traj_cache:
                processed += 1
                continue
            future = executor.submit(
                amap_client.query_pair,
                task["start"]["lng"], task["start"]["lat"],
                task["end"]["lng"], task["end"]["lat"],
                task["key_idx"],
                need_polyline=True
            )
            futures[future] = cache_key
        for future in as_completed(futures):
            cache_key = futures[future]
            task = next((t for t in tasks if t["cache_key"] == cache_key), None)
            fallback_path = []
            if task:
                fallback_path = [
                    [task["start"]["lng"], task["start"]["lat"]],
                    [task["end"]["lng"], task["end"]["lat"]]
                ]
            try:
                res = future.result()
                polyline_str = res.get("polyline", "")
                if not polyline_str:
                    empty_count += 1
                    traj_cache[cache_key] = fallback_path
                    fallback_count += 1
                else:
                    path = decode_full_polyline(polyline_str)
                    if not path:
                        decode_fail_count += 1
                        traj_cache[cache_key] = fallback_path
                        fallback_count += 1
                    else:
                        traj_cache[cache_key] = path
            except Exception as e:
                print(f"❌ 路段请求异常: {str(e)}")
                traj_cache[cache_key] = fallback_path
                fallback_count += 1
            processed += 1
            if processed - last_report >= 20:
                pct = processed * 100 // total_segments
                print(
                    f"  进度: {processed}/{total_segments} ({pct}%) | 空轨迹:{empty_count} | 解码失败:{decode_fail_count} | 兜底:{fallback_count}")
                last_report = processed
    print(f"\n📊 轨迹处理汇总：")
    print(f"  总路段数: {total_segments}")
    print(f"  空轨迹数: {empty_count}")
    print(f"  解码失败数: {decode_fail_count}")
    print(f"  直线兜底数: {fallback_count}")
    print(f"✅ 所有道路轨迹处理完成")
    print("=" * 60)

    # ========== 统一街道颜色映射（跨班次一致） ==========
    all_street_set = set()
    for v in vehicles_morning + vehicles_evening:
        for r in v["rounds"]:
            streets = str(r.street).split('、')
            for s in streets:
                if s and s != 'None':
                    all_street_set.add(s)
    all_streets = sorted(list(all_street_set))
    street_color_map = {}
    for idx, street in enumerate(all_streets):
        street_color_map[street] = ROUTE_COLORS[idx % len(ROUTE_COLORS)]

    # ========== 第三步：组装早班数据 ==========
    for v_idx, vehicle in enumerate(vehicles_morning, 1):
        shift_name = f"早班{v_idx}"
        rounds = []
        for r_idx, r in enumerate(vehicle["rounds"], 1):
            round_points = []
            seq = 0
            point = station_info.copy()
            point["seq"] = 0
            round_points.append(point)
            for p in r.points:
                seq += 1
                point = {
                    "id": f"m_{v_idx}_{r_idx}_{seq}",
                    "name": p.name,
                    "address": p.address,
                    "street": p.street,
                    "lng": p.lng,
                    "lat": p.lat,
                    "demand": round(p.bin_num, 2),
                    "seq": seq
                }
                # 时间约束标记
                cons = match_point_constraint(p, "morning")
                if cons:
                    point["timeConstraint"] = True
                    if cons["type"] == "forbidden_interval":
                        point["timeConstraintText"] = f"禁止作业：{cons['forbidden_start']}-{cons['forbidden_end']}"
                    elif cons["type"] == "latest_finish":
                        point["timeConstraintText"] = f"最晚完成：{cons['deadline']}"
                    elif cons["type"] == "earliest_start":
                        point["timeConstraintText"] = f"最早开始：{cons['earliest_time']}"
                else:
                    point["timeConstraint"] = False
                    point["timeConstraintText"] = ""
                round_points.append(point)
            segments = []
            for i in range(len(round_points) - 1):
                start_p = round_points[i]
                end_p = round_points[i + 1]
                key_str = f"{start_p['lng']:.6f},{start_p['lat']:.6f}_{end_p['lng']:.6f},{end_p['lat']:.6f}"
                segments.append(traj_cache.get(key_str, [
                    [start_p["lng"], start_p["lat"]],
                    [end_p["lng"], end_p["lat"]]
                ]))
            print(f"早班{v_idx}第{r_idx}轮: {len(segments)}段路线，共{sum(len(s) for s in segments)}个坐标点")
            cover_streets = list({p["street"] for p in round_points if p["id"] != "station"})
            main_street = str(r.street).split('、')[0]
            round_color = street_color_map.get(main_street, ROUTE_COLORS[0])
            rounds.append({
                "round_id": r_idx,
                "round_name": f"第{r_idx}轮",
                "points": round_points,
                "segments": segments,
                "point_count": seq,
                "total_demand": r.total_bin,
                "cover_streets": cover_streets,
                "color": round_color
            })
        all_vehicles.append({
            "vehicle_id": f"morning_{v_idx}",
            "shift_name": shift_name,
            "shift_type": "morning",
            "color": ROUTE_COLORS[(v_idx - 1) % len(ROUTE_COLORS)],
            "rounds": rounds
        })

    # ========== 第四步：组装晚班数据 ==========
    for v_idx, vehicle in enumerate(vehicles_evening, 1):
        shift_name = f"晚班{v_idx}"
        rounds = []
        for r_idx, r in enumerate(vehicle["rounds"], 1):
            round_points = []
            seq = 0
            point = station_info.copy()
            point["seq"] = 0
            round_points.append(point)
            for p in r.points:
                seq += 1
                point = {
                    "id": f"e_{v_idx}_{r_idx}_{seq}",
                    "name": p.name,
                    "address": p.address,
                    "street": p.street,
                    "lng": p.lng,
                    "lat": p.lat,
                    "demand": round(p.bin_num, 2),
                    "seq": seq
                }
                # 时间约束标记
                cons = match_point_constraint(p, "evening")
                if cons:
                    point["timeConstraint"] = True
                    if cons["type"] == "forbidden_interval":
                        point["timeConstraintText"] = f"禁止作业：{cons['forbidden_start']}-{cons['forbidden_end']}"
                    elif cons["type"] == "latest_finish":
                        point["timeConstraintText"] = f"最晚完成：{cons['deadline']}"
                    elif cons["type"] == "earliest_start":
                        point["timeConstraintText"] = f"最早开始：{cons['earliest_time']}"
                else:
                    point["timeConstraint"] = False
                    point["timeConstraintText"] = ""
                round_points.append(point)
            segments = []
            for i in range(len(round_points) - 1):
                start_p = round_points[i]
                end_p = round_points[i + 1]
                key_str = f"{start_p['lng']:.6f},{start_p['lat']:.6f}_{end_p['lng']:.6f},{end_p['lat']:.6f}"
                segments.append(traj_cache.get(key_str, [
                    [start_p["lng"], start_p["lat"]],
                    [end_p["lng"], end_p["lat"]]
                ]))
            cover_streets = list({p["street"] for p in round_points if p["id"] != "station"})
            main_street = str(r.street).split('、')[0]
            round_color = street_color_map.get(main_street, ROUTE_COLORS[0])
            rounds.append({
                "round_id": r_idx,
                "round_name": f"第{r_idx}轮",
                "points": round_points,
                "segments": segments,
                "point_count": seq,
                "total_demand": r.total_bin,
                "cover_streets": cover_streets,
                "color": round_color
            })
        all_vehicles.append({
            "vehicle_id": f"evening_{v_idx}",
            "shift_name": shift_name,
            "shift_type": "evening",
            "color": ROUTE_COLORS[(v_idx - 1 + len(vehicles_morning)) % len(ROUTE_COLORS)],
            "rounds": rounds
        })

    # ========== 完整HTML页面 ==========
    html_content = f"""
<!DOCTYPE html>
<html lang="zh-CN">
<head>
    <meta charset="UTF-8">
    <meta name="viewport" content="width=device-width, initial-scale=1.0">
    <title>早晚班湿垃圾收运路线总览地图</title>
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

    // ========== 修复：标准MoveAnimation动画 ==========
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
    # 写入HTML文件
    output_path = os.path.join(OUTPUT_DIR, "早晚班收运路线总览地图.html")
    with open(output_path, "w", encoding="utf-8") as f:
        f.write(html_content)
    print(f"\n✅ 可视化HTML生成完毕：{output_path}")
