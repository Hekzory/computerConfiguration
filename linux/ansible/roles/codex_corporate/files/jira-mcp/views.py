"""Compact Jira read models. Keep native values for custom fields and write payloads."""


def pick(data, *keys):
    return {key: data[key] for key in keys if key in data}


def compact(value):
    if isinstance(value, list):
        return [compact(item) for item in value]
    if isinstance(value, dict):
        return {k: compact(v) for k, v in value.items() if k not in ("self", "avatarUrls", "iconUrl", "expand")}
    return value


def user_name(user):
    if user:
        return user.get("name") or user.get("key") or user.get("displayName")


def user_details(user):
    return pick(user, "name", "displayName", "active") if user else user


def comment_page(page):
    result = pick(page, "startAt", "maxResults", "total")
    comments = []
    for row in page["comments"]:
        comment = pick(row, "id", "created", "body", "visibility")
        author = user_name(row.get("author"))
        if author:
            comment["author"] = author
        editor = user_name(row.get("updateAuthor"))
        if row.get("updated") and row["updated"] != row.get("created"):
            comment["updated"] = row["updated"]
        if editor and editor != author:
            comment["updateAuthor"] = editor
        comments.append(comment)
    return {**result, "comments": comments}


def attachment(item):
    out = pick(item, "id", "filename", "size", "mimeType", "created", "content")
    if author := user_name(item.get("author")):
        out["author"] = author
    return out


def history(row, items):
    out = pick(row, "id", "created")
    if author := user_name(row.get("author")):
        out["author"] = author
    return {**out, "items": compact(items)}


def issue_fields(fields):
    result = {}
    for name, value in fields.items():
        if name in ("assignee", "reporter", "creator") and isinstance(value, dict):
            result[name] = pick(value, "name", "displayName")
        elif name in ("status", "priority", "issuetype", "resolution") and isinstance(value, dict):
            result[name] = pick(value, "id", "name")
        elif name == "comment" and isinstance(value, dict) and "comments" in value:
            result[name] = comment_page(value)
        elif name == "attachment" and isinstance(value, list):
            result[name] = [attachment(item) for item in value]
        elif name == "issuelinks" and isinstance(value, list):
            links = []
            for link in value:
                out = {"id": link["id"], "type": pick(link["type"], "name", "inward", "outward")}
                for side in ("inwardIssue", "outwardIssue"):
                    if side in link:
                        other = link[side]
                        out[side] = {"key": other["key"], "fields": issue_fields(other.get("fields", {}))}
                links.append(out)
            result[name] = links
        else:
            result[name] = compact(value)
    return result


def field_metadata(field, include_choices):
    # Keep schemas, operations, defaults and option hierarchies for typed writes.
    choices = field.get("allowedValues")
    if isinstance(choices, list) and choices and not include_choices:
        summary = {k: v for k, v in field.items() if k != "allowedValues"}
        return {**compact(summary), "allowedValueCount": len(choices)}
    result = compact(field)
    for option in result.get("allowedValues") or []:
        if isinstance(option, dict) and "id" in option and ("name" in option or "value" in option):
            for key in ("description", "avatarId", "projectId"):
                option.pop(key, None)
    return result
