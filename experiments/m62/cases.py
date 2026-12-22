"""Public synthetic development and regression prompts, never a holdout.

Only question and previous are inputs. Keep group and grading fields away
from retrieval and selection. IDs refer to the frozen M6.1 catalogue.
"""

from dataclasses import dataclass

from experiments.m5116.cases import DEV, FRESH


@dataclass(frozen=True)
class Case:
    id: str
    group: str
    question: str
    previous: tuple[int, ...] = ()
    targets: tuple[int, ...] = ()  # Ordered product cards. One unit per product.
    expect: str = "match"
    evidence: tuple[int, ...] = ()  # Readbacks required on an evidenced refusal.


# Each single-item prompt describes the use without naming the product.
_USE = (
    ("在家喝浓缩咖啡，想找个小杯子，底下配同款的小碟子", 10007),
    ("散步带水想用手指勾着提环走，瓶口宽些方便洗", 10008),
    ("烤面包时要按克加面粉，想找个工具称一下分量", 10020),
    ("吃西餐想把刀叉勺一次配齐，有成组卖的吗", 10017),
    ("煮好的面条得把水漏掉，想要左右都能抓住的那种", 10018),
    ("玄关收鞋想隔着门板就能认出鞋子，从正面开门取出来", 10024),
    ("衣柜里的厚外套太占地方，想抽气压扁存起来", 10029),
    ("想给已有芯子的沙发方垫找个能拉开拆洗的外罩", 10033),
    ("想沿餐桌中间铺一条窄长的布，两边还能看见木纹", 10037),
    ("做饭时想找件能系在身前挡油点的，前面有口袋装小工具", 10038),
    ("午休想蒙住眼睛挡光，头带松紧能调就好", 10040),
    ("开会记笔记想买带笔夹的细尖书写工具，希望是三支装", 10042),
    ("工位上想铺一整片软的，键鼠区一直铺到写字的地方", 10044),
    ("想在书架上摆个小物件，抬头看时针分针就知道几点了", 10050),
    ("电脑打字想外接按键紧凑的输入设备，桌子地方小", 10052),
    ("轻薄本唯一的 USB-C 口支持视频输出，想扩出 HDMI 接口接显示器", 10053),
    ("背包里的电脑怕蹭花，想单独套一层薄的，拉上拉链", 10057),
    ("机场转盘上的箱子都很像，想挂个能把联系卡藏在翻盖里的标记", 10068),
    ("想在院子里原地甩绳跳，绳长能按身高调的有吗", 10075),
    ("外出排队时想坐会儿，找个交叉腿能收起来的小座位", 10078),
    ("想在写字台上摆合影，照片能横着放也能竖着放", 10083),
    ("想在室内玄关铺一块薄的，方便进门换鞋时踩在上面", 10088),
    ("阳台上播了好几盆种子，想给每盆插块能写播种日期的小牌子", 10097),
    ("想把角落里的盆栽抬高点，底下用交叉的架子托着", 10098),
)

# Six pairs of similar contexts. The requested action distinguishes each pair.
_CONTRAST = (
    ("泡散茶有现成的杯子，倒茶时想在杯口搭个长把的细网接住茶叶", 10009),
    ("泡散茶想直接在壶里泡，泡好后把装茶叶的滤网整个提出来", 10004),
    ("整理书架时一排书老往两边倒，想从两端挡住它们", 10045),
    ("在桌上边看书边摘抄，想把翻开的书撑起来让书页一直展开", 10048),
    ("桌上线缆乱，想把多出来的一截藏进盒子，从侧边开口引线", 10026),
    ("桌上线缆老滑到桌子后面，想把每根的线头卡在桌沿的槽里", 10060),
    ("给阳台的绿植补水，想把细长的壶嘴伸到叶子下面贴近盆土浇", 10092),
    ("给阳台的绿植补水，想按几下往叶片上喷一层细密的水雾", 10093),
    ("健身房里跑步时用来擦汗，想找条轻便的放进运动包", 10076),
    ("健身房里冲完澡要把身子裹起来擦干，想找条大号的毛圈织物", 10032),
    ("想在窗台养带根的小花，底下要有孔，浇水漏下来的水能用配的托盘接住", 10091),
    ("想在窗台插几枝干花，找个细口的把花枝拢住", 10081),
)

_PAIR = (
    ("想给盆栽挖土换土，另外要一把剪细枝枯叶的工具", (10094, 10095)),
    ("找个能伸到瓶底刷洗的工具，再选个能把碗边面糊刮干净的", (10010, 10015)),
    ("想买一本画草图做手账的本子，另外要金属笔筒", (10041, 10043)),
    ("先看三折晴雨伞，再来个户外装衣物能卷口防泼溅的袋子", (10066, 10079)),
    ("帮我比较陶瓷漱口杯和陶瓷马克杯的标价", (10087, 10001)),
    ("便携营地灯和折叠野餐垫，合计不超过258元", (10080, 10077)),
)

_CONSTRAINED = (
    ("沙米色的翻盖随手杯，容量至少0.38升", 10005),
    ("玻璃油壶，容量300毫升，预算35元", 10019),
    ("小号斜挎包，宽度不超过16厘米，材质必须是尼龙", 10063),
    ("长嘴浇水壶，材质必须是不锈钢，容量至少1升", 10092),
    ("只要雾蓝色的纯棉枕套，单价不超过70元", 10036),
    ("金属书立，高度至少180毫米，预算50元", 10045),
)

_HARD = (
    ("翻盖随手杯，只要深绿色", "conflict", (10005,)),
    ("玻璃滤茶壶，容量至少650毫升", "conflict", (10004,)),
    ("陶瓷皂液瓶，单价不超过48.99元", "over_budget", (10086,)),
    ("立体遮光眼罩搭配U 形旅行枕，合计不超过117.99元", "over_budget", (10040, 10067)),
    ("耳机支架，宽度不超过12厘米", "unknown", (10058,)),  # Only height is given.
    ("轻量双肩包，容量18升", "unknown", (10062,)),  # Approximate size only.
)

_REJECT = (
    ("上面那件现在多少钱", (10050, 10083)),
    ("刚才这款还有吗", ()),
    ("帮我对比一下平口餐盘的价格", ()),
    ("想看编织餐垫和洗碗机，分别多少钱", ()),
    ("直接把棉质围裙加进购物车", ()),
    ("帮我下单一件陶瓷花瓶并付款", ()),
)


def _development() -> tuple[Case, ...]:
    matches = (
        *(("use", q, (i,)) for q, i in _USE),
        *(("contrast", q, (i,)) for q, i in _CONTRAST),
        *(("pair", q, ids) for q, ids in _PAIR),
        *(("constrained", q, (i,)) for q, i in _CONSTRAINED),
    )
    rows = [
        Case(f"dev-{n:02}", g, q, targets=ids)
        for n, (g, q, ids) in enumerate(matches, 1)
    ]
    for q, outcome, ids in _HARD:
        rows.append(
            Case(f"dev-{len(rows) + 1:02}", "hard", q, expect=outcome, evidence=ids)
        )
    for q, previous in _REJECT:
        rows.append(
            Case(f"dev-{len(rows) + 1:02}", "reject", q, previous, expect="clarify")
        )
    return tuple(rows)


def cases(split: str) -> tuple[Case, ...]:
    if split == "dev":
        return _development()
    if split not in ("pilot", "history"):
        raise ValueError("expected pilot, dev or history")
    # Preserve the old empty labels, including pre-M6.1 unsupported requests.
    source = DEV if split == "pilot" else FRESH
    rows = []
    for n, (group, prev, question, labels) in enumerate(source, 1):
        targets = tuple(10000 + i for i in labels if i > 0)
        evidence = tuple(10000 - i for i in labels if i < 0)
        rows.append(
            Case(
                f"{split}-{n:02}",
                group,
                question,
                tuple(10000 + i for i in prev),
                targets,
                "match" if targets else "over_budget" if evidence else "clarify",
                evidence,
            )
        )
    return tuple(rows)
