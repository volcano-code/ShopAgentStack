from experiments.m511.index import search


def test_same_document_must_support_both_objects():
    docs = {
        "甲": "备忘册 记录行程也能整理照片",
        "乙": "硬壳笔套 保护笔身",
        "丙": "行程规划本",
    }
    vectors = {k: [1.0, 0.0] for k in docs}

    def find(q):
        return search(q, docs, vectors, [1.0, 0.0], lambda q, rows: [0.85, 0.5, 0.2])[
            "joint"
        ]

    assert find("我要用来记录行程和照片的本子") == ["甲"]
    assert find("想同时记录行程与工作周报") == []
    assert find("记录行程") == []
    assert find("整理照片跟照片") == []
