# -*- coding:utf-8 -*-
"""环卫车辆路径规划 全局配置文件"""
import os
from dotenv import load_dotenv

# ====================== 基础路径与密钥加载 ======================
BASE_DIR = os.path.dirname(os.path.abspath(__file__))
# 从 .env 加载高德密钥（.env 含真实密钥，已被 .gitignore 忽略，不纳入版本管理）
load_dotenv(os.path.join(BASE_DIR, ".env"))

# ====================== 高德地图配置（密钥统一从 .env 读取） ======================
# Web 服务 Key 列表（驾车路径规划 distance/duration/polyline），多个 Key 多线程并发使用
AMAP_WEB_KEYS = [k.strip() for k in os.getenv("AMAP_WEB_KEYS", "").split(",") if k.strip()]
# 兼容旧变量名：取第一个 Web Key
AMAP_WEB_KEY = AMAP_WEB_KEYS[0] if AMAP_WEB_KEYS else ""
# JS API Key，用于 HTML 地图渲染
AMAP_JS_KEY = os.getenv("AMAP_JS_KEY", "")
AMAP_API_TIMEOUT = 15
AMAP_RETRY_TIMES = 3
AMAP_REQUEST_INTERVAL = 0.2  # 请求间隔，防止限流

# ====================== 业务基础参数 ======================
DEPOT_NAME = "上海虹腾环境保洁有限公司"
DEPOT_ADDR = "黄山路56号"
# 收运站GCJ‑02经纬度
DEPOT_LNG = 121.471771
DEPOT_LAT = 31.269132

VEHICLE_NUM_MORNING = 7  # 早班初始车辆数
VEHICLE_NUM_EVENING = 7    # 晚班初始车辆数
VEHICLE_MAX_CAPACITY = 40   # 车辆最大桶容量
VEHICLE_MAX_POINT_PER_VEHICLE = 120  # 单车总点位上限
ROUND_MAX_DURATION_MIN = 360      # 单轮作业最大时长(分钟)

# 三维均衡约束：车辆之间指标最大允许差异比例
BALANCE_RATIO_THRESHOLD = 0.15

# ====================== 可视化配置 ======================
# 路线配色列表（按轮次/车辆循环取用）
ROUTE_COLORS = [
    "#1e88e5",  # 蓝色
    "#43a047",  # 绿色
    "#f57c00",  # 橙色
    "#8e24aa",  # 紫色
    "#00acc1",  # 青色
    "#e53935",  # 红色
    "#6d4c41",  # 棕色
    "#ec407a",  # 粉色
    "#7cb342",  # 黄绿色
    "#3949ab",  # 深蓝色
]

# ====================== 文件路径配置 ======================
DATA_DIR = os.path.join(BASE_DIR, "data")
OUTPUT_DIR = os.path.join(BASE_DIR, "output")
MODEL_DIR = os.path.join(BASE_DIR, "models")
AMAP_CACHE_DIR = os.path.join(BASE_DIR, "amap_cache")

# 原始数据文件名
FILE_MORNING_ROUTE = "早班路单.xlsx"
FILE_MORNING_POINT = "早班-收运站及收运点位数据表.xlsx"
FILE_EVENING_ROUTE = "晚班路单.xlsx"
FILE_EVENING_POINT = "晚班-收运站及收运点位数据表.xlsx"
FILE_HIST_MORNING = "早班-居民区湿垃圾20260808-10.27.xlsx"
FILE_HIST_EVENING = "晚班-居民区湿垃圾20260808-10.27.xlsx"

# 自动创建目录
for _dir in [DATA_DIR, OUTPUT_DIR, MODEL_DIR, AMAP_CACHE_DIR]:
    os.makedirs(_dir, exist_ok=True)

# ====================== 深度学习指针网络参数 ======================
USE_DL_IF_ENOUGH_DATA = True
MIN_TRAIN_SAMPLE = 200  # 最少需要200条轮次样本，不足自动回退贪心
POINTER_EMB_DIM = 128
POINTER_HIDDEN_DIM = 256
TRAIN_EPOCHS = 80
LEARNING_RATE = 1e-4

# ====================== 启发式算法参数 ======================
OPT_2OPT_ITER = 200
LOCAL_SEARCH_MAX_ITER = 150
STREET_SPLIT_ENABLE = True  # 开启单轮单街道硬约束

# ========== DataLoader类版兼容变量别名（不要删除） ==========
# 点位底库文件路径
MORNING_POINTS_FILE = os.path.join(DATA_DIR, FILE_MORNING_POINT)
EVENING_POINTS_FILE = os.path.join(DATA_DIR, FILE_EVENING_POINT)
# 历史运营数据文件路径
MORNING_HISTORY_FILE = os.path.join(DATA_DIR, FILE_HIST_MORNING)
EVENING_HISTORY_FILE = os.path.join(DATA_DIR, FILE_HIST_EVENING)
# 单轮最小点位数（过滤过短序列用）
MIN_POINTS_PER_ROUND = 12
