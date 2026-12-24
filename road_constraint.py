# -*- coding:utf-8 -*-
"""
点位进出路径约束模块
作用：强制车辆从指定道路/大门进出该点位，路径规划将经过该入口点
配置规则：
- key：收运点位名称，必须与Excel数据表中的「收运点位名称」完全一致
- value：对应大门/入口的经纬度坐标（高德GCJ-02坐标系）
"""

# 点位入口路径约束配置
POINT_ENTRY_CONFIG = {
    # 1. 中虹公寓、复宏小区 → 车站北路进出 ,
    "中虹公寓": {"lng": 121.477082, "lat": 31.297069},

    # 2、复宏小区（分地址区分）
    "复宏小区|水电路1321弄41号": {"lng": 121.477292, "lat": 31.294696},  # 车站南路进出
    "复宏小区|水电路1321弄22号": {"lng": 121.477082, "lat": 31.297069},  # 车站北路进出

    # 3. 万安路1323弄 → 广粤路门进出
    #"万安路1323弄": {"lng": 121.467198, "lat": 31.302154},

    # 4. 江杨家园4个点位 → 三门路进出
    "江杨家园": {"lng": 121.470396, "lat": 31.310525},

    # 5. 溧阳华府4个点位 → 物华路门进出
    "溧阳华府": {"lng": 121.489117, "lat": 31.262898},
}


def get_point_route_coord(point):
    """
    获取点位的「路径计算坐标」
    - 有入口约束的点位：返回配置的入口坐标
    - 无入口约束的点位：返回点位自身的经纬度坐标
    :param point: 点位对象，需包含 name、lng、lat 属性
    :return: (lng, lat) 用于路径计算的坐标元组
    """
    point_name = getattr(point, "name", "")
    if point_name and point_name in POINT_ENTRY_CONFIG:
        entry = POINT_ENTRY_CONFIG[point_name]
        return entry["lng"], entry["lat"]
    return point.lng, point.lat
