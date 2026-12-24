# -*- coding:utf-8 -*-
"""结果导出模块：路单excel、台账、过滤点位清单、时间约束备注自动追加、时长三列拆分、距离单位修正"""
import os
import pandas as pd
from config import *
from time_constraint import match_point_constraint, JOB_TIME_BASE, JOB_TIME_PER_BIN


def export_vehicle_schedule(vehicles, shift_name, output_file):
    """导出排班路单excel，时长拆分为：行驶时长、收运时长、总作业时长"""
    rows = []
    shift_type = shift_name.replace('早班', 'morning').replace('晚班', 'evening')
    for car_idx, veh in enumerate(vehicles):
        car_no = f"{shift_name}{car_idx + 1}"
        round_idx = 1
        for r in veh["rounds"]:
            # 分项计算时长
            drive_min = round(r.total_time / 60, 2)  # 纯行驶时长（秒转分钟）
            collect_min = round(sum(JOB_TIME_BASE + p.bin_num * JOB_TIME_PER_BIN for p in r.points), 2)  # 收运作业时长
            total_min = round(drive_min + collect_min, 2)  # 总作业时长
            # 轮次汇总行
            rows.append({
                "班次": shift_name,
                "车辆编号": car_no,
                "轮次": round_idx,
                "类型": "轮次汇总行",
                "点位名称": "---轮次汇总---",
                "所属街道": r.street,
                "收运桶数": r.total_bin,
                "行驶距离(m)": r.total_distance,
                "行驶时长(分钟)": drive_min,
                "收运时长(分钟)": collect_min,
                "总作业时长(分钟)": total_min,
                "点位地址": "",
                "备注": ""
            })
            # 点位明细行
            for p in r.points:
                # 匹配时间约束，生成额外备注
                cons = match_point_constraint(p, shift_type)
                remark_extra = ""
                if cons:
                    if cons["type"] == "forbidden_interval":
                        remark_extra = f"避开{cons['forbidden_start']}-{cons['forbidden_end']}"
                    elif cons["type"] == "latest_finish":
                        remark_extra = f"{cons['deadline']}前完成"
                    elif cons["type"] == "earliest_start":
                        remark_extra = f"{cons['earliest_time']}后开始"
                # 拼接原始备注 + 时间约束备注
                full_remark = str(p.remark) if p.remark and str(p.remark) != 'nan' else ""
                if remark_extra:
                    if full_remark:
                        full_remark += " " + remark_extra
                    else:
                        full_remark = remark_extra
                rows.append({
                    "班次": shift_name,
                    "车辆编号": car_no,
                    "轮次": round_idx,
                    "类型": "点位",
                    "点位名称": p.name,
                    "所属街道": p.street,
                    "收运桶数": p.bin_num,
                    "行驶距离(m)": "",
                    "行驶时长(分钟)": "",
                    "收运时长(分钟)": "",
                    "总作业时长(分钟)": "",
                    "点位地址": p.address,
                    "备注": full_remark
                })
            round_idx += 1
    df = pd.DataFrame(rows)
    df.to_excel(output_file, index=False, engine="openpyxl")
    print(f"路单已导出 {output_file}")


def export_filter_point_list(filter_point_list, output_file):
    """导出过滤点位清单"""
    df = pd.DataFrame([{
        "点位名称": p.name,
        "所属街道": p.street,
        "地址": p.address,
        "收运桶数": p.bin_num,
        "备注": p.remark
    } for p in filter_point_list])
    df.to_excel(output_file, index=False)
    print(f"过滤点位清单导出 {output_file}")


def export_summary_ledger(vehicles, shift_name, output_file):
    """导出车辆汇总台账，时长拆分为：总行驶、总收运、总作业；距离单位修正为公里；新增总计行；新增平均装载率"""
    ledger_rows = []
    for car_idx, veh in enumerate(vehicles):
        car_no = f"{shift_name}{car_idx + 1}"
        round_cnt = len(veh["rounds"])
        point_total = sum(len(r.points) for r in veh["rounds"])
        # 分项计算总时长
        total_drive_min = round(veh["sum_time"] / 60, 2)  # 总行驶时长
        total_collect_min = 0  # 总收运作业时长
        for r in veh["rounds"]:
            for p in r.points:
                total_collect_min += JOB_TIME_BASE + p.bin_num * JOB_TIME_PER_BIN
        total_collect_min = round(total_collect_min, 2)
        total_work_min = round(total_drive_min + total_collect_min, 2)  # 总作业时长

        # ========== 新增：计算单车平均装载率 ==========
        if round_cnt > 0:
            avg_load_rate = round((veh["sum_bin"] / (round_cnt * VEHICLE_MAX_CAPACITY)) * 100, 2)
        else:
            avg_load_rate = 0.0

        # 收集该车所有覆盖街道
        street_set = set()
        for r in veh["rounds"]:
            for p in r.points:
                if hasattr(p, "street") and p.street:
                    street_set.add(p.street)
        street_str = "、".join(sorted(street_set))
        ledger_rows.append({
            "班次": shift_name,
            "车辆编号": car_no,
            "轮次总数": round_cnt,
            "点位总数量": point_total,
            "总桶数": veh["sum_bin"],
            "平均装载率(%)": avg_load_rate,  # 新增列
            "总行驶距离(km)": round(veh["sum_dist"] / 1000, 2),
            "总行驶时长(分钟)": total_drive_min,
            "总收运时长(分钟)": total_collect_min,
            "总作业时长(分钟)": total_work_min,
            "所属街道": street_str
        })

    # ========== 新增：总计行平均装载率 ==========
    total_round = sum(len(v["rounds"]) for v in vehicles)
    total_point = sum(sum(len(r.points) for r in v["rounds"]) for v in vehicles)
    total_bin = sum(v["sum_bin"] for v in vehicles)
    total_dist_km = round(sum(v["sum_dist"] for v in vehicles) / 1000, 2)
    total_drive = round(sum(v["sum_time"] for v in vehicles) / 60, 2)
    total_collect = 0
    all_streets = set()
    for v in vehicles:
        for r in v["rounds"]:
            for p in r.points:
                total_collect += JOB_TIME_BASE + p.bin_num * JOB_TIME_PER_BIN
                if hasattr(p, "street") and p.street:
                    all_streets.add(p.street)
    total_collect = round(total_collect, 2)
    total_work = round(total_drive + total_collect, 2)
    all_street_str = "、".join(sorted(all_streets))

    # 班次整体平均装载率
    if total_round > 0:
        total_avg_load_rate = round((total_bin / (total_round * VEHICLE_MAX_CAPACITY)) * 100, 2)
    else:
        total_avg_load_rate = 0.0

    ledger_rows.append({
        "班次": "总计",
        "车辆编号": "",
        "轮次总数": total_round,
        "点位总数量": total_point,
        "总桶数": round(total_bin, 2),
        "平均装载率(%)": total_avg_load_rate,  # 新增列
        "总行驶距离(km)": total_dist_km,
        "总行驶时长(分钟)": total_drive,
        "总收运时长(分钟)": total_collect,
        "总作业时长(分钟)": total_work,
        "所属街道": all_street_str
    })

    df_ledger = pd.DataFrame(ledger_rows)
    df_ledger.to_excel(output_file, index=False)
    print(f"车辆台账导出 {output_file}")


def export_all_result(morning_vehicles, evening_vehicles, filter_morning, filter_evening):
    """统一导出所有结果文件"""
    fp_morning_schedule = os.path.join(OUTPUT_DIR, "早班_生成路单.xlsx")
    fp_morning_ledger = os.path.join(OUTPUT_DIR, "早班_车辆台账.xlsx")
    fp_evening_schedule = os.path.join(OUTPUT_DIR, "晚班_生成路单.xlsx")
    fp_evening_ledger = os.path.join(OUTPUT_DIR, "晚班_车辆台账.xlsx")
    fp_filter_morning = os.path.join(OUTPUT_DIR, "早班_过滤点位清单.xlsx")
    fp_filter_evening = os.path.join(OUTPUT_DIR, "晚班_过滤点位清单.xlsx")
    export_vehicle_schedule(morning_vehicles, "早班", fp_morning_schedule)
    export_summary_ledger(morning_vehicles, "早班", fp_morning_ledger)
    export_vehicle_schedule(evening_vehicles, "晚班", fp_evening_schedule)
    export_summary_ledger(evening_vehicles, "晚班", fp_evening_ledger)
    export_filter_point_list(filter_morning, fp_filter_morning)
    export_filter_point_list(filter_evening, fp_filter_evening)


# ====================== 优化前后对比.xlsx ======================
def build_compare_metrics(total_dist_m, total_drive_sec, total_collect_min, total_bin, total_round):
    """从原始累加值构建对比指标（优化前用），口径与台账完全一致"""
    total_work_min = total_drive_sec / 60.0 + total_collect_min
    load_rate = (total_bin / (total_round * VEHICLE_MAX_CAPACITY) * 100) if total_round > 0 else 0.0
    return {
        "总行驶距离（km）": round(total_dist_m / 1000.0, 2),
        "总作业时长（分钟）": round(total_work_min, 2),
        "平均装载率（%）": round(load_rate, 2),
    }


def calc_vehicle_compare_metrics(vehicles):
    """从标准车辆列表计算对比指标（优化后用）：总距离、总作业时长(行驶+收运)、平均装载率"""
    total_dist_m = 0
    total_drive_sec = 0
    total_collect_min = 0.0
    total_bin = 0.0
    total_round = 0
    for veh in vehicles:
        for r in veh["rounds"]:
            total_round += 1
            total_dist_m += r.total_distance
            total_drive_sec += r.total_time
            total_bin += r.total_bin
            for p in r.points:
                total_collect_min += JOB_TIME_BASE + p.bin_num * JOB_TIME_PER_BIN
    return build_compare_metrics(total_dist_m, total_drive_sec, total_collect_min, total_bin, total_round)


def read_old_ledger_metrics(ledger_path):
    """读取老收运路线台账：返回(总班次, 总计行3指标)。总班次=数据行(车辆)数量"""
    df = pd.read_excel(ledger_path)
    total_shift = int((df["班次"] != "总计").sum())
    total_row = df[df["班次"] == "总计"].iloc[0]
    # 老台账列名为半角括号，统一映射为对比表的全角括号列名
    metrics = {
        "总行驶距离（km）": round(float(total_row["总行驶距离(km)"]), 2),
        "总作业时长（分钟）": round(float(total_row["总作业时长(分钟)"]), 2),
        "平均装载率（%）": round(float(total_row["平均装载率(%)"]), 2),
    }
    return total_shift, metrics


def export_before_after_comparison(morning_veh, evening_veh, old_ledger_dir, output_file):
    """导出优化前后对比.xlsx：优化前取老台账总计行，优化后取车辆计算；含总班次列，第一列表头为空"""
    # 优化前：老收运路线文件夹下的台账总计行
    mor_shift, mor_before = read_old_ledger_metrics(os.path.join(old_ledger_dir, "早班台账.xlsx"))
    eve_shift, eve_before = read_old_ledger_metrics(os.path.join(old_ledger_dir, "晚班台账.xlsx"))
    # 优化后：算法输出车辆
    mor_after = calc_vehicle_compare_metrics(morning_veh)
    eve_after = calc_vehicle_compare_metrics(evening_veh)

    rows = [
        {"方案": "优化前早班", "总班次": mor_shift, **mor_before},
        {"方案": "优化后早班", "总班次": len(morning_veh), **mor_after},
        {"方案": "优化前晚班", "总班次": eve_shift, **eve_before},
        {"方案": "优化后晚班", "总班次": len(evening_veh), **eve_after},
    ]
    df = pd.DataFrame(rows)
    df = df.rename(columns={"方案": ""})
    df = df[["", "总班次", "总行驶距离（km）", "总作业时长（分钟）", "平均装载率（%）"]]
    df.to_excel(output_file, index=False)
    print(f"优化前后对比导出 {output_file}")
