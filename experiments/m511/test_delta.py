from .delta import probe
import sqlite3


def test_delta_does_not_keep_deleted_documents_or_recode_the_whole_catalogue():
    records = []

    def encode(texts):
        records.append(len(texts))
        return [[1.0, 0.0] for _ in texts]

    before = {"a": "one", "b": "two", "c": "three"}
    result = probe(sqlite3.connect(":memory:"), before, "version", encode)
    assert result["sizes"] == [3, 3, 3, 2, 3]
    assert records == [3, 1, 1]
    assert before == {"a": "one", "b": "two", "c": "three"}
