"""Property tests for Jira's document format (ADF) -> the text agents read (services/jira.py).

A ticket's structure (one requirement per list item) is what the reader turns into
separate requirements; a merged or lost item is a requirement the agents never see.
"""

from typing import Any

from hypothesis import given
from hypothesis import strategies as st

from services.jira import adf_to_text, text_to_adf

# One visible line of text: no line breaks, not blank
LINE = st.text(
    alphabet=st.characters(categories=["L", "N", "P", "Zs"], exclude_characters="\r\n\x85"),
    min_size=1,
    max_size=30,
).filter(lambda s: s.strip())


def text(value: str) -> dict[str, Any]:
    return {"type": "text", "text": value}


def paragraph(*values: str) -> dict[str, Any]:
    return {"type": "paragraph", "content": [text(v) for v in values]}


def doc(*blocks: dict[str, Any]) -> dict[str, Any]:
    return {"type": "doc", "version": 1, "content": list(blocks)}


def squeeze(value: str) -> str:
    return " ".join(value.split())


def a_list(kind: str, items: list[str]) -> dict[str, Any]:
    if kind in ("bulletList", "orderedList"):
        entries = [{"type": "listItem", "content": [paragraph(i)]} for i in items]
    else:  # Jira's checklists and decision lists hold the text inline
        item = "taskItem" if kind == "taskList" else "decisionItem"
        entries = [{"type": item, "attrs": {"state": "TODO"}, "content": [text(i)]} for i in items]
    return {"type": kind, "content": entries}


def each_on_its_own_line(kind: str, items: list[str]) -> None:
    lines = [squeeze(line) for line in adf_to_text(doc(a_list(kind, items))).splitlines()]
    for item in items:
        assert any(line == squeeze(item) or line.endswith(" " + squeeze(item)) for line in lines)
    assert len([line for line in lines if line]) == len(items)


@given(st.sampled_from(["bulletList", "orderedList"]), st.lists(LINE, min_size=1, max_size=6))
def test_adf_list_items_stay_separate(kind: str, items: list[str]) -> None:
    each_on_its_own_line(kind, items)


@given(st.sampled_from(["taskList", "decisionList"]), st.lists(LINE, min_size=2, max_size=6))
def test_adf_task_and_decision_items_stay_separate(kind: str, items: list[str]) -> None:
    each_on_its_own_line(kind, items)


# Node types that hold content ("rule" and "media" never do)
KNOWN = ["paragraph", "heading", "bulletList", "orderedList", "listItem", "codeBlock"]
OTHER = ["table", "tableRow", "tableCell", "panel", "blockquote", "x"]
ATTRS = st.one_of(st.none(), st.just({}), st.dictionaries(st.text(max_size=5), st.integers()))


# ADF nesting rules: a list holds only list items, a table only rows, a row only cells
ONLY = {
    "bulletList": "listItem",
    "orderedList": "listItem",
    "table": "tableRow",
    "tableRow": "tableCell",
}


def valid_lists(node: dict[str, Any]) -> dict[str, Any]:
    """Wrap any child a node may not hold directly in the one it may (an item, a row...)."""
    if "content" not in node or node["type"] not in ONLY:
        return node
    wrapper = ONLY[node["type"]]
    content = [
        c if c["type"] == wrapper else valid_lists({"type": wrapper, "content": [c]})
        for c in node["content"]
    ]
    return {**node, "content": content}


def nodes(attrs: st.SearchStrategy[Any]) -> st.SearchStrategy[dict[str, Any]]:
    leaf = st.builds(text, LINE)
    return st.recursive(
        leaf,
        lambda children: st.fixed_dictionaries(
            {
                "type": st.sampled_from(KNOWN + OTHER),
                "content": st.lists(children, max_size=4),
            },
            optional={"attrs": attrs},
        ).map(valid_lists),
        max_leaves=20,
    )


@given(st.lists(nodes(st.just({"level": 2})), max_size=5))
def test_adf_never_raises_and_keeps_every_text(blocks: list[dict[str, Any]]) -> None:
    out = squeeze(adf_to_text(doc(*blocks)))

    def texts(node: dict[str, Any]) -> list[str]:
        if node["type"] == "text":
            return [node["text"]]
        return [t for child in node.get("content", []) for t in texts(child)]

    for block in blocks:
        for value in texts(block):
            assert squeeze(value) in out


@given(st.lists(nodes(ATTRS), min_size=1, max_size=5))
def test_adf_never_raises_on_any_attrs(blocks: list[dict[str, Any]]) -> None:
    assert isinstance(adf_to_text(doc(*blocks)), str)


@given(st.text(alphabet=st.sampled_from("ab \n"), max_size=40))
def test_adf_roundtrip(value: str) -> None:
    """Paragraphs (split at blank lines) come back one per line, inner breaks kept."""
    expected = "\n".join(b.strip() for b in value.split("\n\n") if b.strip())
    assert adf_to_text(text_to_adf(value)) == expected
