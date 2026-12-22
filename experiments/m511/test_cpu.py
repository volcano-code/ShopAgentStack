import pytest
from .cpu import validate


def test_restricted_cpu_transport():
    request = dict(
        model="base",
        messages=[
            dict(role="system", content="选择"),
            dict(role="user", content="A 笔筒"),
        ],
        max_tokens=16,
        temperature=0,
        chat_template_kwargs={"enable_thinking": False},
    )
    validate(request)
    for edit in (
        dict(model="other"),
        dict(max_tokens=17),
        dict(messages=[]),
        dict(max_tokens=True),
        dict(temperature=0.5),
    ):
        with pytest.raises(ValueError):
            validate(dict(request, **edit))
