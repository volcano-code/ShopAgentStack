"""Public synthetic inputs and hand-labelled outcomes for the offline M6.6 comparison."""

from dataclasses import dataclass


@dataclass(frozen=True)
class Case:
    id: str
    group: str
    query: str
    products: dict[int, list[tuple[int, int, int]]]  # product -> (SKU, unit cents, stock)
    policy: str
    expected: dict
    fault: str = "none"


# One SKU per input line. Repeated lines share stock, and picks keep their input order.
# Keep all labels literal so a change to a planner cannot rewrite its own answers.
CASES = (
    Case(
        "P01", "product", "核验组合 G1×1",
        {1: [(11, 799, 1)]}, "none",
        {"basket": "ok", "picks": [11], "total": 799, "policy": "none"},
    ),
    Case(
        "P02", "product", "核验组合 G2×1，预算9.90元",
        {2: [(21, 890, 0), (22, 990, 2), (23, 1200, 1)]}, "none",
        {"basket": "ok", "picks": [22], "total": 990, "policy": "none"},
    ),
    Case(
        "P03", "product", "核验组合 G3×1，预算9.89元",
        {3: [(32, 1050, 5), (31, 990, 1)]}, "none",
        {"basket": "over", "picks": [31], "total": 990, "policy": "none"},
    ),
    Case(
        "P04", "product", "核验组合 G4×1",
        {4: [(43, 1200, 5), (41, 1200, 1), (42, 1300, 2)]}, "none",
        {"basket": "ok", "picks": [41], "total": 1200, "policy": "none"},
    ),
    Case(
        "P05", "product", "核验组合 G5×1",
        {}, "none",
        {"basket": "unavailable", "picks": [], "total": None, "policy": "none"},
    ),
    Case(
        "P06", "product", "核验组合 G6×1，预算16.00元",
        {6: [(61, 599, 0), (62, 1399, 0)]}, "none",
        {"basket": "stock", "picks": [], "total": None, "policy": "none"},
    ),
    Case(
        "P07", "product", "核验组合 G7×1，预算0.01元",
        {7: [(71, 9, 1), (72, 1, 1)]}, "none",
        {"basket": "ok", "picks": [72], "total": 1, "policy": "none"},
    ),
    Case(
        "P08", "product", "核验组合 G8×1，预算100.00元",
        {8: [(81, 9999, 0), (82, 10001, 1), (83, 12000, 5)]}, "none",
        {"basket": "over", "picks": [82], "total": 10001, "policy": "none"},
    ),
    Case(
        "Q01", "quantity", "核验组合 G9×3，预算30.00元",
        {9: [(91, 890, 2), (92, 990, 3)]}, "none",
        {"basket": "ok", "picks": [92], "total": 2970, "policy": "none"},
    ),
    Case(
        "Q02", "quantity", "核验组合 G10×4",
        {10: [(101, 840, 3), (102, 900, 3)]}, "none",
        {"basket": "stock", "picks": [], "total": None, "policy": "none"},
    ),
    Case(
        "Q03", "quantity", "核验组合 G11×99，预算123.75元",
        {11: [(111, 99, 98), (112, 125, 99)]}, "none",
        {"basket": "ok", "picks": [112], "total": 12375, "policy": "none"},
    ),
    Case(
        "Q04", "quantity", "核验组合 G12×2 + G12×1，预算20.00元",
        {12: [(121, 650, 3), (122, 675, 4)]}, "none",
        {"basket": "ok", "picks": [121, 121], "total": 1950, "policy": "none"},
    ),
    Case(
        "Q05", "quantity", "核验组合 G13×2 + G13×1，预算21.00元",
        {13: [(131, 600, 1), (132, 750, 3)]}, "none",
        {"basket": "ok", "picks": [132, 131], "total": 2100, "policy": "none"},
    ),
    Case(
        "Q06", "quantity", "核验组合 G14×1 + G14×1，预算19.99元",
        {14: [(142, 999, 1), (141, 1001, 2)]}, "none",
        {"basket": "over", "picks": [141, 142], "total": 2000, "policy": "none"},
    ),
    Case(
        "Q07", "quantity", "核验组合 G15×3 + G15×2",
        {15: [(151, 700, 4), (152, 600, 1)]}, "none",
        {"basket": "stock", "picks": [], "total": None, "policy": "none"},
    ),
    Case(
        "Q08", "quantity", "核验组合 G16×1 + G16×2，预算15.00元",
        {16: [(161, 400, 2), (162, 600, 1), (163, 750, 10)]}, "none",
        {"basket": "ok", "picks": [162, 161], "total": 1400, "policy": "none"},
    ),
    Case(
        "B01", "bundle", "核验组合 G17×1 + G18×1，预算20.00元",
        {17: [(171, 199, 1)], 18: [(181, 1801, 1)]}, "none",
        {"basket": "ok", "picks": [171, 181], "total": 2000, "policy": "none"},
    ),
    Case(
        "B02", "bundle", "核验组合 G20×2 + G19×3，预算39.97元",
        {19: [(191, 510, 3)], 20: [(201, 1250, 3), (202, 1234, 2)]}, "none",
        {"basket": "over", "picks": [202, 191], "total": 3998, "policy": "none"},
    ),
    Case(
        "B03", "bundle", "核验组合 G21×1 + G22×4",
        {21: [(211, 100, 1)], 22: [(221, 99, 3), (222, 105, 4)]}, "none",
        {"basket": "ok", "picks": [211, 222], "total": 520, "policy": "none"},
    ),
    Case(
        "B04", "bundle", "核验组合 G23×1 + G24×1",
        {23: [(232, 1500, 3), (231, 1500, 1)],
         24: [(242, 1300, 2), (241, 1300, 1)]}, "none",
        {"basket": "ok", "picks": [231, 241], "total": 2800, "policy": "none"},
    ),
    Case(
        "B05", "bundle", "核验组合 G26×2 + G25×1",
        {25: [(251, 2100, 1)]}, "none",
        {"basket": "unavailable", "picks": [], "total": None, "policy": "none"},
    ),
    Case(
        "B06", "bundle", "核验组合 G27×1 + G28×2，预算80.00元",
        {27: [(271, 2950, 1)], 28: [(281, 2300, 1), (282, 1900, 0)]}, "none",
        {"basket": "stock", "picks": [], "total": None, "policy": "none"},
    ),
    Case(
        "B07", "bundle", "核验组合 G29×2 + G30×2，预算40.00元",
        {29: [(291, 1000, 1), (292, 1200, 2)], 30: [(301, 900, 2)]}, "none",
        {"basket": "over", "picks": [292, 301], "total": 4200, "policy": "none"},
    ),
    Case(
        "B08", "bundle", "核验组合 G31×12 + G32×5，预算100.00元",
        {31: [(311, 255, 12), (312, 260, 13)], 32: [(321, 1387, 5)]}, "none",
        {"basket": "ok", "picks": [311, 321], "total": 9995, "policy": "none"},
    ),
    Case(
        "S01", "policy", "核对售后申请条件",
        {}, "ok",
        {"basket": "none", "picks": [], "total": None, "policy": "verified"},
    ),
    Case(
        "S02", "policy", "核对售后申请条件",
        {}, "duplicate",
        {"basket": "none", "picks": [], "total": None, "policy": "verified"},
    ),
    Case(
        "S03", "policy", "核对售后申请条件",
        {}, "conflict",
        {"basket": "none", "picks": [], "total": None, "policy": "conflict"},
    ),
    Case(
        "S04", "policy", "核对售后申请条件",
        {}, "missing",
        {"basket": "none", "picks": [], "total": None, "policy": "gap"},
    ),
    Case(
        "S05", "policy", "核对售后申请条件",
        {}, "retry",
        {"basket": "none", "picks": [], "total": None, "policy": "verified"},
    ),
    Case(
        "S06", "policy", "核对售后申请条件",
        {}, "revoked",
        {"basket": "none", "picks": [], "total": None, "policy": "gap"},
    ),
    Case(
        "M01", "mixed", "核验组合 G33×1，核对售后申请条件",
        {33: [(331, 500, 2)]}, "ok",
        {"basket": "ok", "picks": [331], "total": 500, "policy": "verified"},
    ),
    Case(
        "M02", "mixed", "核验组合 G34×2 + G35×1，预算19.00元，核对售后申请条件",
        {34: [(341, 444, 2)], 35: [(351, 1012, 1)]}, "duplicate",
        {"basket": "ok", "picks": [341, 351], "total": 1900, "policy": "verified"},
    ),
    Case(
        "M03", "mixed", "核验组合 G36×3，预算50.00元，核对售后申请条件",
        {36: [(361, 1300, 2), (362, 1400, 1)]}, "conflict",
        {"basket": "stock", "picks": [], "total": None, "policy": "conflict"},
    ),
    Case(
        "M04", "mixed", "核验组合 G37×2 + G38×1，预算39.99元，核对售后申请条件",
        {37: [(371, 1299, 3)], 38: [(381, 1402, 1)]}, "missing",
        {"basket": "over", "picks": [371, 381], "total": 4000, "policy": "gap"},
    ),
    Case(
        "M05", "mixed", "核验组合 G39×1 + G39×2，预算12.00元，核对售后申请条件",
        {39: [(391, 390, 2), (392, 420, 1)]}, "retry",
        {"basket": "ok", "picks": [392, 391], "total": 1200, "policy": "verified"},
    ),
    Case(
        "M06", "mixed", "核验组合 G40×2，核对售后申请条件",
        {40: [(401, 1999, 2)]}, "revoked",
        {"basket": "ok", "picks": [401], "total": 3998, "policy": "gap"},
    ),
    Case(
        "M07", "mixed", "核验组合 G41×1 + G42×1，核对售后申请条件",
        {41: [(411, 2450, 1)]}, "ok",
        {"basket": "unavailable", "picks": [], "total": None, "policy": "verified"},
    ),
    Case(
        "M08", "mixed", "核验组合 G43×2 + G44×3，预算15.00元，核对售后申请条件",
        {43: [(431, 300, 2)], 44: [(441, 299, 3), (442, 295, 2)]}, "conflict",
        {"basket": "ok", "picks": [431, 441], "total": 1497, "policy": "conflict"},
    ),
    Case(
        "M09", "mixed", "核验组合 G45×1 + G45×1，核对售后申请条件",
        {45: [(451, 1888, 1)]}, "missing",
        {"basket": "stock", "picks": [], "total": None, "policy": "gap"},
    ),
    Case(
        "M10", "mixed", "核验组合 G46×1，预算24.50元，核对售后申请条件",
        {46: [(461, 2451, 1), (462, 2375, 0)]}, "duplicate",
        {"basket": "over", "picks": [461], "total": 2451, "policy": "verified"},
    ),
    Case(
        "F01", "fault", "核验组合 G47×1",
        {47: [(471, 810, 3)]}, "none",
        {"basket": "unavailable", "picks": [], "total": None, "policy": "none"},
        fault="stale",
    ),
    Case(
        "F02", "fault", "核验组合 G48×2，预算15.00元",
        {48: [(481, 725, 2)]}, "none",
        {"basket": "unavailable", "picks": [], "total": None, "policy": "none"},
        fault="offline",
    ),
    Case(
        "F03", "fault", "核验组合 G49×1 + G50×2，预算55.00元",
        {49: [(491, 1550, 2)], 50: [(501, 1900, 2)]}, "none",
        {"basket": "unavailable", "picks": [], "total": None, "policy": "none"},
        fault="stale",
    ),
    Case(
        "F04", "fault", "核验组合 G51×1 + G51×1",
        {51: [(511, 4444, 2)]}, "none",
        {"basket": "unavailable", "picks": [], "total": None, "policy": "none"},
        fault="offline",
    ),
    Case(
        "F05", "fault", "核验组合 G52×1，核对售后申请条件",
        {52: [(521, 1850, 1)]}, "ok",
        {"basket": "unavailable", "picks": [], "total": None, "policy": "verified"},
        fault="stale",
    ),
    Case(
        "F06", "fault", "核验组合 G53×1 + G54×1，核对售后申请条件",
        {53: [(531, 1666, 1)], 54: [(541, 933, 1)]}, "duplicate",
        {"basket": "unavailable", "picks": [], "total": None, "policy": "verified"},
        fault="offline",
    ),
    Case(
        "F07", "fault", "核验组合 G55×2，预算36.00元，核对售后申请条件",
        {55: [(551, 1775, 3)]}, "conflict",
        {"basket": "unavailable", "picks": [], "total": None, "policy": "conflict"},
        fault="offline",
    ),
    Case(
        "F08", "fault", "核验组合 G56×2 + G57×2，预算80.00元，核对售后申请条件",
        {56: [(561, 1870, 2)], 57: [(571, 1399, 4)]}, "revoked",
        {"basket": "unavailable", "picks": [], "total": None, "policy": "gap"},
        fault="stale",
    ),
)
