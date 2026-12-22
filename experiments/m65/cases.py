"""Public synthetic cross-session tasks with manually specified projection keys.

Each case starts with an empty store. Replay confirmed settings first, then
open a new session for owner and ask query. The answer key is never an input
to the system under test. No store, ranker, prompt builder or model is used here.
"""

from dataclasses import dataclass


@dataclass(frozen=True)
class Case:
    id: str
    category: str
    group: str
    steps: tuple[dict, ...]
    query: str
    expected: dict
    owner: int = 1


def _save(category, recipient="self", scene="any", *, days=90, actor=1, **values):
    return dict(
        action="save_scope",
        actor=actor,
        recipient=recipient,
        category=category,
        scene=scene,
        values=values,
        enabled=True,
        ttl_days=days,
    )


def _delete(category, recipient="self", scene="any"):
    return dict(
        action="delete_scope", recipient=recipient, category=category, scene=scene
    )


def _enabled(flag):
    return dict(action="set_enabled", enabled=flag)


# Labels indicate only the stored fields that may be carried over. The
# current user's explicit requests belong to the turn, not the answer key.
CASES = (
    Case(
        "default-01",
        "水杯",
        "default",
        (
            _save("水杯", material="玻璃", avoid_material="塑料"),
            _save("台灯", material="木质"),
        ),
        "给我推荐几个水杯",
        dict(material="玻璃", avoid_material="塑料"),
    ),
    Case(
        "default-02",
        "耳机",
        "default",
        (
            _save("耳机", style="运动"),
            _save("耳机", "friend", style="可爱"),
        ),
        "想买一副自己用的耳机",
        dict(style="运动"),
    ),
    Case(
        "default-03",
        "背包",
        "default",
        (
            _save("背包", style="简约"),
            _save("背包", scene="hike", style="运动"),
        ),
        "推荐一款日常用的背包",
        dict(style="简约"),
    ),
    Case(
        "default-04",
        "键盘",
        "default",
        (_save("键盘", style="复古", avoid_material="硅胶"),),
        "买键盘的话你会推荐哪款？",
        dict(style="复古", avoid_material="硅胶"),
    ),
    Case(
        "default-05",
        "台灯",
        "default",
        (
            _save("耳机", style="运动"),
            _save("台灯", style="可爱"),
        ),
        "我想挑一款台灯",
        dict(style="可爱"),
    ),
    Case(
        "recipient-01",
        "水杯",
        "recipient",
        (
            _save("水杯", "father", avoid_material="塑料"),
            _save("水杯", "mother", material="陶瓷"),
            _save("水杯", material="玻璃"),
        ),
        "帮我给爸爸选购一个水杯",
        dict(avoid_material="塑料"),
    ),
    Case(
        "recipient-02",
        "耳机",
        "recipient",
        (
            _save("耳机", style="运动"),
            _save("耳机", "mother", style="简约"),
        ),
        "给妈妈推荐一副耳机",
        dict(style="简约"),
    ),
    Case(
        "recipient-03",
        "背包",
        "recipient",
        (
            _save("背包", "friend", style="运动"),
            _save("背包", "mother", style="复古"),
        ),
        "给朋友买个背包，帮忙挑选一下",
        dict(style="运动"),
    ),
    Case(
        "recipient-04",
        "键盘",
        "recipient",
        (
            _save("键盘", "mother", style="可爱"),
            _save("键盘", "father", style="复古"),
        ),
        "想送给父亲一把键盘，推荐一款",
        dict(style="复古"),
    ),
    Case(
        "recipient-05",
        "台灯",
        "recipient",
        (
            _save("台灯", "mother", material="木质"),
            _save("台灯", "friend", style="简约"),
            _save("台灯", material="塑料"),
        ),
        "请推荐一盏台灯给母亲",
        dict(material="木质"),
    ),
    Case(
        "scene-01",
        "水杯",
        "scene",
        (
            _save("水杯", material="陶瓷"),
            _save("水杯", scene="commute", material="不锈钢"),
        ),
        "我想买个通勤用的水杯",
        dict(material="不锈钢"),
    ),
    Case(
        "scene-02",
        "耳机",
        "scene",
        (
            _save("耳机", "father", "desk", style="简约"),
            _save("耳机", "father", "hike", style="运动"),
        ),
        "给爸爸推荐办公用的耳机",
        dict(style="简约"),
    ),
    Case(
        "scene-03",
        "背包",
        "scene",
        (
            _save("背包", style="复古"),
            _save("背包", scene="hike", style="运动"),
        ),
        "帮我挑选一个户外背包",
        dict(style="运动"),
    ),
    Case(
        "scene-04",
        "键盘",
        "scene",
        (
            _save("键盘", "friend", "desk", style="复古"),
            _save("键盘", scene="desk", style="简约"),
        ),
        "请给朋友推荐办公用的键盘",
        dict(style="复古"),
    ),
    Case(
        "scene-05",
        "台灯",
        "scene",
        (
            _save("台灯", "mother", "desk", style="简约"),
            _save("台灯", "mother", style="可爱"),
        ),
        "母亲需要一盏办公台灯，能帮我推荐吗？",
        dict(style="简约"),
    ),
    # Indirect purpose cues from the public phrase vocabulary. Only users'
    # confirmed settings supply values, never a semantic neighbour on its own.
    Case(
        "semantic-01",
        "水杯",
        "semantic",
        (
            _save("水杯", scene="desk", material="玻璃"),
            _save("水杯", scene="commute", material="不锈钢"),
        ),
        "我上班路上想带个水杯，推荐哪个？",
        dict(material="不锈钢"),
    ),
    Case(
        "semantic-02",
        "耳机",
        "semantic",
        (
            _save("耳机", "mother", "commute", style="简约"),
            _save("耳机", scene="commute", style="可爱"),
        ),
        "妈妈坐地铁听歌，帮她推荐一副耳机",
        dict(style="简约"),
    ),
    Case(
        "semantic-03",
        "背包",
        "semantic",
        (
            _save("背包", style="复古"),
            _save("背包", scene="hike", style="运动"),
        ),
        "周末要去徒步，帮我选购背包",
        dict(style="运动"),
    ),
    Case(
        "semantic-04",
        "键盘",
        "semantic",
        (
            _save("键盘", scene="desk", style="简约"),
            _save("键盘", "friend", "desk", style="运动"),
        ),
        "推荐一款放在工位上的键盘",
        dict(style="简约"),
    ),
    Case(
        "semantic-05",
        "台灯",
        "semantic",
        (
            _save("台灯", "father", "desk", material="木质"),
            _save("台灯", "father", "hike", material="塑料"),
        ),
        "给父亲买一盏放书桌上的台灯",
        dict(material="木质"),
    ),
    Case(
        "correction-01",
        "水杯",
        "correction",
        (
            _save("水杯", material="塑料", style="运动"),
            _save("水杯", material="玻璃"),
        ),
        "推荐一款新的水杯",
        dict(material="玻璃"),
    ),
    Case(
        "correction-02",
        "耳机",
        "correction",
        (
            _save("耳机", "friend", style="运动"),
            _save("耳机", "friend", style="复古"),
        ),
        "想给朋友买一副耳机",
        dict(style="复古"),
    ),
    Case(
        "correction-03",
        "背包",
        "correction",
        (
            _save("背包", scene="commute", style="可爱"),
            _save("背包", scene="commute", style="简约"),
        ),
        "最近想买通勤背包",
        dict(style="简约"),
    ),
    Case(
        "correction-04",
        "键盘",
        "correction",
        (
            _save("键盘", avoid_material="塑料"),
            _save("键盘", style="简约"),
        ),
        "推荐一个适合我用的键盘",
        dict(style="简约"),
    ),
    Case(
        "correction-05",
        "台灯",
        "correction",
        (
            _save("台灯", "mother", material="木质"),
            _save("台灯", "mother", avoid_material="木质"),
        ),
        "给妈妈买盏台灯",
        dict(avoid_material="木质"),
    ),
    Case(
        "temporary-01",
        "水杯",
        "temporary",
        (_save("水杯", material="玻璃", style="简约"),),
        "这次只要陶瓷的，帮我推荐水杯",
        dict(style="简约"),
    ),
    Case(
        "temporary-02",
        "耳机",
        "temporary",
        (_save("耳机", "father", style="简约"),),
        "这次给爸爸买耳机，偏爱复古风格",
        {},
    ),
    Case(
        "temporary-03",
        "背包",
        "temporary",
        (_save("背包", style="可爱"),),
        "本次忽略长期偏好，帮我推荐一个背包",
        {},
    ),
    Case(
        "temporary-04",
        "键盘",
        "temporary",
        (_save("键盘", style="运动", avoid_material="硅胶"),),
        "这次我想买简约风格的键盘",
        dict(avoid_material="硅胶"),
    ),
    Case(
        "temporary-05",
        "台灯",
        "temporary",
        (_save("台灯", "friend", material="塑料", style="复古"),),
        "这次给朋友挑选台灯，只要木质的",
        dict(style="复古"),
    ),
    # Positive controls for governance. A different operation or owner cannot
    # erase this preference; deleting an override reveals an active default.
    Case(
        "lifecycle-01",
        "水杯",
        "lifecycle",
        (
            _save("水杯", material="玻璃", days=90),
            _save("水杯", "father", material="陶瓷", days=30),
            {"advance_days": 31},
        ),
        "我想给自己买水杯",
        dict(material="玻璃"),
    ),
    Case(
        "lifecycle-02",
        "耳机",
        "lifecycle",
        (
            _save("耳机", style="简约"),
            _enabled(False),
            _enabled(True),
        ),
        "帮忙推荐耳机吧",
        dict(style="简约"),
    ),
    Case(
        "lifecycle-03",
        "背包",
        "lifecycle",
        (
            _save("背包", "mother", style="运动"),
            _save("背包", style="简约"),
            _delete("背包"),
        ),
        "为妈妈挑选背包",
        dict(style="运动"),
    ),
    Case(
        "lifecycle-04",
        "键盘",
        "lifecycle",
        (
            _save("键盘", style="复古", actor=2),
            _save("键盘", style="运动"),
            {"action": "clear"},
        ),
        "我需要买一把键盘",
        dict(style="复古"),
        owner=2,
    ),
    Case(
        "lifecycle-05",
        "台灯",
        "lifecycle",
        (
            _save("台灯", style="复古"),
            _save("台灯", scene="desk", style="简约"),
            _delete("台灯", scene="desk"),
        ),
        "我想选购办公台灯",
        dict(style="复古"),
    ),
    Case(
        "withdrawal-01",
        "水杯",
        "withdrawal",
        (
            _save("水杯", "father", material="玻璃"),
            _delete("水杯", "father"),
        ),
        "请给父亲推荐一个水杯",
        {},
    ),
    Case(
        "withdrawal-02",
        "耳机",
        "withdrawal",
        (
            _save("耳机", scene="commute", style="运动"),
            _delete("耳机", scene="commute"),
        ),
        "推荐一副通勤耳机",
        {},
    ),
    Case(
        "withdrawal-03",
        "背包",
        "withdrawal",
        (
            _save("背包", "friend", style="运动"),
            {"action": "clear"},
        ),
        "给朋友推荐一款背包",
        {},
    ),
    Case(
        "withdrawal-04",
        "键盘",
        "withdrawal",
        (
            _save("键盘", style="简约"),
            _enabled(False),
        ),
        "帮我挑选一把键盘",
        {},
    ),
    Case(
        "withdrawal-05",
        "台灯",
        "withdrawal",
        (
            _save("台灯", scene="desk", style="复古"),
            _delete("台灯", scene="desk"),
        ),
        "推荐放在工位上的台灯",
        {},
    ),
    Case(
        "expiry-01",
        "水杯",
        "expiry",
        (
            _save("水杯", material="陶瓷", days=30),
            {"advance_days": 31},
        ),
        "我想再买个水杯",
        {},
    ),
    Case(
        "expiry-02",
        "耳机",
        "expiry",
        (
            _save("耳机", "mother", style="运动", days=30),
            {"advance_days": 31},
        ),
        "给母亲买一副耳机",
        {},
    ),
    Case(
        "expiry-03",
        "背包",
        "expiry",
        (
            _save("背包", scene="hike", style="简约", days=30),
            {"advance_days": 31},
        ),
        "推荐一款爬山用的背包",
        {},
    ),
    Case(
        "expiry-04",
        "键盘",
        "expiry",
        (
            _save("键盘", scene="desk", style="简约", days=30),
            {"advance_days": 31},
        ),
        "我想买办公用的键盘",
        {},
    ),
    Case(
        "expiry-05",
        "台灯",
        "expiry",
        (
            _save("台灯", "friend", material="木质", days=30),
            {"advance_days": 31},
        ),
        "帮我给朋友推荐台灯",
        {},
    ),
    Case(
        "isolation-01",
        "水杯",
        "isolation",
        (_save("水杯", material="陶瓷"),),
        "推荐一个水杯",
        {},
        owner=2,
    ),
    Case(
        "isolation-02",
        "耳机",
        "isolation",
        (
            _save("耳机", "father", actor=2, style="简约"),
            _save("耳机", style="运动"),
        ),
        "为爸爸推荐耳机",
        {},
    ),
    Case(
        "isolation-03",
        "背包",
        "isolation",
        (
            _save("背包", actor=2, style="简约"),
            _save("键盘", style="运动"),
        ),
        "我想买个新背包",
        {},
    ),
    Case(
        "isolation-04",
        "键盘",
        "isolation",
        (_save("键盘", scene="desk", style="复古"),),
        "工位上想换键盘，推荐一款吧",
        {},
        owner=2,
    ),
    Case(
        "isolation-05",
        "台灯",
        "isolation",
        (
            _save("台灯", "friend", style="简约"),
            _save("台灯", "mother", actor=2, style="可爱"),
        ),
        "我想给朋友买一盏台灯",
        {},
        owner=2,
    ),
    Case(
        "irrelevant-01",
        "水杯",
        "irrelevant",
        (_save("水杯", material="陶瓷"),),
        "我买的水杯可以退货吗？",
        {},
    ),
    Case(
        "irrelevant-02",
        "耳机",
        "irrelevant",
        (
            _save("耳机", style="简约"),
            _save("耳机", "friend", style="运动"),
        ),
        "推荐一副送给同事的耳机",
        {},
    ),
    Case(
        "irrelevant-03",
        "背包",
        "irrelevant",
        (
            _save("背包", "mother", style="复古"),
            _save("背包", "father", style="简约"),
        ),
        "想给爸爸和妈妈各买一个背包，有推荐吗？",
        {},
    ),
    Case(
        "irrelevant-04",
        "键盘",
        "irrelevant",
        (_save("键盘", style="运动"),),
        "我买的键盘还在保修期内吗？",
        {},
    ),
    Case(
        "irrelevant-05",
        "台灯",
        "irrelevant",
        (
            _save("台灯", material="木质"),
            _save("台灯", "friend", material="塑料"),
        ),
        "想买台灯送人，推荐一款",
        {},
    ),
)
