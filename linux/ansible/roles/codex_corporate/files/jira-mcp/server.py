"""Typed stdio tools for Jira Server / Data Center."""
import fcntl
import logging
import os
import threading
import time
from contextlib import contextmanager
from contextvars import ContextVar
from typing import Annotated, Any, Literal

from mcp.server.caching import CacheHint
from mcp.server.mcpserver import MCPServer
from mcp.types import ToolAnnotations
from pydantic import BaseModel, ConfigDict, Field

from client import AGILE, API, Client, JiraError, JiraHTTPError, segment
from connection import read_settings, setup_url
from views import attachment, comment_page, compact, field_metadata, history, issue_fields, pick, user_details
from wiki import _html_to_text, _rendered_warnings, lint_wiki

# The worker thread inherits the call context. Nested Jira requests share the
# first selected identity, even if another call rotates credentials mid-flight.
_call = ContextVar("jira_call", default=None)


class JiraServer(MCPServer):
    async def call_tool(self, name, arguments, context=None):
        token = _call.set([])
        try:
            return await super().call_tool(name, arguments, context)
        finally:
            _call.reset(token)


mcp = JiraServer("jira", subscriptions=False, log_level="WARNING",
                 cache_hints={"tools/list": CacheHint(ttl_ms=300_000, scope="private")})
read = ToolAnnotations(read_only_hint=True, open_world_hint=False)
write = ToolAnnotations(read_only_hint=False, open_world_hint=False)
remove = ToolAnnotations(read_only_hint=False, destructive_hint=True, open_world_hint=False)
Start = Annotated[int, Field(ge=0)]
Limit = Annotated[int, Field(ge=1, le=1000)]
Json = dict[str, Any]


_client = None
_settings = None
_client_lock = threading.Lock()


def client():
    global _client, _settings
    call = _call.get()
    if call:
        return call[0]
    with _client_lock:
        current = read_settings()
        if _client is None or current != _settings:
            _client = Client(current)
            _settings = current
        if call is not None:
            call.append(_client)
        return _client


@mcp.tool(annotations=read)
def connection_setup() -> Json:
    """Give the human a private on-device form for initial setup or PAT rotation."""
    return {"setup": setup_url()}


def issue_path(issue):
    return f"{API}/issue/{segment(issue)}"


def get(path, **params):
    return client().request("GET", path, params=params)


def issue_result(item, raw):
    if raw:
        return item
    result = {"key": item["key"], "url": client().base + "/browse/" + segment(item["key"]),
              "fields": issue_fields(item["fields"])}
    result.update(compact(pick(item, "renderedFields", "names", "schema", "editmeta")))
    if "changelog" in item:
        page = item["changelog"]
        result["changelog"] = {**pick(page, "startAt", "maxResults", "total"),
                               "histories": [history(row, row["items"]) for row in page["histories"]]}
    return result


@mcp.tool(annotations=read)
def whoami() -> Json:
    """Check connection or get the first-use setup link. Return the current Jira login."""
    return user_details(get(f"{API}/myself"))


@mcp.tool(annotations=read)
def get_issue(issue: str, fields: list[str] | None = None, expand: list[str] | None = None,
              raw: bool = False) -> Json:
    """Read selected fields. Use ["*all"] for all fields and expand=["changelog"] for history."""
    selected = fields if fields is not None else [
        "summary", "issuetype", "status", "priority", "assignee", "reporter", "labels", "description", "issuelinks"]
    return issue_result(get(issue_path(issue), fields=",".join(selected), expand=",".join(expand or [])), raw)


@mcp.tool(annotations=read)
def search_issues(jql: str, fields: list[str] | None = None, start_at: Start = 0, limit: Limit = 25,
                  expand: list[str] | None = None, raw: bool = False) -> Json:
    """Search a JQL page, including key in (...) batches. Expand changelog for field history."""
    selected = fields if fields is not None else ["summary", "issuetype", "status", "priority", "assignee"]
    body = {"jql": jql, "startAt": start_at, "maxResults": limit, "fields": selected}
    if expand:
        body["expand"] = expand
    data = client().request("POST", f"{API}/search", body=body, read=True)
    if raw:
        return data
    return {"startAt": data["startAt"], "total": data["total"],
            "issues": [issue_result(item, False) for item in data["issues"]]}


@mcp.tool(annotations=read)
def list_changes(issue: str, start_at: Start = 0, limit: Limit = 50, field: str | None = None) -> Json:
    """Page issue histories, optionally keeping only changes to a field in that page."""
    c = client()
    path = issue_path(issue)
    page = None
    missing_route = False
    if time.monotonic() >= c.expanded_history_until:
        try:
            page = c.request("GET", path + "/changelog", params={"startAt": start_at, "maxResults": limit})
        except JiraHTTPError as exc:
            if exc.status not in (404, 405):
                raise
            missing_route = exc.route_missing
    if page is not None:
        rows = page["values"]
        start = page.get("startAt", start_at)
        total = page["total"]
        available_end = total
    else:
        page = c.request("GET", path, params={"fields": "summary", "expand": "changelog"})["changelog"]
        if missing_route:
            c.expanded_history_until = time.monotonic() + 300
        offset = page.get("startAt", 0)
        available_end = offset + len(page["histories"])
        total = page["total"]
        start = max(start_at, offset)
        rows = page["histories"][start - offset:start - offset + limit]
    next_start = start + len(rows)
    histories = []
    for row in rows:
        items = [v for v in row["items"] if field is None or field in (v.get("field"), v.get("fieldId"))]
        if items:
            histories.append(history(row, items))
    return {"startAt": start, "total": total, "histories": histories,
            "next_start": next_start if rows and next_start < available_end else None,
            "source_truncated": available_end < total or start > start_at}


@mcp.tool(annotations=read)
def list_projects() -> list[Json]:
    """List visible project keys, IDs and names."""
    return [{k: p.get(k) for k in ("key", "id", "name")} for p in get(f"{API}/project")]


@mcp.tool(annotations=read)
def get_project(project: str, raw: bool = False,
                include: list[Literal["components", "versions"]] | None = None) -> Json:
    """Get project details and issue types. Use include to expand component or version counts."""
    project_data = get(f"{API}/project/{segment(project)}")
    if raw:
        return project_data
    result = pick(project_data, "id", "key", "name", "description", "url", "archived")
    if "lead" in project_data:
        result["lead"] = user_details(project_data["lead"])
    for name in ("components", "versions", "issueTypes"):
        if name not in project_data:
            continue
        if name != "issueTypes" and name not in (include or []):
            result[name + "Count"] = len(project_data[name])
        else:
            result[name] = [pick(item, "id", "name", "subtask", "archived", "released", "releaseDate")
                            for item in project_data[name]]
    return result


@mcp.tool(annotations=read)
def find_users(query: str, start_at: Start = 0, limit: Limit = 25) -> list[Json]:
    """Find exact Jira usernames for assignments or JQL."""
    return [user_details(user) for user in get(f"{API}/user/search", username=query, startAt=start_at, maxResults=limit)]


@mcp.tool(annotations=read)
def find_fields(query: str) -> list[Json]:
    """Find system/custom field IDs by display name or identifier."""
    return [pick(f, "id", "name", "schema", "clauseNames") for f in get(f"{API}/field")
            if query.casefold() in f["name"].casefold() or query.casefold() in f["id"].casefold()]


def metadata_path(project, issue_type_id=None):
    path = f"{API}/issue/createmeta/{segment(project)}/issuetypes"
    return path + "/" + segment(issue_type_id) if issue_type_id else path


@mcp.tool(annotations=read)
def create_metadata(project: str, issue_type_id: str | None = None, start_at: Start = 0,
                    limit: Limit = 50, field_id: str | None = None) -> Json:
    """Page issue types or their fields. Supply issue_type_id and field_id for the field's choices."""
    if field_id and not issue_type_id:
        raise JiraError("Supply issue_type_id with field_id.")
    if field_id:
        for row in metadata_rows(project, issue_type_id):
            if row.get("fieldId") == field_id:
                return {"values": [field_metadata(row, True)]}
        return {"values": []}
    page = client().metadata(metadata_path(project, issue_type_id), startAt=start_at, maxResults=limit)
    values = ([field_metadata(f, False) for f in page["values"]] if issue_type_id else
              [pick(t, "id", "name", "subtask") for t in page["values"]])
    return {**pick(page, "startAt", "maxResults", "total", "isLast"), "values": values}


@mcp.tool(annotations=read)
def edit_metadata(issue: str, field_id: str | None = None) -> Json:
    """List editable fields. Supply a field_id to get its allowed values."""
    fields = client().metadata(issue_path(issue) + "/editmeta")["fields"]
    return {"fields": {key: field_metadata(field, field_id is not None) for key, field in fields.items()
                       if field_id is None or key == field_id}}


@mcp.tool(annotations=read)
def list_boards(project: str, start_at: Start = 0, limit: Limit = 50) -> Json:
    """Find boards associated with a project."""
    return compact(get(AGILE + "/board", projectKeyOrId=project, startAt=start_at, maxResults=limit))


@mcp.tool(annotations=read)
def board_configuration(board_id: int, raw: bool = False) -> Json:
    """Read the board filter and estimation field (for example story points)."""
    data = get(f"{AGILE}/board/{segment(board_id)}/configuration")
    return data if raw else compact(pick(data, "id", "name", "type", "filter", "estimation"))


@mcp.tool(annotations=read)
def list_sprints(board_id: int, states: list[Literal["active", "future", "closed"]] | None = None,
                 start_at: Start = 0, limit: Limit = 50) -> Json:
    """List a board's sprints. By default show active and future sprints."""
    page = get(f"{AGILE}/board/{segment(board_id)}/sprint",
               state=",".join(states if states is not None else ["active", "future"]),
               startAt=start_at, maxResults=limit)
    rows = [pick(sprint, "id", "name", "state", "startDate", "endDate", "completeDate", "originBoardId", "goal")
            for sprint in page["values"]]
    return {**pick(page, "startAt", "maxResults", "isLast", "total"), "values": rows}


@mcp.tool(annotations=read)
def get_filter(filter_id: int, raw: bool = False) -> Json:
    """Read a saved Jira filter and its JQL."""
    data = get(f"{API}/filter/{segment(filter_id)}")
    if raw:
        return data
    return {**pick(data, "id", "name", "description", "jql"), "owner": user_details(data.get("owner"))}


@mcp.tool(annotations=read)
def list_comments(issue: str, start_at: Start = 0, limit: Limit = 50, newest_first: bool = False) -> Json:
    """Read one page of comments with stable IDs, authors, timestamps and wiki text."""
    page = get(issue_path(issue) + "/comment", startAt=start_at, maxResults=limit,
               orderBy="-created" if newest_first else "created")
    return comment_page(page)


def render(raw, html):
    raw = raw or ""
    text = _html_to_text(raw)
    return {"body": raw if html else text, "warnings": _rendered_warnings(text)}


@mcp.tool(annotations=read)
def get_rendered(issue: str, fields: list[str] | None = None, comment_id: str | None = None,
                 html: bool = False) -> Json:
    """Inspect Jira-rendered fields or a specific comment. comment_id='last' selects newest."""
    if comment_id is not None:
        if comment_id == "last":
            page = list_comments(issue, limit=1, newest_first=True)
            if not page["comments"]:
                raise JiraError("Issue has no comments.")
            comment_id = page["comments"][0]["id"]
        cm = get(issue_path(issue) + "/comment/" + segment(comment_id), expand="renderedBody")
        return {"id": cm["id"], **render(cm.get("renderedBody"), html)}
    selected = fields or ["description"]
    rendered = get(issue_path(issue), fields=",".join(selected), expand="renderedFields")["renderedFields"]
    return {name: render(rendered.get(name), html) for name in selected}


@mcp.tool(annotations=read)
def list_transitions(issue: str, field_id: str | None = None) -> list[Json]:
    """List transitions and required fields. Supply field_id (e.g. resolution) for its choices."""
    rows = get(issue_path(issue) + "/transitions", expand="transitions.fields")["transitions"]
    return [{**pick(row, "id", "name"), "to": pick(row.get("to") or {}, "id", "name"),
             "fields": {key: field_metadata(f, field_id is not None) for key, f in (row.get("fields") or {}).items()
                        if field_id is None or key == field_id}}
            for row in rows]


@mcp.tool(annotations=read)
def list_link_types(query: str = "") -> list[Json]:
    """List relationship names and both directional phrases."""
    types = get(f"{API}/issueLinkType")["issueLinkTypes"]
    return [compact(t) for t in types if any(query.casefold() in t[k].casefold()
            for k in ("name", "outward", "inward"))]


@mcp.tool(annotations=read)
def list_links(issue: str) -> list[Json]:
    """List link IDs and relationships as read from this issue to its neighbour."""
    rows = get(issue_path(issue), fields="issuelinks")["fields"].get("issuelinks") or []
    result = []
    for row in rows:
        direction = "outward" if "outwardIssue" in row else "inward"
        neighbour = row[direction + "Issue"]
        result.append({"id": row["id"], "type": row["type"]["name"], "relation": row["type"][direction],
                       "direction": direction, "target": neighbour["key"], "fields": issue_fields(neighbour.get("fields", {}))})
    return result


@mcp.tool(annotations=read)
def check_markup(text: str) -> Json:
    """Preview local Jira wiki lint warnings without posting."""
    return {"warnings": lint_wiki(text)}


def validate_text(text, force, preview):
    warnings = lint_wiki(text or "")
    if warnings and not (force or preview):
        raise JiraError("Fix wiki markup or set force_markup: " + " | ".join(warnings))
    return warnings


def verified(result, callback):
    """Keep the confirmed write and its ID if optional verification fails."""
    try:
        result["verification"] = callback()
    except (JiraError, KeyError, ValueError, TypeError) as exc:
        result["verification_error"] = str(exc)
    return result


class Link(BaseModel):
    model_config = ConfigDict(extra="forbid")
    relation: str
    target: str
    type_name: str | None = None


def resolve(link, types):
    segment(link.target)
    phrase = link.relation.strip().casefold()
    hits = []
    for t in types:
        if link.type_name and t["name"].casefold() != link.type_name.strip().casefold():
            continue
        if phrase in (t["name"].casefold(), t["outward"].casefold()):
            hits.append((t, "outward"))
        elif phrase == t["inward"].casefold():
            hits.append((t, "inward"))
    if len(hits) != 1:
        raise JiraError(f"Expected one link type for {link.relation!r}; matching types: "
                        + ", ".join(t["name"] for t, _ in hits) + ". See list_link_types or specify type_name.")
    return hits[0]


def link_identity(target, link_type, direction):
    if link_type["inward"] == link_type["outward"]:
        direction = "either"
    return target.casefold(), link_type["name"], direction


def link_receipts(issue, resolved):
    link_types = {link_type["name"]: link_type for _, link_type, _ in resolved}
    expected = {link_identity(*link) for link in resolved}
    missing = expected.copy()
    receipts = []
    for link in list_links(issue):
        link_type = link_types.get(link["type"])
        if link_type is None:
            continue
        identity = link_identity(link["target"], link_type, link["direction"])
        if identity in expected:
            receipts.append(pick(link, "id", "type", "target", "direction", "relation"))
            missing.discard(identity)
    if missing:
        raise JiraError(f"Expected links missing from {issue} on readback: {sorted(missing)}")
    return receipts


def add_link(issue, target, t, direction, preview=False):
    inward, outward = (issue, target) if direction == "outward" else (target, issue)
    body = {"type": {"name": t["name"]}, "inwardIssue": {"key": inward}, "outwardIssue": {"key": outward}}
    expected = link_identity(target, t, direction)
    exists = any(link["type"] == t["name"] and link_identity(link["target"], t, link["direction"]) == expected
                 for link in list_links(issue))
    result = {"issue": issue, "relation": t[direction], "target": target, "reverse_relation":
              t["inward" if direction == "outward" else "outward"], "exists": exists}
    if preview or exists:
        return result
    client().request("POST", f"{API}/issueLink", body=body)
    return verified({**result, "created": True}, lambda: link_receipts(issue, [(target, t, direction)]))


@mcp.tool(annotations=write)
def link_issues(issue: str, relation: str, target: str, type_name: str | None = None, preview: bool = True) -> Json:
    """Link A to B using the phrase 'A relation B'; skip an existing link."""
    t, direction = resolve(Link(relation=relation, target=target, type_name=type_name), list_link_types())
    return add_link(issue, target, t, direction, preview)


@mcp.tool(annotations=remove)
def unlink_issues(link_id: str, preview: bool = True) -> Json:
    """Remove one link by stable ID; preview shows both endpoints and direction."""
    path = f"{API}/issueLink/{segment(link_id)}"
    row = get(path)
    result = {"id": link_id, "preview": preview, "issue": row["inwardIssue"]["key"], "relation": row["type"]["outward"],
              "target": row["outwardIssue"]["key"]}
    if not preview:
        client().request("DELETE", path)
    return result


def metadata_rows(project, tid=None):
    path = metadata_path(project, tid)
    start = 0
    while True:
        page = client().metadata(path, startAt=start, maxResults=100)
        rows = page["values"]
        yield from rows
        start += len(rows)
        if not rows or page.get("isLast") or start >= page.get("total", float("inf")):
            return


def inline_links_supported(project, issue_type):
    tid = next((t["id"] for t in metadata_rows(project) if t["name"].casefold() == issue_type.casefold()), None)
    return tid is not None and any(f.get("fieldId") == "issuelinks" and "add" in f.get("operations", [])
                                   for f in metadata_rows(project, tid))


@mcp.tool(annotations=write)
def create_issue(project: str, summary: str, issue_type: str = "Task", description: str | None = None,
                 fields: Json | None = None, links: list[Link] | None = None,
                 preview: bool = True, force_markup: bool = False) -> Json:
    """Create one issue. Pass typed custom fields, priority, labels, components or assignee in fields."""
    fields = dict(fields or {})
    if set(fields) & {"project", "issuetype", "summary", "description"}:
        raise JiraError("Use the named arguments for project, issue_type, summary and description.")
    fields.update(project={"key": project}, issuetype={"name": issue_type}, summary=summary)
    if description is not None:
        fields["description"] = description
    warnings = validate_text(description, force_markup, preview)
    types = list_link_types() if links else []
    resolved = [(link.target, *resolve(link, types)) for link in links or []]
    inline = bool(resolved) and inline_links_supported(project, issue_type)
    body = {"fields": fields}
    if inline:
        body["update"] = {"issuelinks": [{"add": {"type": {"name": t["name"]},
                                      direction + "Issue": {"key": target}}} for target, t, direction in resolved]}
    if preview:
        return {"payload": body, "links": [link.model_dump() for link in links or []],
                "links_inline": inline, "warnings": warnings}
    key = client().request("POST", f"{API}/issue", body=body)["key"]
    result = {"key": key, "url": client().base + "/browse/" + key}
    if resolved and not inline:
        result["links"] = []
        for target, t, direction in resolved:
            try:
                outcome = add_link(key, target, t, direction)
            except JiraError as exc:
                outcome = {"target": target, "relation": t[direction], "type": t["name"], "error": str(exc)}
            result["links"].append(outcome)
    if resolved:
        return verified(result, lambda: link_receipts(key, resolved))
    return result


@mcp.tool(annotations=write)
def edit_issue(issue: str, fields: Json, preview: bool = True, force_markup: bool = False) -> Json:
    """Set only the supplied fields, preserving native Jira types and explicit clears."""
    if not fields:
        raise JiraError("Supply fields to update.")
    warnings = validate_text(fields.get("description"), force_markup, preview)
    if preview:
        return {"issue": issue, "fields": fields, "warnings": warnings}
    client().request("PUT", issue_path(issue), body={"fields": fields})
    return {"updated": issue}


def write_comment(issue, text, comment_id, preview, force):
    warnings = validate_text(text, force, preview)
    if preview:
        return {"issue": issue, "comment_id": comment_id, "text": text, "warnings": warnings}
    path = issue_path(issue) + "/comment"
    if comment_id is not None:
        path += "/" + segment(comment_id)
    cm = client().request("PUT" if comment_id is not None else "POST", path, body={"body": text})
    return verified({"issue": issue, "comment_id": cm["id"]}, lambda: get_rendered(issue, comment_id=cm["id"]))


@mcp.tool(annotations=write)
def add_comment(issue: str, text: str, preview: bool = True, force_markup: bool = False) -> Json:
    """Add a wiki comment and verify its rendering by the returned ID."""
    return write_comment(issue, text, None, preview, force_markup)


@mcp.tool(annotations=write)
def edit_comment(issue: str, comment_id: str, text: str, preview: bool = True, force_markup: bool = False) -> Json:
    """Replace a specific comment and inspect its rendering."""
    return write_comment(issue, text, comment_id, preview, force_markup)


def resolution_id(resolution, allowed):
    if not allowed:
        raise JiraError("No resolutions are available for this transition.")
    matches = []
    if resolution is not None:
        value = str(resolution)
        for choice in allowed:
            if str(choice["id"]) == value:
                return choice["id"]
        matches = [choice for choice in allowed if choice["name"] == value]
        if not matches:
            matches = [choice for choice in allowed if choice["name"].casefold() == value.casefold()]
        if len(matches) == 1:
            return matches[0]["id"]
    options = ", ".join(f"{choice['name']} ({choice['id']})" for choice in matches or allowed)
    if matches:
        raise JiraError(f"Ambiguous resolution {resolution!r}. Choose a resolution ID: {options}")
    raise JiraError(f"Allowed resolutions: {options}")


@mcp.tool(annotations=write)
def transition_issue(issue: str, transition: str, resolution: str | int | None = None, comment: str | None = None,
                     preview: bool = True, force_markup: bool = False) -> Json:
    """Apply a transition by ID or name. Use a resolution ID or an unambiguous name from its screen."""
    options = list_transitions(issue, field_id="resolution")
    match = next((t for t in options if transition.casefold() in (str(t["id"]), t["name"].casefold())), None)
    if not match:
        raise JiraError("Available transitions: " + ", ".join(f"{t['name']} ({t['id']})" for t in options))
    field = match.get("fields", {}).get("resolution", {})
    body = {"transition": {"id": match["id"]}}
    if resolution is not None or field.get("required"):
        body["fields"] = {"resolution": {"id": resolution_id(resolution, field.get("allowedValues", []))}}
    warnings = validate_text(comment, force_markup, preview)
    if comment:
        body["update"] = {"comment": [{"add": {"body": comment}}]}
    if preview:
        return {"issue": issue, "transition": match["name"], "payload": body, "warnings": warnings}
    client().request("POST", issue_path(issue) + "/transitions", body=body)
    return {"issue": issue, "transition": match["name"]}


@mcp.tool(annotations=write)
def assign_issue(issue: str, username: str, preview: bool = True) -> Json:
    """Assign by Jira login from whoami or find_users."""
    if not preview:
        client().request("PUT", issue_path(issue) + "/assignee", body={"name": username})
    return {"issue": issue, "assignee": username, "preview": preview}


@mcp.tool(annotations=read)
def list_attachments(issue: str) -> list[Json]:
    """Return attachment IDs, filenames, sizes, authors and content links."""
    items = get(issue_path(issue), fields="attachment")["fields"].get("attachment") or []
    return [attachment(item) for item in items]


def verify_attachment(item):
    import hashlib
    digest = hashlib.sha256()
    for chunk in client().attachment_bytes(item["content"]):
        digest.update(chunk)
    return digest.hexdigest()


@contextmanager
def attachment_writer(directory, preview):
    # Serialize check-and-upload across stdio processes sharing the staging area.
    if preview:
        yield
        return
    fd = os.open(directory, os.O_RDONLY | os.O_DIRECTORY)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        yield
    finally:
        os.close(fd)


@mcp.tool(annotations=write)
def upload_attachment(issue: str, filename: str, expected_sha256: str | None = None, preview: bool = True) -> Json:
    """Attach a file staged in ~/.local/share/jira-mcp/attachments. Check identical uploads by SHA-256."""
    import hashlib
    import mimetypes
    from pathlib import Path
    import stat

    if not filename or filename in (".", "..") or Path(filename).name != filename or not filename.isprintable():
        raise JiraError("Expected a staged filename, without directories.")
    directory = Path.home() / ".local/share/jira-mcp/attachments"
    with (attachment_writer(directory, preview),
          os.fdopen(os.open(directory / filename, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), "rb") as file):
        info = os.fstat(file.fileno())
        if not stat.S_ISREG(info.st_mode):
            raise JiraError("Stage a regular file.")
        digest = hashlib.file_digest(file, "sha256").hexdigest()
        if expected_sha256 and digest != expected_sha256.lower():
            raise JiraError("The staged file changed. Preview the new artifact before uploading.")
        result = {"issue": issue, "filename": filename, "size": info.st_size, "sha256": digest}
        for item in list_attachments(issue):
            if item["filename"] == filename and item["size"] == info.st_size and verify_attachment(item) == digest:
                return {**result, "existing": True, "attachment": item}
        if preview:
            return {**result, "existing": False}
        mime = mimetypes.guess_type(filename)[0] or "application/octet-stream"
        uploaded = client().request("POST", issue_path(issue) + "/attachments", upload=(filename, file, mime))
    item = uploaded[0]
    def verify():
        if verify_attachment(item) != digest:
            raise JiraError("Attachment was created but its SHA-256 differs from the staged file.")
        return {"sha256_matches": True}
    return verified({**result, "created": True, "attachment": attachment(item)}, verify)


@mcp.tool(annotations=read)
def project_guidance() -> Json:
    """Read optional team conventions kept locally beside the Jira credentials."""
    from connection import config_path
    path = config_path().with_name("workflow.md")
    return {"guidance": path.read_text() if path.is_file() else ""}


if __name__ == "__main__":
    logging.getLogger("httpx2").setLevel(logging.WARNING)
    mcp.run(transport="stdio")
