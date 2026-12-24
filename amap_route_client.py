# -*- coding:utf-8 -*-
"""高德驾车路径规划API客户端 - 多线程并发版（支持任意数量Key + 点位进出路径约束）"""
import json
import os
import time
import hashlib
import requests
from concurrent.futures import ThreadPoolExecutor, as_completed
from threading import Lock
from config import *
# ========== 新增：导入路径约束模块 ==========
from road_constraint import get_point_route_coord


def get_coord_hash(lnglat_list):
    """坐标列表hash用于缓存key"""
    s = json.dumps(lnglat_list, sort_keys=True)
    return hashlib.md5(s.encode("utf-8")).hexdigest()


class AmapCache:
    def __init__(self, cache_dir):
        self.cache_dir = cache_dir
        os.makedirs(cache_dir, exist_ok=True)
        self._lock = Lock()

    def get(self, cache_key):
        fp = os.path.join(self.cache_dir, f"{cache_key}.json")
        if os.path.exists(fp):
            with open(fp, "r", encoding="utf-8") as f:
                return json.load(f)
        return None

    def set(self, cache_key, data):
        fp = os.path.join(self.cache_dir, f"{cache_key}.json")
        with self._lock:
            with open(fp, "w", encoding="utf-8") as f:
                json.dump(data, f, ensure_ascii=False, indent=2)


class AmapRouteClient:
    def __init__(self):
        # ========== 多 Key 配置：统一从 .env 读取（config.AMAP_WEB_KEYS） ==========
        self.api_keys = [k for k in AMAP_WEB_KEYS if k]
        if not self.api_keys:
            print("⚠️  未配置有效高德Key，请在 .env 中填写 AMAP_WEB_KEYS（参考 .env.example）")
        self.key_count = len(self.api_keys)
        self.cache = AmapCache(AMAP_CACHE_DIR)
        self._key_locks = [Lock() for _ in range(self.key_count)]
        self.query_count = 0
        self.cache_hit_count = 0
        self._count_lock = Lock()

    def _request_single(self, origin_lng, origin_lat, dest_lng, dest_lat, key_idx):
        """单个线程执行一次请求，绑定指定Key"""
        key = self.api_keys[key_idx]
        url = "https://restapi.amap.com/v3/direction/driving"
        params = {
            "origin": f"{origin_lng},{origin_lat}",
            "destination": f"{dest_lng},{dest_lat}",
            "key": key,
            "output": "json",
            "extensions": "all"
        }
        for attempt in range(AMAP_RETRY_TIMES):
            try:
                resp = requests.get(url, params=params, timeout=AMAP_API_TIMEOUT)
                time.sleep(0.4)
                j = resp.json()
                if j.get("status") == "1":
                    paths = j.get("route", {}).get("paths", [])
                    if paths:
                        return paths[0]
                    else:
                        return None
                else:
                    infocode = j.get("infocode", "")
                    if infocode in ["10001", "10002", "10003",
                                    "USER_DAILY_QUERY_OVER_LIMIT",
                                    "MONTHLY_QUERY_OVER_LIMIT"]:
                        print(f"⚠️  第{key_idx + 1}个Key配额用完/无效: {j.get('info')}")
                        return None
                    time.sleep(0.5 * (attempt + 1))
            except Exception:
                time.sleep(0.5 * (attempt + 1))
        return None

    def _extract_full_polyline(self, path_obj):
        """提取完整路径polyline：优先顶层，为空则拼接steps分步轨迹"""
        # 优先用顶层完整轨迹（高德官方标准字段）
        top_poly = path_obj.get("polyline", "")
        if top_poly:
            print(f"  📥 轨迹来源：顶层polyline，长度: {len(top_poly)} 字符")
            return top_poly
        # 顶层为空，降级拼接steps里的分步轨迹
        steps = path_obj.get("steps", [])
        if not steps:
            print("  ⚠️  无顶层polyline且无steps，返回空轨迹")
            return ""
        poly_list = []
        valid_step = 0
        for step in steps:
            step_poly = step.get("polyline", "")
            if step_poly:
                poly_list.append(step_poly)
                valid_step += 1
        full_poly = ";".join(poly_list)
        print(f"  📥  轨迹来源：拼接steps，共{len(steps)}步，其中{valid_step}步含轨迹，拼接后总长度: {len(full_poly)} 字符")
        return full_poly

    def query_pair(self, o_lng, o_lat, d_lng, d_lat, key_idx, need_polyline=False):
        """查询单点对，带缓存，线程安全
        :param need_polyline: 是否必须包含完整轨迹polyline；为True时空轨迹会强制重新请求补全
        """
        cache_key = get_coord_hash([[o_lng, o_lat], [d_lng, d_lat]])
        cached = self.cache.get(cache_key)
        if cached is not None:
            # 场景1：不需要轨迹 → 只要缓存存在就直接命中，复用距离/时间
            if not need_polyline:
                with self._count_lock:
                    self.cache_hit_count += 1
                return cached
            # 场景2：需要轨迹 → 缓存存在且轨迹非空才命中
            elif cached.get("polyline", ""):
                with self._count_lock:
                    self.cache_hit_count += 1
                return cached
        # 缓存不存在 / 需要轨迹但缓存无轨迹 → 重新请求并更新缓存
        res = self._request_single(o_lng, o_lat, d_lng, d_lat, key_idx)
        with self._count_lock:
            self.query_count += 1
        if res is None:
            result = {"distance": 9999, "duration": 9999, "polyline": ""}
        else:
            full_polyline = self._extract_full_polyline(res)
            result = {
                "distance": int(res.get("distance", 9999)),
                "duration": int(res.get("duration", 9999)),
                "polyline": full_polyline
            }
        self.cache.set(cache_key, result)
        return result

    def build_distance_time_matrix(self, point_list, depot):
        """
        多线程并发构建距离矩阵、时间矩阵
        只算上三角(i<j)，下三角对称填充
        【仅用距离/时间，不需要轨迹，自动复用旧缓存】
        ========== 新增：自动应用点位入口路径约束 ==========
        路径计算使用入口坐标，点位原始坐标保留不变
        """
        n = len(point_list)
        full_points = [depot] + point_list
        m = len(full_points)
        dist_mat = [[0] * m for _ in range(m)]
        time_mat = [[0] * m for _ in range(m)]

        # ========== 新增：预计算所有点的路径计算坐标 ==========
        # 有入口约束的点位返回大门坐标，无约束返回自身坐标
        route_coords = []
        for p in full_points:
            r_lng, r_lat = get_point_route_coord(p)
            route_coords.append((r_lng, r_lat))

        total_pairs = m * (m - 1) // 2
        print(f"矩阵大小: {m}x{m}，需查询 {total_pairs} 对点对（上三角优化）")
        print(f"已配置 {self.key_count} 个Key，{self.key_count} 线程并发")
        print(f"预计速度约 {self.key_count * 2} 次/秒，约 {total_pairs / (self.key_count * 2) / 3600:.1f} 小时跑完\n")

        # 生成所有点对任务（使用路径坐标请求）
        tasks = []
        for i in range(m):
            for j in range(i + 1, m):
                tasks.append((
                    i, j,
                    route_coords[i][0], route_coords[i][1],
                    route_coords[j][0], route_coords[j][1]
                ))

        processed = 0
        start_time = time.time()
        last_report = 0

        # 线程池大小 = Key数量
        with ThreadPoolExecutor(max_workers=self.key_count) as executor:
            futures = {}
            for idx, (i, j, oi_lng, oi_lat, oj_lng, oj_lat) in enumerate(tasks):
                key_idx = idx % self.key_count  # 轮询分配Key
                future = executor.submit(
                    self.query_pair, oi_lng, oi_lat, oj_lng, oj_lat, key_idx
                )
                futures[future] = (i, j)

            for future in as_completed(futures):
                i, j = futures[future]
                try:
                    r = future.result()
                    dist_mat[i][j] = r["distance"]
                    dist_mat[j][i] = r["distance"]
                    time_mat[i][j] = r["duration"]
                    time_mat[j][i] = r["duration"]
                except Exception:
                    dist_mat[i][j] = 9999
                    dist_mat[j][i] = 9999
                    time_mat[i][j] = 9999
                    time_mat[j][i] = 9999

                processed += 1
                # 每1000对打印进度
                if processed - last_report >= 1000:
                    pct = processed * 100 // total_pairs
                    elapsed = time.time() - start_time
                    speed = processed / elapsed if elapsed > 0 else 0
                    remain = total_pairs - processed
                    eta_hour = (remain / speed) / 3600 if speed > 0 else 0
                    print(f"  进度: {processed}/{total_pairs} ({pct}%) | "
                          f"实际请求: {self.query_count} | 缓存命中: {self.cache_hit_count} | "
                          f"速度: {speed:.1f}次/秒 | 预计剩余: {eta_hour:.1f}小时")
                    last_report = processed

        elapsed = time.time() - start_time
        print(f"\n✅ 矩阵构建完成！共 {processed} 对，实际请求 {self.query_count} 次，"
              f"缓存命中 {self.cache_hit_count} 次，耗时 {elapsed / 3600:.1f} 小时")
        return dist_mat, time_mat


# 简易模拟矩阵（无key调试用）
def mock_build_matrix(point_list, depot):
    import math
    n = len(point_list)
    full = [depot] + point_list
    m = len(full)
    d_mat = [[0] * m for _ in range(m)]
    t_mat = [[0] * m for _ in range(m)]
    for i in range(m):
        for j in range(m):
            if i == j:
                continue
            dx = full[i].lng - full[j].lng
            dy = full[i].lat - full[j].lat
            # 1度约111km=111000米，欧氏近似为米（mock仅用于无网络调试）
            dis_meter = math.sqrt(dx * dx + dy * dy) * 111000
            d_mat[i][j] = dis_meter
            t_mat[i][j] = dis_meter / 8 * 3.6
    return d_mat, t_mat
