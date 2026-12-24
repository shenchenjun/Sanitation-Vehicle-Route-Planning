# -*- coding:utf-8 -*-
"""主入口程序：路径规划、结果导出、优化前后对比"""
import os
import pandas as pd
from data_loader import DataLoader
from amap_route_client import AmapRouteClient, mock_build_matrix
from deep_learning_solver import DLSolverWrapper
from heuristic_optimizer import HeuristicOptimizer
from result_exporter import (
    export_all_result,
    build_compare_metrics,
    calc_vehicle_compare_metrics,
    export_before_after_comparison,
)
from time_constraint import JOB_TIME_BASE, JOB_TIME_PER_BIN
from amap_html_generator import generate_amap_html
from config import *
# ========== 新增：导入老路单处理函数 ==========
from old_route_processor import process_old_routes


def run_single_shift(point_list, shift_type: str):
    """执行单个班次规划，固定使用配置的车辆数"""
    print(f"\n==========开始处理 {shift_type} 班次 ==========")

    # 构建场站伪对象
    class DepotPointObj:
        pass
    depot_obj = DepotPointObj()
    depot_obj.lng = DEPOT_LNG
    depot_obj.lat = DEPOT_LAT
    depot_obj.name = DEPOT_NAME
    depot_obj.address = DEPOT_ADDR
    depot_obj.bin_num = 0

    print("正在构建距离时间矩阵，如配置真实高德key将调用API，调试使用mock模拟矩阵")
    use_mock = False
    if use_mock:
        dist_mat, time_mat = mock_build_matrix(point_list, depot_obj)
    else:
        amap_client = AmapRouteClient()
        dist_mat, time_mat = amap_client.build_distance_time_matrix(point_list, depot_obj)

    # 点位绑定矩阵索引：0=depot，后续依次点位
    for idx, p in enumerate(point_list):
        p._idx = idx + 1
    depot_obj._idx = 0

    # 计算原始路单基准
    print("正在计算原始人工路单基准指标...")
    from heuristic_optimizer import calc_route_cost
    name_map = {p.name: p for p in point_list}
    if shift_type == "morning":
        file_path = os.path.join(DATA_DIR, FILE_MORNING_ROUTE)
    else:
        file_path = os.path.join(DATA_DIR, FILE_EVENING_ROUTE)
    df = pd.read_excel(file_path, sheet_name="Sheet1")
    route_groups = df.groupby("班次")
    total_dist = 0.0
    total_time = 0.0
    total_bin = 0.0
    total_collect = 0.0
    vehicle_count = 0
    for route_name, group in route_groups:
        group_sorted = group.sort_values("序号")
        route_points = []
        for _, row in group_sorted.iterrows():
            point_name = str(row["收运点位名称"]).strip()
            if point_name in name_map:
                route_points.append(name_map[point_name])
        if len(route_points) < 2:
            continue
        vehicle_count += 1
        cost = calc_route_cost(route_points, dist_mat, time_mat, depot_idx=0)
        total_dist += cost["dist"]
        total_time += cost["time"]
        total_bin += cost["bin"]
        total_collect += sum(JOB_TIME_BASE + p.bin_num * JOB_TIME_PER_BIN for p in route_points)
    # 优化前基准：每车固定3轮，总轮数=车辆数×3，口径与台账一致
    stats_before = build_compare_metrics(
        total_dist, total_time, total_collect, total_bin, vehicle_count * 3
    )

    # 指针网络封装：在单街道/单轮内部排序，模型缺失时优化器内部自动回退最近邻
    dl_wrapper = DLSolverWrapper()
    if dl_wrapper.ensure_loaded():
        print("已加载指针网络，将在单街道/单轮内部用DL生成访问顺序")
    else:
        print("未找到指针网络模型，单轮排序回退最近邻（可先运行 train_model.py 训练）")

    # 完整优化
    vehicle_num = VEHICLE_NUM_MORNING if shift_type == "morning" else VEHICLE_NUM_EVENING
    print(f"固定车辆数：{vehicle_num} 辆，开始路径优化与负载均衡")
    opt = HeuristicOptimizer(dist_mat, time_mat, [depot_obj] + point_list, shift_type, dl_sorter=dl_wrapper)
    vehicle_result = opt.run_full_pipeline(point_list, vehicle_num)

    # 约束校验
    err = opt.hard_constraint_check(vehicle_result)
    if len(err) > 0:
        print("\n=====约束校验警告=====")
        for e in err:
            print(e)
    else:
        print(f"✅ {vehicle_num} 辆车全部满足约束条件")

    stats_after = calc_vehicle_compare_metrics(vehicle_result)

    print(f"\n📊 {shift_type} 优化效果（{vehicle_num}辆车）：")
    print(f"  总行驶距离：{stats_before['总行驶距离（km）']} km → {stats_after['总行驶距离（km）']} km")
    print(f"  平均装载率：{stats_before['平均装载率（%）']} % → {stats_after['平均装载率（%）']} %")
    print(f"  总作业时长：{stats_before['总作业时长（分钟）']} 分钟 → {stats_after['总作业时长（分钟）']} 分钟")
    dist_rate = (1 - stats_after['总行驶距离（km）'] / stats_before['总行驶距离（km）']) * 100
    print(f"  距离优化率：{dist_rate:.2f}%")

    return vehicle_result, depot_obj, stats_before, stats_after


def main():
    # 加载数据
    print("正在加载早班点位数据...")
    loader_morning = DataLoader("morning")
    morning_points, _ = loader_morning.load_points()
    for p in morning_points:
        p.bin_num = p.buckets

    print("正在加载晚班点位数据...")
    loader_evening = DataLoader("evening")
    evening_points, _ = loader_evening.load_points()
    for p in evening_points:
        p.bin_num = p.buckets

    # 运行早班
    morning_veh, depot_obj, mor_before, mor_after = run_single_shift(morning_points, shift_type="morning")

    # 运行晚班
    evening_veh, _, eve_before, eve_after = run_single_shift(evening_points, shift_type="evening")

    # 导出excel
    export_all_result(morning_veh, evening_veh, filter_morning=[], filter_evening=[])

    # 生成早晚班合并HTML地图
    generate_amap_html(morning_veh, evening_veh, depot_obj)

    # ========== 生成老收运路线文件（含台账，对比表需读取） ==========
    print("\n===== 生成原始路单可视化与台账 =====")
    process_old_routes()

    # 导出优化前后对比（优化前数据取自老收运路线台账总计行）
    old_ledger_dir = os.path.join(OUTPUT_DIR, "老收运路线")
    fp_compare = os.path.join(OUTPUT_DIR, "优化前后对比.xlsx")
    export_before_after_comparison(morning_veh, evening_veh, old_ledger_dir, fp_compare)

    print("\n全部任务执行完成，输出文件查看output文件夹")


if __name__ == "__main__":
    main()
