"""Public development pairs. Each second member changes one requirement."""

from dataclasses import dataclass


@dataclass(frozen=True)
class Pair:
    key: str
    products: tuple[int, ...]  # IDs from scripts/catalog-lib.mjs
    accept: str
    reject: str
    reason: str = "conflict"
    quantity: int = 1
    variant: str = "seed"
    chosen: int | None = None  # First SKU, only when different from product ID
    first_turn: str = ""


HISTORY = (
    Pair("pen", (10043,), "只要奶油白的金属笔筒", "只要黑色的金属笔筒"),
    Pair("tray", (10025,), "只要浅灰色的绒面首饰盘", "只要红色的绒面首饰盘"),
    Pair("folder", (10046,), "只要深灰色的风琴文件夹", "只要粉色的风琴文件夹"),
    Pair("scale", (10020,), "只要银灰色的厨房电子秤", "只要金色的厨房电子秤"),
    Pair("mouse", (10051,), "只要石墨灰的无线鼠标", "只要白色的无线鼠标"),
    Pair("pen-cap", (10043,), "找个金属笔筒，预算35元", "找个金属笔筒，预算34.99元", "over_budget"),
    Pair("tray-cap", (10025,), "找个绒面首饰盘，预算45元", "找个绒面首饰盘，预算44.99元", "over_budget"),
)

DEVELOPMENT = (
    Pair("color", (10058,), "只要黑色的耳机支架", "只要白色的耳机支架"),
    Pair("exclude", (10043,), "金属笔筒，不要红色", "金属笔筒，不要奶油白"),
    Pair("exclude-gray", (10025,), "绒面首饰盘，不接受深灰色", "绒面首饰盘，不接受浅灰色"),
    Pair("preference", (10043,), "金属笔筒，黑色优先", "金属笔筒，只要黑色"),
    Pair("alias", (10025,), "只要浅灰的绒面首饰盘", "只要深灰的绒面首饰盘"),
    Pair("material", (10043,), "金属笔筒，材质必须是钢", "金属笔筒，材质必须是玻璃"),
    Pair("plastic", (10008,), "运动水瓶，不要玻璃", "运动水瓶，不要塑料"),
    Pair("compound", (10016,), "玻璃保鲜盒，不要金属", "玻璃保鲜盒，不要塑料"),
    Pair("stainless", (10018,), "双耳沥水篮，材质必须是不锈钢", "双耳沥水篮，材质必须是陶瓷"),
    Pair("ceramic", (10087,), "陶瓷漱口杯，材质必须是陶瓷", "陶瓷漱口杯，材质必须是玻璃"),
    Pair("litres", (10003,), "不锈钢保温杯，容量至少0.5升", "不锈钢保温杯，容量至少0.501升"),
    Pair("ml", (10008,), "运动水瓶，容量至少700毫升", "运动水瓶，容量至少701毫升"),
    Pair("ml-cap", (10006,), "冷水壶，容量不超过1200mL", "冷水壶，容量不超过1199mL"),
    Pair("volume", (10001,), "陶瓷马克杯，容量350mL", "陶瓷马克杯，容量360mL"),
    Pair("volume-range", (10016,), "玻璃保鲜盒，容量0.7至0.8升", "玻璃保鲜盒，容量0.7至0.79升"),
    Pair("height", (10043,), "金属笔筒，高度至少100mm", "金属笔筒，高度至少101mm"),
    Pair("width", (10014,), "榉木切菜板，宽不超过22厘米", "榉木切菜板，宽不超过21厘米"),
    Pair("length", (10010,), "长柄杯刷，长度28厘米", "长柄杯刷，长度27厘米"),
    Pair("metre", (10073,), "弹力带，长度至少1.5米", "弹力带，长度至少1.6米"),
    Pair("decimal", (10072,), "瑜伽砖，高度不超过75mm", "瑜伽砖，高度不超过74mm"),
    Pair("two-fields", (10043,), "奶油白的金属笔筒，高度10厘米", "奶油白的金属笔筒，高度11厘米"),
    Pair(
        "three-fields",
        (10008,),
        "运动水瓶，容量700mL，不要金属，预算45元",
        "运动水瓶，容量700mL，不要金属，预算44.99元",
        "over_budget",
    ),
    Pair("floor", (10051,), "无线鼠标，单价至少89元", "无线鼠标，单价至少89.01元"),
    Pair("quantity", (10043,), "两件金属笔筒合计70元", "两件金属笔筒合计69.99元", "over_budget", 2),
    Pair("unit", (10025,), "两件绒面首饰盘每件不超过45元", "两件绒面首饰盘每件不超过44.99元", "over_budget", 2),
    Pair(
        "scope",
        (10043, 10025),
        "金属笔筒和绒面首饰盘，每件不超过45元",
        "金属笔筒和绒面首饰盘，合计不超过45元",
        "over_budget",
    ),
    Pair(
        "basket",
        (10066, 10080),
        "三折晴雨伞和便携营地灯，两件合计228元",
        "三折晴雨伞和便携营地灯，两件合计227.99元",
        "over_budget",
    ),
    Pair(
        "basket-color",
        (10043, 10025),
        "奶油白的金属笔筒和绒面首饰盘合计80元",
        "奶油白的金属笔筒和绒面首饰盘合计79.99元",
        "over_budget",
    ),
    Pair("first", (10043, 10025), "比较奶油白的金属笔筒和绒面首饰盘", "比较黑色的金属笔筒和绒面首饰盘"),
    Pair("second", (10051, 10046), "比较无线鼠标和深灰色的风琴文件夹", "比较无线鼠标和浅灰色的风琴文件夹"),
    Pair("both", (10043, 10025), "奶油白的金属笔筒和浅灰色的绒面首饰盘", "奶油白的金属笔筒和红色的绒面首饰盘"),
    Pair("revision", (10043,), "改成奶油白", "改成黑色", first_turn="只要奶油白的金属笔筒"),
    Pair(
        "revision-budget",
        (10025,),
        "预算改成45元",
        "预算改成44.99元",
        "over_budget",
        first_turn="浅灰色的绒面首饰盘，预算50元",
    ),
    # Synthetic variants replace the pen holder's SKU facts. The catalogue price remains 35.
    Pair("sku-stock", (10043,), "只要白色的金属笔筒", "只要黑色的金属笔筒", variant="sold", chosen=20043),
    Pair("sku-quantity", (10043,), "两件黑色的金属笔筒", "三件黑色的金属笔筒", quantity=2, variant="limited"),
    Pair(
        "sku-price",
        (10043,),
        "黑色的金属笔筒，预算35.01元",
        "黑色的金属笔筒，预算35元",
        "over_budget",
        variant="limited",
    ),
    Pair("sku-intersection", (10043,), "黑色的金属笔筒，高度10厘米", "黑色的金属笔筒，高度12厘米", variant="limited"),
    Pair(
        "sku-basket",
        (10043, 10025),
        "金属笔筒和绒面首饰盘合计78元",
        "金属笔筒和绒面首饰盘合计77.99元",
        "over_budget",
        variant="limited",
        chosen=20043,
    ),
    Pair("sku-biased", (10043,), "黑色优先的金属笔筒", "必须是黑色的金属笔筒", variant="sold", chosen=20043),
    # Missing evidence. One extra requirement cannot be certified by the seed.
    Pair("absent-color", (10010,), "长柄杯刷，长度至少28厘米", "长柄杯刷，长度至少28厘米，只要黑色", "unknown"),
    Pair("absent-height", (10051,), "石墨灰的无线鼠标", "石墨灰的无线鼠标，高度3厘米", "unknown"),
    Pair("absent-capacity", (10043,), "奶油白的金属笔筒", "奶油白的金属笔筒，容量500毫升", "unknown"),
    Pair("approx", (10021,), "米白色的带盖收纳盒", "米白色的带盖收纳盒，容量12升", "unknown"),
    Pair(
        "unknown-second",
        (10043, 10010),
        "比较奶油白的金属笔筒和长柄杯刷",
        "比较奶油白的金属笔筒和黑色的长柄杯刷",
        "unknown",
    ),
)


@dataclass(frozen=True)
class Case:
    id: str
    group: str
    pair: Pair
    question: str
    expected: str


CASES = tuple(
    Case(f"{group}-{p.key}-{suffix}", group, p, question, expected)
    for group, pairs in (("history", HISTORY), ("development", DEVELOPMENT))
    for p in pairs
    for suffix, question, expected in (("a", p.accept, "match"), ("b", p.reject, p.reason))
)


# (sku_id, available_stock, price, color, height_cm)
PEN_VARIANTS = {
    "limited": ((10043, 2, 35.01, "黑色", 10), (20043, 6, 33, "白色", 12)),
    "sold": ((10043, 0, 35.01, "黑色", 10), (20043, 6, 33, "白色", 12)),
}
CATALOG_SHA256 = "a06321e12ee24759f2797241e9457fe0e1ca2f8355e565fabcb936fd6d68f87e"
