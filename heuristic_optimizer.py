# -*- coding:utf-8 -*-
"""启发式优化器：每车固定轮次、南中北三分片、仅禁止南北同车、北外滩单街道避让、最短路径、硬约束严格校验"""
from copy import deepcopy
from config import *
from time_constraint import adjust_route_by_time_constraint, validate_route_time


def calc_route_cost(seq, dist_mat, time_mat, depot_idx=0):
    """
    计算一条路线的完整成本：总距离、总时间、总桶数
    包含场站出发和返回场站的完整回路
    """
    if not seq:
        return {"dist": 0, "time": 0, "bin": 0}
    idx_list = [depot_idx] + [x._idx for x in seq] + [depot_idx]
    total_d = 0
    total_t = 0
    total_bin = sum(p.bin_num for p in seq)
    for i in range(len(idx_list) - 1):
        a = idx_list[i]
        b = idx_list[i + 1]
        total_d += dist_mat[a][b]
        total_t += time_mat[a][b]
    return {"dist": total_d, "time": total_t, "bin": total_bin}


def two_opt(sequence, dist_mat, max_iter=OPT_2OPT_ITER):
    """
    标准2-opt局部优化：最小化总行驶距离
    完整遍历所有i,j组合，迭代直到无改进或达到最大迭代次数
    """
    seq = deepcopy(sequence)
    n = len(seq)
    if n < 2:
        return seq
    best_cost = calc_route_cost(seq, dist_mat, dist_mat, 0)["dist"]
    improved = True
    iter_cnt = 0
    while improved and iter_cnt < max_iter:
        improved = False
        for i in range(n - 1):
            for j in range(i + 1, n):
                new_seq = seq[:i] + seq[i:j + 1][::-1] + seq[j + 1:]
                new_cost = calc_route_cost(new_seq, dist_mat, dist_mat, 0)["dist"]
                if new_cost < best_cost - 0.1:
                    seq = new_seq
                    best_cost = new_cost
                    improved = True
        iter_cnt += 1
    return seq


def split_by_street(point_list):
    """按街道分组，单轮单街道约束（基础分组）"""
    street_groups = {}
    for p in point_list:
        s = p.street
        if s not in street_groups:
            street_groups[s] = []
        street_groups[s].append(p)
    return street_groups


class VehicleRound:
    """车辆轮次对象：从场站出发，收运一批点位，返回场站"""
    def __init__(self):
        self.points = []
        self.street = None
        self.total_bin = 0.0
        self.total_distance = 0
        self.total_time = 0
        self.point_count = 0
        self.time_issues = []

    def add_point(self, p):
        self.points.append(p)
        self.total_bin += p.bin_num
        self.point_count += 1
        if self.street is None:
            self.street = p.street

    def pop_last_point(self):
        """移除末尾点位并返回"""
        if not self.points:
            return None
        p = self.points.pop()
        self.total_bin -= p.bin_num
        self.point_count -= 1
        return p

    def pop_first_point(self):
        """移除开头点位并返回"""
        if not self.points:
            return None
        p = self.points.pop(0)
        self.total_bin -= p.bin_num
        self.point_count -= 1
        return p

    def insert_point(self, index, p):
        """指定位置插入点位"""
        self.points.insert(index, p)
        self.total_bin += p.bin_num
        self.point_count += 1

    def merge_round(self, other_round):
        """合并另一个轮次到当前轮次末尾（仅合并点位基础数据，成本需外部重新计算）"""
        self.points.extend(other_round.points)
        self.total_bin += other_round.total_bin
        self.point_count += other_round.point_count
        if self.street != other_round.street:
            self.street = f"{self.street}、{other_round.street}"

    def check_valid(self):
        if self.total_bin > VEHICLE_MAX_CAPACITY:
            return False
        return True

    def split_half(self):
        """将当前轮次从中间拆分为两个子轮次（仅拆分点位基础数据，成本需外部重新计算）"""
        if self.point_count < 2:
            return [self]
        mid = self.point_count // 2
        r1 = VehicleRound()
        r2 = VehicleRound()
        for idx, p in enumerate(self.points):
            if idx < mid:
                r1.add_point(p)
            else:
                r2.add_point(p)
        return [r1, r2]


class HeuristicOptimizer:
    def __init__(self, dist_matrix, time_matrix, depot_point, shift_type="morning", dl_sorter=None):
        self.dist_mat = dist_matrix
        self.time_mat = time_matrix
        self.depot = depot_point
        self.shift_type = shift_type
        self.dl_sorter = dl_sorter  # 指针网络封装，仅用于单轮内排序，None或模型缺失则回退最近邻
        for idx, p in enumerate(depot_point):
            p._idx = idx
        self.depot_idx = 0
        self.shift_start = "09:00" if shift_type == "morning" else "18:00"
        self.merge_threshold = 600  # 跨街道顺路接驳阈值（米）
        self.large_bin_threshold = 10  # 大桶点位判定阈值（桶）
        self.swap_max_bin_diff = 3  # 点位置换最大桶数差值（桶）
        self.max_redistribute_times = 5  # 全局重分配最大迭代次数
        self.max_point_balance_times = 20  # 轮次间点数均衡最大迭代次数
        self.single_street_split_threshold = 0.9  # 单街道负载低于90%就拆分
        self.max_points_per_round = 50  # 单轮最大点数上限
        self.street_adjacent_tolerance = 3000  # 街道邻接容忍阈值（米），用于负载均衡校验
        self.street_cluster_max_span = 3500  # 同片区内街道簇最大跨度（米），严格连片
        self.street_cluster_soft_span = 4500  # 同片区内街道簇跨度软上限（米），适度放宽
        self.max_point_per_vehicle = VEHICLE_MAX_POINT_PER_VEHICLE  # 单车最大点数硬约束

        # ========== 修改1：同街道避让规则仅对北外滩生效 ==========
        # 例外集合中的街道：不强制同街道轮次分散，可集中分配到同一车辆
        self.exception_streets = {"江湾", "凉城", "广中", "嘉兴", "川北", "欧阳"}
        self.target_rounds_per_vehicle = 3  # 每车固定轮次数：3轮

        # ========== 南中北三分片划分，仅禁止南部+北部同车，中部可与任意片区组合 ==========
        # 南部：黄浦江沿岸最南侧；北部：最北侧；中部：地理过渡带，可双向衔接
        # 广中地理上偏北且与北外滩组合跨度偏大，已划入北部；中部仅保留川北、欧阳
        self.street_district = {
            "北外滩": "south",
            "嘉兴": "south",
            "凉城": "north",
            "江湾": "north",
            "广中": "north",
            "川北": "middle",
            "欧阳": "middle"
        }

        # 统一早晚班策略，全部以最短路径、顺路优先为目标
        self.sort_mode = "纯顺路优先 + 每车固定3轮 + 南中北三分片连片 + 北外滩单街道避让"
        self.sort_dist_weight = 1.0
        self.sort_bin_weight = 0.0
        self.enable_swap = False
        self.enable_redistribute = False
        self.enable_point_balance = False

    def _refresh_round_cost(self, r):
        """刷新单个轮次的行驶距离和时长（基于完整回路）"""
        cost = calc_route_cost(r.points, self.dist_mat, self.time_mat, self.depot_idx)
        r.total_distance = cost["dist"]
        r.total_time = cost["time"]

    def _get_street_avg_dist(self, street_a, street_b, street_point_cache):
        """计算两个街道之间的平均驾车距离，比单点更准确"""
        key = tuple(sorted([street_a, street_b]))
        if key in street_point_cache:
            return street_point_cache[key]

        points_a = street_point_cache.get("_points_" + street_a, [])
        points_b = street_point_cache.get("_points_" + street_b, [])
        if not points_a or not points_b:
            street_point_cache[key] = 6000
            return 6000

        total_dist = 0
        count = 0
        # 抽样计算，避免全量遍历影响性能
        step_a = max(1, len(points_a) // 5)
        step_b = max(1, len(points_b) // 5)
        for idx_a in range(0, len(points_a), step_a):
            for idx_b in range(0, len(points_b), step_b):
                total_dist += self.dist_mat[points_a[idx_a]][points_b[idx_b]]
                count += 1

        avg_dist = total_dist / count if count > 0 else 5000
        street_point_cache[key] = avg_dist
        return avg_dist

    def _calc_street_cluster_span(self, street_set, street_dist_cache):
        """
        计算街道集合的最大跨度（最远两个街道之间的平均距离）
        跨度越小，说明该车辆覆盖的街道越集中、连片性越好
        """
        if len(street_set) <= 1:
            return 0
        max_dist = 0
        streets = list(street_set)
        for i in range(len(streets)):
            for j in range(i + 1, len(streets)):
                d = self._get_street_avg_dist(streets[i], streets[j], street_dist_cache)
                if d > max_dist:
                    max_dist = d
        return max_dist

    def _is_district_compatible(self, vehicle_districts, new_district):
        """
        三分片兼容性判断：
        - 中部(middle)为过渡带，可与任意片区组合，永远兼容
        - 仅当车辆已含南部(south)又要加入北部(north)，或反之，判定为冲突
        """
        if new_district == "middle":
            return True
        if new_district == "south" and "north" in vehicle_districts:
            return False
        if new_district == "north" and "south" in vehicle_districts:
            return False
        return True

    def _sort_route_nearest(self, points):
        """
        纯距离最近邻排序
        完全优先顺路，不考虑桶数，路径最短、绕路最少
        """
        if not points:
            return []
        n = len(points)
        used = [False] * n
        sorted_result = []
        # 起点选离场站最近的点
        start_idx = 0
        min_dist = float("inf")
        for i, p in enumerate(points):
            d = self.dist_mat[self.depot_idx][p._idx]
            if d < min_dist:
                min_dist = d
                start_idx = i
        current_idx = start_idx
        used[current_idx] = True
        sorted_result.append(points[current_idx])
        # 贪心最近邻
        for _ in range(n - 1):
            next_idx = -1
            min_next_dist = float("inf")
            for i in range(n):
                if not used[i]:
                    d = self.dist_mat[points[current_idx]._idx][points[i]._idx]
                    if d < min_next_dist:
                        min_next_dist = d
                        next_idx = i
            if next_idx == -1:
                break
            used[next_idx] = True
            sorted_result.append(points[next_idx])
            current_idx = next_idx
        return sorted_result

    def _sort_round_with_dl(self, points):
        """单轮点位排序：优先指针网络，模型不可用或返回空则回退最近邻"""
        if self.dl_sorter is not None:
            try:
                dl_order = self.dl_sorter.infer_round_order(points)
                if dl_order:
                    return dl_order
            except Exception as ex:
                print(f"⚠️  DL单轮排序异常，回退最近邻: {ex}")
        return self._sort_route_nearest(points)

    # 兼容旧方法名
    def _sort_route_morning(self, points):
        return self._sort_route_nearest(points)

    def _cluster_split_rounds(self, point_list, street_name):
        """
        空间聚类拆分轮次：按地理位置聚成紧凑片区，每个片区一个轮次
        贪心种子扩展：每次以未分配点为中心，把最近的点加入，直到容量/点数上限
        保证每个轮次的点位空间集中，不跨大区域
        """
        remaining = list(point_list)
        rounds = []

        while remaining:
            current_round = VehicleRound()
            # 种子点：选剩余点中离场站最近的，保证轮次从近到远生成
            remaining.sort(key=lambda p: self.dist_mat[self.depot_idx][p._idx])
            seed = remaining.pop(0)
            current_round.add_point(seed)

            # 计算剩余所有点到当前种子的距离，从小到大排序，保证片区紧凑
            candidates = sorted(
                remaining,
                key=lambda p: self.dist_mat[seed._idx][p._idx]
            )

            # 按距离由近到远加入，直到触碰容量或点数上限
            for p in candidates:
                if (current_round.total_bin + p.bin_num > VEHICLE_MAX_CAPACITY
                        or current_round.point_count + 1 > self.max_points_per_round):
                    break
                current_round.add_point(p)
                remaining.remove(p)

            # 轮次内部排序：优先指针网络（学习老司机顺序），不可用则最近邻，保证片区内路径合理
            current_round.points = self._sort_round_with_dl(current_round.points)
            rounds.append(current_round)

        print(f"📍 街道[{street_name}] 空间聚类拆分完成，共{len(rounds)}个片区轮次，"
              f"每轮点数: {[r.point_count for r in rounds]}，"
              f"每轮桶数: {[round(r.total_bin, 2) for r in rounds]}")
        return rounds

    def _sort_route_evening(self, points):
        """
        【保留兼容】距离主导 + 大桶加权 链式排序
        当前策略下不再调用，保留代码供后续切换使用
        """
        if not points:
            return []
        n = len(points)
        used = [False] * n
        sorted_result = []
        all_bins = [p.bin_num for p in points]
        min_bin = min(all_bins)
        max_bin = max(all_bins)
        bin_range = max_bin - min_bin if max_bin > min_bin else 1
        start_idx = 0
        min_dist = float("inf")
        for i, p in enumerate(points):
            d = self.dist_mat[self.depot_idx][p._idx]
            if d < min_dist:
                min_dist = d
                start_idx = i
        current_idx = start_idx
        used[current_idx] = True
        sorted_result.append(points[current_idx])
        for _ in range(n - 1):
            next_idx = -1
            best_score = -float("inf")
            dist_list = []
            for i in range(n):
                if not used[i]:
                    d = self.dist_mat[points[current_idx]._idx][points[i]._idx]
                    dist_list.append(d)
            min_d = min(dist_list) if dist_list else 0
            max_d = max(dist_list) if dist_list else 1
            dist_range = max_d - min_d if max_d > min_d else 1
            for i in range(n):
                if used[i]:
                    continue
                d = self.dist_mat[points[current_idx]._idx][points[i]._idx]
                dist_score = 1 - (d - min_d) / dist_range
                bin_score = (points[i].bin_num - min_bin) / bin_range
                total_score = dist_score * self.sort_dist_weight + bin_score * self.sort_bin_weight
                if total_score > best_score:
                    best_score = total_score
                    next_idx = i
            if next_idx == -1:
                break
            used[next_idx] = True
            sorted_result.append(points[next_idx])
            current_idx = next_idx
        return sorted_result

    def build_rounds(self, all_points):
        street_groups = split_by_street(all_points)
        round_list = []
        print(f"\n===== 轮次拆分（{self.sort_mode}）======")
        print(f"班次类型: {'早班' if self.shift_type == 'morning' else '晚班'}")
        print(f"单轮最大桶容量: {VEHICLE_MAX_CAPACITY}（硬约束）")
        print(f"单轮最大点位数: {self.max_points_per_round}")
        print(f"单车最大点位数: {self.max_point_per_vehicle}（绝对硬约束，不可突破）")
        print(f"每车目标轮次: {self.target_rounds_per_vehicle} 轮")
        print(f"同片区街道簇最大跨度: {self.street_cluster_max_span}米（保证连片作业）")
        print(f"同街道避让例外街道: {self.exception_streets}")

        for street_name, plist in street_groups.items():
            total_points = len(plist)
            total_bin = sum(p.bin_num for p in plist)

            # 第一步：空间聚类拆分轮次（每个轮次对应一个集中片区）
            street_rounds = self._cluster_split_rounds(plist, street_name)

            # 第二步：末尾轮次点位均衡
            if len(street_rounds) >= 2 and street_rounds[-1].point_count < MIN_POINTS_PER_ROUND:
                last_round = street_rounds[-1]
                prev_round = street_rounds[-2]
                # 能合并就合并，不能合并就从前一轮挪点过来
                if prev_round.total_bin + last_round.total_bin <= VEHICLE_MAX_CAPACITY:
                    prev_round.merge_round(last_round)
                    street_rounds.pop()
                    # 合并后重新排序
                    prev_round.points = self._sort_route_nearest(prev_round.points)
                else:
                    # 从前一轮末尾挪点到最后一轮，直到最后一轮满足最小点数
                    while (last_round.point_count < MIN_POINTS_PER_ROUND
                           and prev_round.point_count > 1
                           and prev_round.total_bin > 0):
                        move_p = prev_round.pop_last_point()
                        if move_p is None:
                            break
                        if last_round.total_bin + move_p.bin_num > VEHICLE_MAX_CAPACITY:
                            prev_round.add_point(move_p)
                            break
                        last_round.points.insert(0, move_p)
                        last_round.total_bin += move_p.bin_num
                        last_round.point_count += 1
                    # 重新排序两个轮次
                    prev_round.points = self._sort_route_nearest(prev_round.points)
                    last_round.points = self._sort_route_nearest(last_round.points)
                    if last_round.point_count < MIN_POINTS_PER_ROUND:
                        print(f"⚠️  街道[{street_name}] 末尾轮次仅{last_round.point_count}点，保留独立小轮次")

            # 第三步：全量相邻小轮次合并
            merged = True
            while merged:
                merged = False
                for i in range(len(street_rounds)):
                    if street_rounds[i].point_count >= MIN_POINTS_PER_ROUND:
                        continue
                    curr_round = street_rounds[i]
                    if i > 0:
                        prev_r = street_rounds[i - 1]
                        if prev_r.total_bin + curr_round.total_bin <= VEHICLE_MAX_CAPACITY:
                            for p in curr_round.points:
                                prev_r.add_point(p)
                            street_rounds.pop(i)
                            merged = True
                            break
                    if i < len(street_rounds) - 1:
                        next_r = street_rounds[i + 1]
                        if curr_round.total_bin + next_r.total_bin <= VEHICLE_MAX_CAPACITY:
                            for p in next_r.points:
                                curr_round.add_point(p)
                            street_rounds.pop(i + 1)
                            merged = True
                            break

            print(f"✅ 街道[{street_name}] 共{total_points}点 / {total_bin:.1f}桶 → 最终{len(street_rounds)}个轮次")
            round_list.extend(street_rounds)

        # 跨街道顺路合并（严格校验点数+桶数双约束）
        round_list = self._merge_neighbor_rounds(round_list)
        print("===== 轮次拆分完成 =====\n")

        # 2‑opt路径优化 + 成本计算
        for r in round_list:
            opt_seq = two_opt(r.points, self.dist_mat)
            r.points = opt_seq
            self._refresh_round_cost(r)

        # 时间约束调整 + 重新计算成本
        for r in round_list:
            adjusted_points = adjust_route_by_time_constraint(
                r.points, self.shift_type, self.shift_start, self.time_mat
            )
            r.points = adjusted_points
            self._refresh_round_cost(r)
            r.time_issues = validate_route_time(
                adjusted_points, self.shift_type, self.shift_start, self.time_mat
            )

        # 最终全局容量校验
        final_rounds = []
        for r_idx, r in enumerate(round_list):
            if r.total_bin > VEHICLE_MAX_CAPACITY:
                print(f"❌ 最终校验：第{r_idx + 1}轮次桶数{r.total_bin:.1f}超限，强制拆分")
                split_rounds = self._split_overload_round(r)
                final_rounds.extend(split_rounds)
            else:
                final_rounds.append(r)
        return final_rounds

    def _calibrate_round_count(self, round_list, vehicle_count):
        """
        校准总轮次数量：精准调整为 vehicle_count × target_rounds_per_vehicle
        规则：轮次过多就合并点数最少的相邻轮次，轮次过少就拆分点数最多的轮次
        合并/拆分后自动刷新路径成本
        """
        target_total = vehicle_count * self.target_rounds_per_vehicle
        current_total = len(round_list)
        print(f"\n===== 轮次数量校准 =====")
        print(f"目标总轮次: {target_total}（{vehicle_count}车 × {self.target_rounds_per_vehicle}轮/车）")
        print(f"当前总轮次: {current_total}")

        if current_total == target_total:
            print("✅ 轮次数量正好匹配，无需校准")
            return round_list

        rounds_sorted = sorted(round_list, key=lambda x: x.point_count)

        if current_total > target_total:
            # 轮次过多，合并最小的相邻轮次
            merge_count = current_total - target_total
            merged = 0
            for _ in range(merge_count):
                if len(rounds_sorted) < 2:
                    break
                best_i = -1
                best_j = -1
                min_total = float("inf")
                for i in range(len(rounds_sorted)):
                    for j in range(i + 1, len(rounds_sorted)):
                        r1 = rounds_sorted[i]
                        r2 = rounds_sorted[j]
                        total_p = r1.point_count + r2.point_count
                        total_b = r1.total_bin + r2.total_bin
                        if total_p > self.max_points_per_round or total_b > VEHICLE_MAX_CAPACITY:
                            continue
                        if total_p < min_total:
                            min_total = total_p
                            best_i = i
                            best_j = j
                if best_i == -1:
                    print(f"⚠️  无法继续合并，已达到容量上限，剩余{len(rounds_sorted)}轮")
                    break
                # 合并并刷新成本
                r1 = rounds_sorted[best_i]
                r2 = rounds_sorted[best_j]
                r1.merge_round(r2)
                # 合并后重新排序+2opt
                r1.points = self._sort_route_nearest(r1.points)
                r1.points = two_opt(r1.points, self.dist_mat)
                self._refresh_round_cost(r1)
                rounds_sorted.pop(best_j)
                merged += 1
            print(f"🔧 合并 {merged} 个轮次，最终 {len(rounds_sorted)} 轮")

        else:
            # 轮次过少，拆分最大的轮次（从中间拆，保证两个子轮次都集中）
            split_count = target_total - current_total
            split = 0
            for _ in range(split_count):
                max_idx = 0
                for i in range(1, len(rounds_sorted)):
                    if rounds_sorted[i].point_count > rounds_sorted[max_idx].point_count:
                        max_idx = i
                target_round = rounds_sorted[max_idx]
                if target_round.point_count < 2 * MIN_POINTS_PER_ROUND:
                    print(f"⚠️  无法继续拆分，单轮点数不足，剩余{len(rounds_sorted)}轮")
                    break
                sub1, sub2 = target_round.split_half()
                # 拆分后各自重新排序优化
                sub1.points = self._sort_route_nearest(sub1.points)
                sub1.points = two_opt(sub1.points, self.dist_mat)
                self._refresh_round_cost(sub1)
                sub2.points = self._sort_route_nearest(sub2.points)
                sub2.points = two_opt(sub2.points, self.dist_mat)
                self._refresh_round_cost(sub2)
                rounds_sorted.pop(max_idx)
                rounds_sorted.append(sub1)
                rounds_sorted.append(sub2)
                split += 1
            print(f"🔧 拆分 {split} 个轮次，最终 {len(rounds_sorted)} 轮")

        # 校准完成后统一重做时间约束调整
        print("🔄 校准完成，重新校验时间约束...")
        for r in rounds_sorted:
            adjusted = adjust_route_by_time_constraint(
                r.points, self.shift_type, self.shift_start, self.time_mat
            )
            r.points = adjusted
            self._refresh_round_cost(r)
            r.time_issues = validate_route_time(
                adjusted, self.shift_type, self.shift_start, self.time_mat
            )

        return rounds_sorted

    def _balance_round_points_in_street(self, street_rounds, street_name):
        """同街道轮次间点数均衡"""
        balance_count = 0
        fail_count = 0
        for _ in range(self.max_point_balance_times):
            min_idx = 0
            max_idx = 0
            for i in range(1, len(street_rounds)):
                if street_rounds[i].point_count < street_rounds[min_idx].point_count:
                    min_idx = i
                if street_rounds[i].point_count > street_rounds[max_idx].point_count:
                    max_idx = i
            min_round = street_rounds[min_idx]
            max_round = street_rounds[max_idx]
            if min_round.point_count >= MIN_POINTS_PER_ROUND or max_round.point_count <= 1:
                break
            move_p = max_round.pop_last_point()
            if move_p is None:
                break
            if min_round.total_bin + move_p.bin_num <= VEHICLE_MAX_CAPACITY:
                min_round.add_point(move_p)
                balance_count += 1
            else:
                max_round.add_point(move_p)
                fail_count += 1
                break
        if balance_count > 0:
            print(f"⚖️  街道[{street_name}] 完成{balance_count}次轮次间点数均衡")
        if fail_count > 0:
            print(f"⚠️  街道[{street_name}] 容量饱和，{fail_count}次均衡无法继续")
        return street_rounds

    def _split_overload_round(self, over_round):
        """强制拆分超限轮次，保证容量合规"""
        new_rounds = []
        current = VehicleRound()
        for p in over_round.points:
            if current.total_bin + p.bin_num > VEHICLE_MAX_CAPACITY:
                new_rounds.append(current)
                current = VehicleRound()
            current.add_point(p)
        if current.point_count > 0:
            new_rounds.append(current)
        # 拆分后刷新成本
        for r in new_rounds:
            r.points = self._sort_route_nearest(r.points)
            r.points = two_opt(r.points, self.dist_mat)
            self._refresh_round_cost(r)
        return new_rounds

    def _merge_neighbor_rounds(self, round_list):
        """
        顺路跨街道轮次合并：严格双约束校验
        - 桶数不超容量
        - 点数不超单轮最大点数
        """
        if len(round_list) < 2:
            return round_list
        merged = True
        merge_count = 0
        while merged:
            merged = False
            for i in range(len(round_list)):
                for j in range(i + 1, len(round_list)):
                    r1 = round_list[i]
                    r2 = round_list[j]
                    # 同街道禁止合并
                    r1_main_street = str(r1.street).split('、')[0]
                    r2_main_street = str(r2.street).split('、')[0]
                    if r1_main_street == r2_main_street:
                        continue
                    # 双约束校验
                    total_bin = r1.total_bin + r2.total_bin
                    total_point = r1.point_count + r2.point_count
                    if total_bin > VEHICLE_MAX_CAPACITY:
                        continue
                    if total_point > self.max_points_per_round:
                        continue
                    # 接驳距离判断
                    r1_end = r1.points[-1]._idx
                    r2_start = r2.points[0]._idx
                    dist_1to2 = self.dist_mat[r1_end][r2_start]
                    r2_end = r2.points[-1]._idx
                    r1_start = r1.points[0]._idx
                    dist_2to1 = self.dist_mat[r2_end][r1_start]
                    min_dist = min(dist_1to2, dist_2to1)
                    if min_dist < self.merge_threshold:
                        if dist_1to2 <= dist_2to1:
                            r1.merge_round(r2)
                            r1.points = self._sort_route_nearest(r1.points)
                            r1.points = two_opt(r1.points, self.dist_mat)
                            self._refresh_round_cost(r1)
                            round_list.pop(j)
                        else:
                            r2.merge_round(r1)
                            r2.points = self._sort_route_nearest(r2.points)
                            r2.points = two_opt(r2.points, self.dist_mat)
                            self._refresh_round_cost(r2)
                            round_list.pop(i)
                        merged = True
                        merge_count += 1
                        break
                if merged:
                    break
        if merge_count > 0:
            print(f"\n🚗 顺路合并完成：共合并 {merge_count} 组跨街道轮次，剩余 {len(round_list)} 个轮次")
        return round_list

    def _calc_load_score(self, veh):
        """综合负载评分：点位数权重最高（40%）"""
        point_norm = veh["sum_point"]
        dist_norm = veh["sum_dist"] / 10
        time_norm = veh["sum_time"] / 60
        bin_norm = veh["sum_bin"]
        score = (
                point_norm * 0.40 +
                dist_norm * 0.25 +
                time_norm * 0.20 +
                bin_norm * 0.15
        )
        return score

    def assign_rounds_to_vehicles(self, round_list, vehicle_count):
        """
        【南中北三分片 + 仅禁止南北同车 + 连片聚类 + 点数绝对红线 + 北外滩单街道避让】
        核心规则：
        1. 车辆以片区集合记录已覆盖片区，仅禁止同一车辆同时含南部与北部街道
        2. 中部街道为过渡带，可与南部或北部自由组合
        3. 仅北外滩强制同街道轮次分散，其他街道可集中
        4. 两级跨度约束，保证作业片区连片
        5. 90点上限是绝对红线，每车固定3轮
        """
        # ========== 1. 轮次数量校准 ==========
        round_list = self._calibrate_round_count(round_list, vehicle_count)

        # ========== 2. 预计算街道点位索引 ==========
        street_all_points = {}
        for r in round_list:
            main_street = str(r.street).split('、')[0]
            if main_street not in street_all_points:
                street_all_points[main_street] = []
            street_all_points[main_street].extend([p._idx for p in r.points])

        street_point_cache = {}
        for s, idx_list in street_all_points.items():
            idx_unique = list(set(idx_list))
            street_point_cache["_points_" + s] = idx_unique

        # ========== 3. 预处理轮次信息 ==========
        round_items = []
        for r in round_list:
            main_street = str(r.street).split('、')[0]
            round_items.append({
                "round": r,
                "main_street": main_street,
                "point_count": r.point_count,
                "total_bin": r.total_bin,
                "total_distance": r.total_distance,
                "total_time": r.total_time,
                "depot_dist": self.dist_mat[self.depot_idx][r.points[0]._idx] if r.points else 0
            })

        # ========== 4. 排序（方案B）：北外滩最先，南北街道交错，中部过渡带最后填充 ==========
        street_round_map = {}
        for item in round_items:
            s = item["main_street"]
            if s not in street_round_map:
                street_round_map[s] = []
            street_round_map[s].append(item)

        # 北外滩强制避让必须分散到多辆车，故最先分配占位
        # 江湾轮次最多（6轮）且需多辆北部车，紧随其后尽早锁定北部车辆池
        # 随后南部与北部街道交错填充，中部川北、欧阳最后作为过渡补位
        scheme_b_order = ["北外滩", "江湾", "嘉兴", "凉城", "广中", "川北", "欧阳"]

        # 按方案B顺序整理街道
        sorted_streets = []
        for s in scheme_b_order:
            if s in street_round_map:
                sorted_streets.append(s)
        # 补充其他未预设的街道
        for s in street_round_map.keys():
            if s not in sorted_streets:
                sorted_streets.append(s)

        allocate_queue = []
        for s in sorted_streets:
            # 同街道内大轮次优先，避免大轮次最后塞不下
            items_sorted = sorted(street_round_map[s], key=lambda x: (-x["point_count"], x["depot_dist"]))
            allocate_queue.extend(items_sorted)

        print(f"\n===== 车辆分配（每车固定{self.target_rounds_per_vehicle}轮 + 南中北三分片连片）======")
        print(f"总轮次数: {len(allocate_queue)}，车辆数: {vehicle_count}")
        print(f"硬约束: 单车载点≤{self.max_point_per_vehicle}（绝对红线） | 同街道避让例外: {self.exception_streets}")
        print(f"聚类规则: 一级跨度≤{self.street_cluster_max_span}米，二级跨度≤{self.street_cluster_soft_span}米")
        print(f"分区规则: 南部={[s for s,d in self.street_district.items() if d=='south']}，"
              f"北部={[s for s,d in self.street_district.items() if d=='north']}，"
              f"中部={[s for s,d in self.street_district.items() if d=='middle']}；仅禁止南部与北部同车")
        print(f"避让规则: 仅北外滩强制同街道轮次分散，其余街道可集中")

        # ========== 5. 初始化车辆，片区以集合记录，可同时含中部与南/北部 ==========
        vehicles = [
            {
                "rounds": [],
                "sum_bin": 0.0,
                "sum_dist": 0,
                "sum_time": 0,
                "sum_point": 0,
                "streets": set(),
                "districts": set()  # 车辆已覆盖片区集合，如 {"south"}、{"south","middle"}
            }
            for _ in range(vehicle_count)
        ]

        # ========== 6. 逐个分配，南北冲突拦截 + 两级候选 + 点数绝对红线 ==========
        force_count = 0
        fail_count = 0
        for item in allocate_queue:
            r = item["round"]
            r_street = item["main_street"]
            r_point_cnt = item["point_count"]
            r_district = self.street_district.get(r_street, "other")

            # 一级候选：严格跨度约束 + 片区兼容
            candidate_level1 = []
            # 二级候选：软跨度约束 + 片区兼容
            candidate_level2 = []

            for vid, v in enumerate(vehicles):
                # 硬约束0：已达到目标轮次数的车辆不再分配
                if len(v["rounds"]) >= self.target_rounds_per_vehicle:
                    continue
                # 硬约束1：点数绝对不能超限（红线）
                if v["sum_point"] + r_point_cnt > self.max_point_per_vehicle:
                    continue
                # 硬约束2：非例外街道必须同街道避让
                if r_street not in self.exception_streets and r_street in v["streets"]:
                    continue
                # ========== 核心：仅拦截南部+北部同车，中部可自由组合 ==========
                if not self._is_district_compatible(v["districts"], r_district):
                    continue  # 车辆已含对侧片区，直接跳过

                # 计算加入后的跨度
                new_streets = set(v["streets"])
                new_streets.add(r_street)
                new_span = self._calc_street_cluster_span(new_streets, street_point_cache)

                if new_span <= self.street_cluster_max_span:
                    candidate_level1.append(vid)
                elif new_span <= self.street_cluster_soft_span:
                    candidate_level2.append(vid)

            # 优先用一级候选，没有就用二级
            if candidate_level1:
                candidate_ids = candidate_level1
            elif candidate_level2:
                candidate_ids = candidate_level2
                force_count += 1
                print(f"⚠️  跨度放宽分配：{r_street}轮次（{r_point_cnt}点）")
            else:
                # ========== 兜底分配：强制校验片区兼容与点数红线，仍禁止南北同车与超限 ==========
                fail_count += 1
                # 筛选轮次未满、点数不超限、片区兼容（不形成南+北冲突）的车辆
                fallback_candidates = []
                for vid, v in enumerate(vehicles):
                    if len(v["rounds"]) >= self.target_rounds_per_vehicle:
                        continue
                    if v["sum_point"] + r_point_cnt > self.max_point_per_vehicle:
                        continue
                    if not self._is_district_compatible(v["districts"], r_district):
                        continue  # 与车辆已有对侧片区冲突，直接排除
                    fallback_candidates.append(vid)

                if not fallback_candidates:
                    print(f"❌ 分配失败：{r_street}轮次（{r_point_cnt}点）无任何合规车辆")
                    continue

                # 在合规候选中选最优：空片区优先 → 轮次少 → 点数少 → 跨度小
                def fallback_score(vid):
                    v = vehicles[vid]
                    new_streets = set(v["streets"])
                    new_streets.add(r_street)
                    new_span = self._calc_street_cluster_span(new_streets, street_point_cache)
                    # 空片区（尚未覆盖任何片区）优先级最高
                    district_priority = 0 if len(v["districts"]) == 0 else 1
                    return (district_priority, len(v["rounds"]), v["sum_point"], new_span)

                best_veh_idx = min(fallback_candidates, key=fallback_score)
                print(f"⚠️  兜底分配：{r_street}轮次（{r_point_cnt}点）分配给车辆{best_veh_idx+1}")

                vehicles[best_veh_idx]["rounds"].append(r)
                vehicles[best_veh_idx]["sum_bin"] += item["total_bin"]
                vehicles[best_veh_idx]["sum_dist"] += item["total_distance"]
                vehicles[best_veh_idx]["sum_time"] += item["total_time"]
                vehicles[best_veh_idx]["sum_point"] += r_point_cnt
                vehicles[best_veh_idx]["streets"].add(r_street)
                # 记录车辆已覆盖片区（集合自动去重）
                vehicles[best_veh_idx]["districts"].add(r_district)
                continue

            # 匹配评分：街道簇跨度越小越优先 → 负载越低越优先
            def match_score(vid):
                v = vehicles[vid]
                new_streets = set(v["streets"])
                new_streets.add(r_street)
                cluster_span = self._calc_street_cluster_span(new_streets, street_point_cache)
                span_score = cluster_span
                load = self._calc_load_score(v)
                return (span_score, load)

            best_veh_idx = min(candidate_ids, key=match_score)

            # 执行分配
            vehicles[best_veh_idx]["rounds"].append(r)
            vehicles[best_veh_idx]["sum_bin"] += item["total_bin"]
            vehicles[best_veh_idx]["sum_dist"] += item["total_distance"]
            vehicles[best_veh_idx]["sum_time"] += item["total_time"]
            vehicles[best_veh_idx]["sum_point"] += r_point_cnt
            vehicles[best_veh_idx]["streets"].add(r_street)
            # 记录车辆已覆盖片区（集合自动去重）
            vehicles[best_veh_idx]["districts"].add(r_district)

        if force_count > 0:
            print(f"\n📊 分配统计：共 {force_count} 个轮次放宽跨度限制分配")
        if fail_count > 0:
            print(f"⚠️  兜底分配统计：共 {fail_count} 个轮次兜底分配")

        # ========== 7. 负载均衡（保留轮次数 + 连片约束 + 片区隔离 + 点数红线）==========
        vehicles = self._balance_vehicle_load_enhanced(vehicles, street_point_cache)

        # ========== 8. 同街道轮次内点位再平衡（削平车辆间点数差异，不破坏任何硬约束）==========
        vehicles = self._rebalance_points_within_street(vehicles)
        return vehicles

    def _balance_vehicle_load_enhanced(self, vehicles, street_dist_cache):
        """增强型负载均衡：严格保持每车轮次数不变，不破坏街道连片性，不突破点数红线，不形成南北同车"""
        max_iter = 200
        for _ in range(max_iter):
            scores = [self._calc_load_score(v) for v in vehicles]
            max_idx = scores.index(max(scores))
            min_idx = scores.index(min(scores))

            if scores[min_idx] > 0 and (scores[max_idx] - scores[min_idx]) / scores[min_idx] <= BALANCE_RATIO_THRESHOLD:
                break

            max_veh = vehicles[max_idx]
            min_veh = vehicles[min_idx]
            moved = False

            # 尝试轮次互换：从重车找最小轮次，从轻车找最大轮次，交换后更均衡且不破坏约束
            max_rounds_sorted = sorted(enumerate(max_veh["rounds"]), key=lambda x: x[1].point_count)
            min_rounds_sorted = sorted(enumerate(min_veh["rounds"]), key=lambda x: -x[1].point_count)

            for r_max_idx, r_max in max_rounds_sorted:
                r_max_street = str(r_max.street).split('、')[0]
                r_max_district = self.street_district.get(r_max_street, "other")
                for r_min_idx, r_min in min_rounds_sorted:
                    r_min_street = str(r_min.street).split('、')[0]
                    r_min_district = self.street_district.get(r_min_street, "other")

                    # 0. 片区校验：交换后仅禁止同时含南部与北部，含中部的多片区组合允许
                    max_new_streets = set(max_veh["streets"])
                    max_new_streets.discard(r_max_street)
                    max_new_streets.add(r_min_street)
                    min_new_streets = set(min_veh["streets"])
                    min_new_streets.discard(r_min_street)
                    min_new_streets.add(r_max_street)

                    # 由交换后的街道集合推导片区集合
                    max_new_districts = set(self.street_district.get(s, "other") for s in max_new_streets)
                    min_new_districts = set(self.street_district.get(s, "other") for s in min_new_streets)
                    # 任一车同时出现 south 与 north 即非法
                    if ({"south", "north"}.issubset(max_new_districts)
                            or {"south", "north"}.issubset(min_new_districts)):
                        continue

                    # 1. 交换后点数校验（绝对红线）
                    new_max_point = max_veh["sum_point"] - r_max.point_count + r_min.point_count
                    new_min_point = min_veh["sum_point"] - r_min.point_count + r_max.point_count
                    if new_max_point > self.max_point_per_vehicle or new_min_point > self.max_point_per_vehicle:
                        continue

                    # 2. 街道避让校验
                    valid = True
                    for s in max_new_streets:
                        if s not in self.exception_streets:
                            cnt = sum(1 for r in max_veh["rounds"]
                                      if str(r.street).split('、')[0] == s and r is not r_max)
                            if r_min_street == s:
                                cnt += 1
                            if cnt > 1:
                                valid = False
                                break
                    if not valid:
                        continue
                    for s in min_new_streets:
                        if s not in self.exception_streets:
                            cnt = sum(1 for r in min_veh["rounds"]
                                      if str(r.street).split('、')[0] == s and r is not r_min)
                            if r_max_street == s:
                                cnt += 1
                            if cnt > 1:
                                valid = False
                                break
                    if not valid:
                        continue

                    # 3. 连片度校验：交换后跨度不能超过软上限
                    max_span_new = self._calc_street_cluster_span(max_new_streets, street_dist_cache)
                    min_span_new = self._calc_street_cluster_span(min_new_streets, street_dist_cache)
                    if max_span_new > self.street_cluster_soft_span or min_span_new > self.street_cluster_soft_span:
                        continue

                    # 4. 交换后负载差更小才执行
                    new_max_score = self._calc_load_score({
                        **max_veh,
                        "sum_point": new_max_point,
                        "sum_bin": max_veh["sum_bin"] - r_max.total_bin + r_min.total_bin,
                        "sum_dist": max_veh["sum_dist"] - r_max.total_distance + r_min.total_distance,
                        "sum_time": max_veh["sum_time"] - r_max.total_time + r_min.total_time
                    })
                    new_min_score = self._calc_load_score({
                        **min_veh,
                        "sum_point": new_min_point,
                        "sum_bin": min_veh["sum_bin"] - r_min.total_bin + r_max.total_bin,
                        "sum_dist": min_veh["sum_dist"] - r_min.total_distance + r_max.total_distance,
                        "sum_time": min_veh["sum_time"] - r_min.total_time + r_max.total_time
                    })
                    old_diff = abs(scores[max_idx] - scores[min_idx])
                    new_diff = abs(new_max_score - new_min_score)
                    if new_diff >= old_diff:
                        continue

                    # 执行交换
                    max_veh["rounds"][r_max_idx], min_veh["rounds"][r_min_idx] = \
                        min_veh["rounds"][r_min_idx], max_veh["rounds"][r_max_idx]

                    max_veh["sum_point"] = new_max_point
                    max_veh["sum_bin"] = max_veh["sum_bin"] - r_max.total_bin + r_min.total_bin
                    max_veh["sum_dist"] = max_veh["sum_dist"] - r_max.total_distance + r_min.total_distance
                    max_veh["sum_time"] = max_veh["sum_time"] - r_max.total_time + r_min.total_time
                    max_veh["streets"] = max_new_streets
                    max_veh["districts"] = max_new_districts

                    min_veh["sum_point"] = new_min_point
                    min_veh["sum_bin"] = min_veh["sum_bin"] - r_min.total_bin + r_max.total_bin
                    min_veh["sum_dist"] = min_veh["sum_dist"] - r_min.total_distance + r_max.total_distance
                    min_veh["sum_time"] = min_veh["sum_time"] - r_min.total_time + r_max.total_time
                    min_veh["streets"] = min_new_streets
                    min_veh["districts"] = min_new_districts

                    moved = True
                    break
                if moved:
                    break
            if not moved:
                break
        return vehicles

    def _resync_vehicle_sum(self, veh):
        """从轮次重新汇总车辆的点位、桶数、距离、时长、街道与片区集合"""
        veh["sum_point"] = sum(r.point_count for r in veh["rounds"])
        veh["sum_bin"] = round(sum(r.total_bin for r in veh["rounds"]), 2)
        veh["sum_dist"] = sum(r.total_distance for r in veh["rounds"])
        veh["sum_time"] = sum(r.total_time for r in veh["rounds"])
        streets = set()
        for r in veh["rounds"]:
            for p in r.points:
                streets.add(p.street)
        veh["streets"] = streets
        veh["districts"] = set(self.street_district.get(s, "other") for s in streets)

    def _rebalance_points_within_street(self, vehicles):
        """
        同街道轮次内点位再平衡：
        在“共享同一街道轮次”的重车与轻车之间迁移点位，以同小区（点位名称）为
        最小成组单元，优先迁移0桶/小桶组，削平车辆间点位数差异。
        不改变轮次数、不跨街道、不跨片区，不突破容量40桶、单轮50点、单车120点。
        """
        max_outer = 60
        blocked_pairs = set()  # 已确认无法迁移的车辆对，防止死循环

        for _ in range(max_outer):
            scores = [self._calc_load_score(v) for v in vehicles]

            # 找负载差最大、且存在共享街道轮次的重车/轻车对
            best = None  # (diff, hi, li, street)
            for hi in range(len(vehicles)):
                for li in range(len(vehicles)):
                    if hi == li or scores[hi] <= scores[li]:
                        continue
                    pair_key = (min(hi, li), max(hi, li))
                    if pair_key in blocked_pairs:
                        continue
                    heavy_streets = [str(r.street).split('、')[0] for r in vehicles[hi]["rounds"]]
                    light_streets = {str(r.street).split('、')[0] for r in vehicles[li]["rounds"]}
                    shared = [s for s in heavy_streets if s in light_streets]
                    if not shared:
                        continue
                    diff = scores[hi] - scores[li]
                    # 优先在重车上点数最多的共享街道迁移
                    def heavy_street_max(s):
                        rs = [r for r in vehicles[hi]["rounds"] if str(r.street).split('、')[0] == s]
                        return max((r.point_count for r in rs), default=0)
                    street = max(set(shared), key=heavy_street_max)
                    if best is None or diff > best[0]:
                        best = (diff, hi, li, street)

            if best is None:
                break

            diff, hi, li, street = best
            pair_key = (min(hi, li), max(hi, li))
            # 差异已在均衡阈值内，该车辆对无需再调
            # 综合负载score会稀释点位差异，需同时校验点位数相对差，避免“点数明显失衡但综合score达标”被误判
            point_ratio = abs(vehicles[hi]["sum_point"] - vehicles[li]["sum_point"]) / max(vehicles[li]["sum_point"], 1)
            if (scores[li] > 0 and diff / scores[li] <= BALANCE_RATIO_THRESHOLD
                    and point_ratio <= BALANCE_RATIO_THRESHOLD):
                blocked_pairs.add(pair_key)
                continue

            heavy, light = vehicles[hi], vehicles[li]
            heavy_rounds = [r for r in heavy["rounds"] if str(r.street).split('、')[0] == street]
            light_rounds = [r for r in light["rounds"] if str(r.street).split('、')[0] == street]
            if not heavy_rounds or not light_rounds:
                blocked_pairs.add(pair_key)
                continue
            # 重车选点数最多的轮次迁出，轻车选桶数最少（容量余量最大）的轮次接收
            heavy_round = max(heavy_rounds, key=lambda r: r.point_count)
            light_round = min(light_rounds, key=lambda r: r.total_bin)

            # 目标迁移点数：让两车总点数趋于一致
            target_move = (heavy["sum_point"] - light["sum_point"]) // 2
            if target_move < 1:
                blocked_pairs.add(pair_key)
                continue

            # 以点位名称（同小区）分组，保持原顺序；组按总桶数升序（0桶/小桶优先）
            groups = {}
            for p in heavy_round.points:
                groups.setdefault(p.name, []).append(p)
            group_list = sorted(groups.items(),
                                key=lambda kv: (sum(x.bin_num for x in kv[1]), len(kv[1])))

            cap_bin_left = VEHICLE_MAX_CAPACITY - light_round.total_bin
            cap_point_left = self.max_points_per_round - light_round.point_count
            veh_point_left = self.max_point_per_vehicle - light["sum_point"]

            to_move = []
            moved_bin = 0.0
            moved_cnt = 0
            for _, gpoints in group_list:
                g_bin = sum(x.bin_num for x in gpoints)
                g_cnt = len(gpoints)
                # 重车该轮移出后不得低于最小点位数
                if heavy_round.point_count - (moved_cnt + g_cnt) < MIN_POINTS_PER_ROUND:
                    continue
                if moved_bin + g_bin > cap_bin_left:
                    continue
                if moved_cnt + g_cnt > cap_point_left:
                    continue
                if moved_cnt + g_cnt > veh_point_left:
                    continue
                to_move.extend(gpoints)
                moved_bin += g_bin
                moved_cnt += g_cnt
                if moved_cnt >= target_move:
                    break

            if not to_move:
                blocked_pairs.add(pair_key)
                continue

            # 执行迁移
            move_ids = {id(p) for p in to_move}
            heavy_round.points = [p for p in heavy_round.points if id(p) not in move_ids]
            light_round.points.extend(to_move)

            # 两个轮次重新最近邻排序 + 2-opt，重算桶数/成本，清空旧时间问题
            for r in (heavy_round, light_round):
                r.points = self._sort_route_nearest(r.points)
                r.points = two_opt(r.points, self.dist_mat)
                r.street = street
                r.point_count = len(r.points)
                r.total_bin = round(sum(p.bin_num for p in r.points), 2)
                r.time_issues = []
                self._refresh_round_cost(r)

            # 重新汇总两车全部指标
            self._resync_vehicle_sum(heavy)
            self._resync_vehicle_sum(light)

            print(f"  点位再平衡：{street} {moved_cnt}点 车辆{hi+1}→车辆{li+1} "
                  f"（车辆{hi+1}={heavy['sum_point']}点，车辆{li+1}={light['sum_point']}点）")

        return vehicles

    def hard_constraint_check(self, vehicles_result):
        """全部硬约束校验，返回错误列表"""
        errors = []
        for vid, veh in enumerate(vehicles_result):
            total_point = sum(len(r.points) for r in veh["rounds"])
            if total_point > self.max_point_per_vehicle:
                errors.append(
                    f"车辆{vid + 1}总点位超限：{total_point} / {self.max_point_per_vehicle}"
                )
            if len(veh["rounds"]) != self.target_rounds_per_vehicle:
                errors.append(
                    f"车辆{vid + 1}轮次数不符：{len(veh['rounds'])} / {self.target_rounds_per_vehicle}"
                )
            # 检查是否形成南北同车（仅 south 与 north 同时出现才非法，含中部的组合合规）
            districts = set(self.street_district.get(s, "other") for s in veh["streets"])
            if {"south", "north"}.issubset(districts):
                errors.append(
                    f"车辆{vid + 1}南北街道同车：{veh['streets']}"
                )
            for rid, r in enumerate(veh["rounds"]):
                street_set_r = set(p.street for p in r.points)
                if len(street_set_r) > 1 and STREET_SPLIT_ENABLE:
                    errors.append(f"车辆{vid + 1}轮次{rid + 1}跨街道（顺路合并）：{street_set_r}")
                if r.total_bin > VEHICLE_MAX_CAPACITY:
                    errors.append(f"车辆{vid + 1}轮次{rid + 1}桶数超限 {r.total_bin}")
                if r.time_issues:
                    for iss in r.time_issues:
                        errors.append(
                            f"车辆{vid + 1}轮次{rid + 1}时间警告：{iss['name']} 预计{iss['arrival']}，{iss['issue']}"
                        )
        return errors

    def run_full_pipeline(self, point_list, vehicle_count, dl_initial_seq=None):
        """完整优化入口"""
        work_points = deepcopy(point_list)
        if dl_initial_seq is not None:
            work_points = dl_initial_seq
        rounds = self.build_rounds(work_points)
        vehicles = self.assign_rounds_to_vehicles(rounds, vehicle_count)
        return vehicles


def calc_original_route_metrics(original_points_list, dist_mat, time_mat, depot_idx=0):
    """计算原始路单顺序的总指标（作为优化前基准）"""
    total_dist = 0
    total_time = 0
    total_bin = 0
    total_points = 0
    for points in original_points_list:
        cost = calc_route_cost(points, dist_mat, time_mat, depot_idx)
        total_dist += cost["dist"]
        total_time += cost["time"]
        total_bin += cost["bin"]
        total_points += len(points)
    total_dist_km = total_dist / 1000
    total_time_min = total_time / 60
    avg_bin = total_bin / len(original_points_list) if original_points_list else 0
    return {
        "总行驶距离(km)": round(total_dist_km, 2),
        "平均装载量(桶)": round(avg_bin, 2),
        "总作业时长(分钟)": round(total_time_min, 2),
        "总点位数量": total_points,
        "总轮次数": len(original_points_list)
    }
