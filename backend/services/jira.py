"""Jira Cloud REST client: where v1 tickets come from.

Auth is basic auth with the account email + API token (Atlassian's documented way
for scripts). Descriptions arrive in ADF (Atlassian Document Format, a JSON tree);
adf_to_text() flattens that into Markdown-like text an LLM can read.
"""

import re
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

import httpx2

# Project key, dash, number: "KAN-4". Checked before the key goes into a URL path.
TICKET_KEY = re.compile(r"[A-Z][A-Z0-9]+-\d+")
LABEL = re.compile(r"[a-z0-9-]+")  # the labels we set, e.g. "mas-agent"
PROJECT_KEY = re.compile(r"[A-Z][A-Z0-9]+")  # "KAN"
# The subtask issue type's name in team-managed Jira projects ("Sub-task" in
# company-managed ones); used when the project's own types can't be read
SUBTASK_TYPE = "Subtask"
TASK_TYPE = "Task"


class TicketNotFoundError(Exception):
    pass


@dataclass(frozen=True)
class JiraTicket:
    key: str
    issue_type: str  # e.g. Story, Task
    status: str  # e.g. To Do
    summary: str  # the ticket title
    description: str  # plain text; "" when the ticket has none
    labels: list[str]


@dataclass(frozen=True)
class JiraProject:
    key: str
    name: str
    subtask_type_id: str | None  # the project's subtask issue type; None = it has none


class JiraClient:
    def __init__(
        self,
        base_url: str,
        email: str,
        api_token: str,
        transport: httpx2.BaseTransport | None = None,
    ) -> None:
        self._http = httpx2.Client(
            base_url=base_url,
            auth=(email, api_token),
            headers={"Accept": "application/json"},
            timeout=15,
            transport=transport,  # tests pass a fake transport; None means real network
        )
        self._subtask_types: dict[str, dict[str, str]] = {}  # project key -> issuetype field

    def get_ticket(self, key: str) -> JiraTicket:
        # fullmatch, not match + "$": "$" also accepts a trailing newline ("KAN-4\n").
        if not TICKET_KEY.fullmatch(key):
            raise ValueError(f"not a Jira ticket key: {key!r}")
        response = self._http.get(
            f"/rest/api/3/issue/{key}",
            params={"fields": "summary,description,issuetype,status,labels"},
        )
        if response.status_code == 404:
            # Jira also answers 404 when the token can't see the ticket.
            raise TicketNotFoundError(key)
        response.raise_for_status()
        data = response.json()
        fields = data["fields"]
        return JiraTicket(
            key=data["key"],
            issue_type=fields["issuetype"]["name"],
            status=fields["status"]["name"],
            summary=fields["summary"],
            description=adf_to_text(fields.get("description")),
            labels=fields.get("labels") or [],
        )

    def add_comment(self, key: str, body: dict[str, Any]) -> str:
        """Post an ADF comment on a ticket; return the new comment's id."""
        if not TICKET_KEY.fullmatch(key):
            raise ValueError(f"not a Jira ticket key: {key!r}")
        response = self._http.post(f"/rest/api/3/issue/{key}/comment", json={"body": body})
        if response.status_code == 404:
            raise TicketNotFoundError(key)
        response.raise_for_status()
        return response.json()["id"]

    def browse_url(self, key: str) -> str:
        """The ticket's page in Jira, for links (e.g. in a PR description)."""
        return f"{str(self._http.base_url).rstrip('/')}/browse/{key}"

    def create_subtask(
        self, parent_key: str, summary: str, description: dict[str, Any], labels: list[str]
    ) -> str:
        """Create a subtask under a ticket (same project); return its key, e.g. "KAN-12"."""
        if not TICKET_KEY.fullmatch(parent_key):
            raise ValueError(f"not a Jira ticket key: {parent_key!r}")
        project = parent_key.split("-")[0]
        fields = {
            "project": {"key": project},
            "parent": {"key": parent_key},
            "issuetype": self._subtask_type(project),
            "summary": summary,
            "description": description,
            "labels": labels,
        }
        response = self._http.post("/rest/api/3/issue", json={"fields": fields})
        response.raise_for_status()
        return response.json()["key"]

    def create_ticket(
        self, project: str, summary: str, description: dict[str, Any], labels: list[str]
    ) -> str:
        """Create a Task in a project; return its key, e.g. "KAN-21"."""
        if not PROJECT_KEY.fullmatch(project) or not all(LABEL.fullmatch(lab) for lab in labels):
            raise ValueError(f"bad project key or label: {project!r}, {labels!r}")
        fields = {
            "project": {"key": project},
            "issuetype": {"name": TASK_TYPE},
            "summary": summary,
            "description": description,
            "labels": labels,
        }
        response = self._http.post("/rest/api/3/issue", json={"fields": fields})
        response.raise_for_status()
        return response.json()["key"]

    def find_subtasks(self, parent_key: str, label: str) -> dict[str, str]:
        """A ticket's subtasks carrying a label, as {summary: key}."""
        if not TICKET_KEY.fullmatch(parent_key) or not LABEL.fullmatch(label):
            raise ValueError(f"bad key or label: {parent_key!r}, {label!r}")
        # Both checked above, so nothing user-written goes into the JQL query.
        response = self._http.get(
            "/rest/api/3/search/jql",
            params={"jql": f'parent = {parent_key} AND labels = "{label}"', "fields": "summary"},
        )
        response.raise_for_status()
        return {i["fields"]["summary"]: i["key"] for i in response.json().get("issues", [])}

    def relabel(self, key: str, remove: str, add: str) -> None:
        """Swap one label on an issue for another (e.g. mark a subtask out of date)."""
        if not TICKET_KEY.fullmatch(key) or not all(LABEL.fullmatch(x) for x in (remove, add)):
            raise ValueError(f"bad key or label: {key!r}, {remove!r}, {add!r}")
        response = self._http.put(
            f"/rest/api/3/issue/{key}",
            json={"update": {"labels": [{"remove": remove}, {"add": add}]}},
        )
        response.raise_for_status()

    def project(self, key: str) -> JiraProject:
        """A project the token can see; TicketNotFoundError if it can't (or none exists)."""
        if not PROJECT_KEY.fullmatch(key):
            raise ValueError(f"not a Jira project key: {key!r}")
        response = self._http.get(f"/rest/api/3/project/{key}")
        if response.status_code == 404:
            raise TicketNotFoundError(key)
        response.raise_for_status()
        data = response.json()
        subtask = next((t for t in data.get("issueTypes", []) if t.get("subtask")), None)
        return JiraProject(data["key"], data.get("name", key), subtask and str(subtask["id"]))

    def myself(self) -> str:
        """Who the email + token sign in as (their display name). Raises if they can't."""
        response = self._http.get("/rest/api/3/myself")
        response.raise_for_status()
        return response.json().get("displayName", "")

    def ping(self) -> None:
        """Raise if the email + token can't sign in. GET /myself reads only the caller."""
        self.myself()

    def _subtask_type(self, project: str) -> dict[str, str]:
        """The issuetype field for a subtask in this project, looked up once."""
        if project not in self._subtask_types:
            try:
                found = self.project(project).subtask_type_id
            except (TicketNotFoundError, httpx2.HTTPError):
                found = None
            self._subtask_types[project] = {"id": found} if found else {"name": SUBTASK_TYPE}
        return self._subtask_types[project]

    def close(self) -> None:
        self._http.close()


def adf_to_text(node: dict[str, Any] | None) -> str:
    """Flatten an ADF document into text, keeping headings, lists, checkboxes and table
    rows recognisable. Tickets come from people's Jira: any node may be malformed."""
    if not isinstance(node, dict):
        return ""
    return _blocks(_content(node), indent="").strip()


def _attrs(node: dict[str, Any]) -> dict[str, Any]:
    """A node's attrs; Jira sends `"attrs": null` on some nodes."""
    attrs = node.get("attrs")
    return attrs if isinstance(attrs, dict) else {}


def _content(node: dict[str, Any]) -> list[dict[str, Any]]:
    content = node.get("content")
    return [n for n in content if isinstance(n, dict)] if isinstance(content, list) else []


def _int(value: Any, default: int) -> int:
    return value if isinstance(value, int) and not isinstance(value, bool) else default


def _blocks(nodes: list[dict[str, Any]], indent: str) -> str:
    return "".join(_block(n, indent) for n in nodes)


def _block(node: dict[str, Any], indent: str) -> str:
    kind, attrs, children = node.get("type"), _attrs(node), _content(node)
    if kind == "heading":
        return f"\n{'#' * _int(attrs.get('level'), 1)} {_inline(children)}\n"
    if kind == "paragraph":
        return f"{indent}{_inline(children)}\n"
    if kind in ("bulletList", "orderedList"):
        start = _int(attrs.get("order"), 1) if kind == "orderedList" else 1
        lines = []
        for number, item in enumerate(children, start=start):
            marker = f"{number}." if kind == "orderedList" else "-"
            body = _blocks(_content(item), indent + "  ").strip()
            lines.append(f"{indent}{marker} {body}\n")
        return "".join(lines)
    if kind in ("taskList", "decisionList", "table"):
        return _blocks(children, indent)
    if kind in ("taskItem", "decisionItem"):
        # Acceptance criteria are often Jira action items: one checkbox line each
        done = attrs.get("state") in ("DONE", "DECIDED")
        nested = [c for c in children if c.get("type") in ("taskList", "decisionList")]
        text = _inline([c for c in children if c not in nested])
        return f"{indent}- [{'x' if done else ' '}] {text}\n" + _blocks(nested, indent + "  ")
    if kind == "tableRow":
        cells = [_blocks(_content(cell), "").strip().replace("\n", " ") for cell in children]
        return f"{indent}| {' | '.join(cells)} |\n"
    if kind == "expand":
        title = attrs.get("title")
        heading = f"{indent}{title}\n" if isinstance(title, str) and title else ""
        return heading + _blocks(children, indent)
    if kind == "codeBlock":
        return f"```\n{_inline(children)}\n```\n"
    if kind == "rule":
        return "---\n"
    if kind in ("blockCard", "embedCard"):
        return f"{indent}{_inline([node])}\n"
    if kind in ("mediaSingle", "mediaGroup"):
        return f"{indent}{_inline(children)}\n"
    # Anything else (panels, quotes...): keep the text inside, drop the styling.
    return _blocks(children, indent) if children else _inline([node])


def _inline(nodes: list[dict[str, Any]]) -> str:
    parts = []
    for node in nodes:
        kind, attrs = node.get("type"), _attrs(node)
        if kind == "text":
            text = str(node.get("text", ""))
            marks = node.get("marks")
            href = next(
                (
                    str(_attrs(m).get("href", ""))
                    for m in (marks if isinstance(marks, list) else [])
                    if isinstance(m, dict) and m.get("type") == "link"
                ),
                "",
            )
            # Keep the address when the visible text isn't it (e.g. a Figma link)
            parts.append(f"{text} ({href})" if href and href != text else text)
        elif kind in ("inlineCard", "blockCard", "embedCard"):
            parts.append(str(attrs.get("url", "")))  # Jira smart links
        elif kind == "hardBreak":
            parts.append("\n")
        elif kind == "mention":
            parts.append(str(attrs.get("text", "@someone")))
        elif kind == "emoji":
            parts.append(str(attrs.get("text") or attrs.get("shortName", "")))
        elif kind == "status":
            parts.append(f"[{attrs.get('text', '')}]")
        elif kind == "date":
            parts.append(_date(attrs.get("timestamp")))
        elif kind == "media":
            # A mockup or screenshot: the agents can't see it, but should know it's there
            parts.append(f"[image: {attrs.get('alt') or 'attachment'}]")
        else:
            parts.append(_inline(_content(node)))
    return "".join(parts)


def _date(timestamp: Any) -> str:
    """An ADF date (milliseconds since 1970, as a string) as YYYY-MM-DD."""
    try:
        return datetime.fromtimestamp(int(timestamp) / 1000, UTC).date().isoformat()
    except (TypeError, ValueError, OverflowError, OSError):
        return ""


def text_to_adf(text: str) -> dict[str, Any]:
    """Plain text as a Jira document: one paragraph per block of lines, line breaks kept."""
    paragraphs = []
    for block in (b.strip() for b in text.split("\n\n")):
        if not block:
            continue
        content: list[dict[str, Any]] = []
        for n, line in enumerate(block.splitlines()):
            if n:
                content.append({"type": "hardBreak"})
            if line:
                content.append({"type": "text", "text": line})
        paragraphs.append({"type": "paragraph", "content": content})
    return {"type": "doc", "version": 1, "content": paragraphs}
