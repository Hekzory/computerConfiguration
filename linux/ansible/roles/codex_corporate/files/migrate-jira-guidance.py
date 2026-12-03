"""Preserve machine-specific Jira drafting hints when replacing the private CLI skill."""
import argparse
from pathlib import Path
import re
import tempfile
import os


def private_notes(source):
    skill = source / "SKILL.md"
    template = source / "templates.md"
    sections = []
    if skill.is_file():
        text = skill.read_text()
        start = re.search(r"^## Story points[^\n]*\n", text, re.M)
        if start:
            intro = text[start.end():].strip().split("\n\n", 1)[0]
            sections.append(intro)
            filters = re.findall(r"filter\s*=\s*(\d+)", text, re.I)
            if filters:
                sections.append("Estimation examples: " + ", ".join(f"filter = {f}" for f in dict.fromkeys(filters)))
    if template.is_file():
        text = template.read_text()
        # Keep private project examples and field choices, excluding old invocation recipes.
        fields = text.partition("Известные id полей")[2].partition("## A.")[0]
        selected = []
        for item in re.findall(r"(?ms)^- .+?(?=^- |\Z)", fields):
            item = " ".join(item.split())
            if not re.search(r"customfield_|components|priority", item):
                continue
            item = re.sub(r"\s*через `--json-fields (.+?)`", lambda m: " объект " + m[1].strip("'"), item)
            item = item.replace(" через `--json-fields`", "")
            item = item.replace("Строка `--field ", "Строковое значение `").replace("строка `--field ", "строковое значение `")
            selected.append(item)
        if selected:
            sections.append("\n".join(selected))
        for block in re.split(r"(?m)^## ", text):
            heading, _, body = block.partition("\n")
            if not re.match(r"[A-C]\. ", heading):
                continue
            examples = re.search(r"Эталоны:.+?(?=\n\n|$)", body, re.S)
            assignee = re.search(r"(?m)^- Assignee:.*$", body)
            sections.append("\n".join(item for item in (heading, examples and examples[0], assignee and assignee[0]) if item))
        for relation, key in dict.fromkeys(re.findall(r'--link "([^":]+):([A-Z][A-Z0-9]+-\d+)"', fields)):
            sections.append(f"Example triage link: {relation} {key}. Verify relevance to the task.")
    return "\n\n".join(sections).strip()


def migrate(source, dest, check=False):
    if dest.exists():
        return False
    text = private_notes(source)
    if not text:
        return False
    if not check:
        dest.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        with tempfile.NamedTemporaryFile(mode="w", dir=dest.parent, delete=False) as file:
            tmp = Path(file.name)
            try:
                file.write(text + "\n")
                file.flush()
                os.link(tmp, dest)
            except FileExistsError:
                return False
            finally:
                tmp.unlink(missing_ok=True)
    return True


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path)
    parser.add_argument("destination", type=Path)
    parser.add_argument("--check", action="store_true")
    args = parser.parse_args()
    print("updated" if migrate(args.source, args.destination, args.check) else "unchanged")
