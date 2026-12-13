#!/usr/bin/env python3
"""Build the assistant-market catalog from agents/*/ .

Reads each assistant directory and writes:

- catalog/index.json
- catalog/agent_market.sql

The SQL file only upserts agent_market_items. It does not create the table.
On slug conflict, the display columns are updated.

Usage:
  python scripts/generate_catalog.py
  python scripts/generate_catalog.py --check
  python scripts/generate_catalog.py --check --skills-root /path/to/hch-skills-hub
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
AGENTS_DIR = ROOT / "agents"
CATALOG_DIR = ROOT / "catalog"
INDEX_PATH = CATALOG_DIR / "index.json"
SQL_PATH = CATALOG_DIR / "agent_market.sql"
SOURCE = "qiq-mine/spoon-agent"
SLUG_RE = re.compile(r"^[a-z0-9]+(?:-[a-z0-9]+)*$")

INDEX_KEYS = (
    "slug",
    "label",
    "description",
    "scene",
    "subScene",
    "avatar",
    "skillSlugs",
    "skillCount",
    "featured",
    "taskExamples",
    "content",
    "published",
)


class CatalogError(Exception):
    pass


def fail(message: str) -> None:
    raise CatalogError(message)


def parse_scalar(raw: str) -> str:
    if len(raw) >= 2 and raw[0] == raw[-1] and raw[0] in {"'", '"'}:
        inner = raw[1:-1]
        if raw[0] == '"':
            inner = inner.replace(r"\"", '"').replace(r"\\", "\\")
        return inner
    return raw


def parse_frontmatter(text: str, path: Path) -> tuple[dict, str]:
    lines = text.splitlines()
    if not lines or lines[0].strip() != "---":
        fail(f"{path}: AGENT.md must start with YAML frontmatter")
    end = None
    for index in range(1, len(lines)):
        if lines[index].strip() == "---":
            end = index
            break
    if end is None:
        fail(f"{path}: AGENT.md frontmatter is not closed")

    data: dict = {}
    index = 1
    while index < end:
        line = lines[index]
        if not line.strip() or line.lstrip().startswith("#"):
            index += 1
            continue
        if line[0] in {" ", "\t"}:
            fail(f"{path}: unexpected indented line in frontmatter: {line}")
        if ":" not in line:
            fail(f"{path}: invalid frontmatter line: {line}")
        key, _, rest = line.partition(":")
        key = key.strip()
        rest = rest.strip()
        if rest in {"|", ">", "|-", ">-", "|+", ">+"}:
            fail(f"{path}: multiline YAML values are not supported ({key})")
        if rest == "":
            items: list[str] = []
            index += 1
            while index < end:
                item_line = lines[index]
                if not item_line.strip():
                    index += 1
                    continue
                stripped = item_line.strip()
                if not stripped.startswith("- "):
                    break
                if not item_line.startswith(("  ", "\t")):
                    fail(f"{path}: list item for {key} must be indented")
                items.append(parse_scalar(stripped[2:].strip()))
                index += 1
            data[key] = items
            continue
        data[key] = parse_scalar(rest)
        index += 1

    body = "\n".join(lines[end + 1 :])
    if body.startswith("\n"):
        body = body[1:]
    if text.endswith("\n"):
        body = body + "\n"
    return data, body


def require_string(value, path: Path, field: str) -> str:
    if not isinstance(value, str):
        fail(f"{path}: {field} must be a string")
    return value


def require_bool(value, path: Path, field: str) -> bool:
    if type(value) is not bool:
        fail(f"{path}: {field} must be a boolean")
    return value


def require_string_list(value, path: Path, field: str) -> list[str]:
    if not isinstance(value, list) or not all(isinstance(item, str) and item.strip() for item in value):
        fail(f"{path}: {field} must be a list of non-empty strings")
    return value


def load_agent(directory: Path) -> dict:
    slug = directory.name
    if not SLUG_RE.fullmatch(slug):
        fail(f"{directory}: directory name must be lowercase letters, digits, and hyphens")

    agent_path = directory / "AGENT.md"
    rule_path = directory / "RULE.md"
    market_path = directory / "market.json"
    for required in (agent_path, rule_path, market_path):
        if not required.is_file():
            fail(f"{directory}: missing {required.name}")

    frontmatter, body = parse_frontmatter(agent_path.read_text(encoding="utf-8"), agent_path)
    name = frontmatter.get("name")
    description = frontmatter.get("description")
    if not isinstance(name, str) or not name.strip():
        fail(f"{agent_path}: name is required")
    if name != slug:
        fail(f"{agent_path}: name {name!r} must equal directory {slug!r}")
    if not SLUG_RE.fullmatch(name):
        fail(f"{agent_path}: name must be lowercase letters, digits, and hyphens")
    if not isinstance(description, str) or not description.strip():
        fail(f"{agent_path}: description is required")
    if not body.strip():
        fail(f"{agent_path}: system prompt body is empty")

    skills = frontmatter.get("skills", [])
    if not isinstance(skills, list) or not all(isinstance(item, str) for item in skills):
        fail(f"{agent_path}: skills must be a list of strings")
    for skill in skills:
        if not SLUG_RE.fullmatch(skill):
            fail(f"{agent_path}: skill {skill!r} must be lowercase letters, digits, and hyphens")
    if len(skills) != len(set(skills)):
        fail(f"{agent_path}: skills contains duplicates")

    rule_text = rule_path.read_text(encoding="utf-8")
    if not rule_text.strip():
        fail(f"{rule_path}: RULE.md is empty")

    market = json.loads(market_path.read_text(encoding="utf-8"))
    if not isinstance(market, dict):
        fail(f"{market_path}: market.json must be an object")

    label = market.get("label")
    summary = market.get("description")
    examples = market.get("taskExamples")
    if not isinstance(label, dict) or not isinstance(summary, dict) or not isinstance(examples, dict):
        fail(f"{market_path}: label, description, and taskExamples must be objects")

    skill_slugs = require_string_list(market.get("skillSlugs"), market_path, "skillSlugs")
    if skill_slugs != skills:
        fail(f"{market_path}: skillSlugs must match AGENT.md skills in the same order")

    avatar = require_string(market.get("avatar"), market_path, "avatar")
    if avatar == "":
        avatar_path = ""
    else:
        relative = Path(avatar)
        if relative.is_absolute() or any(part == ".." for part in relative.parts):
            fail(f"{market_path}: avatar must stay inside the assistant directory")
        if not (directory / relative).is_file():
            fail(f"{market_path}: avatar file {avatar} does not exist")
        avatar_path = f"agents/{slug}/{relative.as_posix()}"

    scene = require_string(market.get("scene"), market_path, "scene").strip()
    sub_scene = require_string(market.get("subScene"), market_path, "subScene").strip()
    if not scene or not sub_scene:
        fail(f"{market_path}: scene and subScene are required")

    prompts = market.get("quickPrompts", [])
    if not isinstance(prompts, list) or not all(isinstance(item, str) for item in prompts):
        fail(f"{market_path}: quickPrompts must be a list of strings")

    return {
        "slug": slug,
        "label": {
            "zh": require_string(label.get("zh"), market_path, "label.zh").strip(),
            "en": require_string(label.get("en"), market_path, "label.en").strip(),
        },
        "description": {
            "zh": require_string(summary.get("zh"), market_path, "description.zh").strip(),
            "en": require_string(summary.get("en"), market_path, "description.en").strip(),
        },
        "scene": scene,
        "subScene": sub_scene,
        "avatar": avatar_path,
        "skillSlugs": skill_slugs,
        "skillCount": len(skill_slugs),
        "featured": require_bool(market.get("featured"), market_path, "featured"),
        "taskExamples": {
            "zh": require_string_list(examples.get("zh"), market_path, "taskExamples.zh"),
            "en": require_string_list(examples.get("en"), market_path, "taskExamples.en"),
        },
        "content": {"zh": body, "en": ""},
        "published": require_bool(market.get("published"), market_path, "published"),
    }


def discover() -> list[dict]:
    if not AGENTS_DIR.is_dir():
        fail("agents/ directory is missing")
    agents = []
    for directory in sorted(path for path in AGENTS_DIR.iterdir() if path.is_dir()):
        if directory.name.startswith("."):
            continue
        agents.append(load_agent(directory))
    if not agents:
        fail("agents/ has no assistant directories")
    return agents


def index_document(agents: list[dict]) -> str:
    payload = {"source": SOURCE, "agents": [{key: agent[key] for key in INDEX_KEYS} for agent in agents]}
    return json.dumps(payload, ensure_ascii=False, indent=2) + "\n"


def sql_string(value: str) -> str:
    return "'" + value.replace("'", "''") + "'"


def sql_json(value) -> str:
    return sql_string(json.dumps(value, ensure_ascii=False, separators=(",", ":")))


def sql_bool(value: bool) -> str:
    return "TRUE" if value else "FALSE"


def sql_document(agents: list[dict]) -> str:
    statements = [
        "-- 由 scripts/generate_catalog.py 根据 agents/ 生成。",
        "-- 向 agent_market_items 插入助理。本文件不建表。",
        "-- slug 冲突时更新展示字段。",
        "",
    ]
    for agent in agents:
        statements.append(
            "\n".join(
                [
                    "INSERT INTO agent_market_items (",
                    "  slug, label_zh, label_en, description_zh, description_en,",
                    "  scene, sub_scene, icon_path, skill_slugs, skill_count, featured,",
                    "  task_examples, content_zh, content_en, source, published",
                    ") VALUES (",
                    f"  {sql_string(agent['slug'])}, {sql_string(agent['label']['zh'])}, {sql_string(agent['label']['en'])}, {sql_string(agent['description']['zh'])}, {sql_string(agent['description']['en'])},",
                    f"  {sql_string(agent['scene'])}, {sql_string(agent['subScene'])}, {sql_string(agent['avatar'])}, {sql_json(agent['skillSlugs'])}, {agent['skillCount']}, {sql_bool(agent['featured'])},",
                    f"  {sql_json(agent['taskExamples'])}, {sql_string(agent['content']['zh'])}, {sql_string(agent['content']['en'])}, {sql_string(SOURCE)}, {sql_bool(agent['published'])}",
                    ")",
                    "ON CONFLICT (slug) DO UPDATE SET",
                    "  label_zh = EXCLUDED.label_zh,",
                    "  label_en = EXCLUDED.label_en,",
                    "  description_zh = EXCLUDED.description_zh,",
                    "  description_en = EXCLUDED.description_en,",
                    "  scene = EXCLUDED.scene,",
                    "  sub_scene = EXCLUDED.sub_scene,",
                    "  icon_path = EXCLUDED.icon_path,",
                    "  skill_slugs = EXCLUDED.skill_slugs,",
                    "  skill_count = EXCLUDED.skill_count,",
                    "  featured = EXCLUDED.featured,",
                    "  task_examples = EXCLUDED.task_examples,",
                    "  content_zh = EXCLUDED.content_zh,",
                    "  content_en = EXCLUDED.content_en,",
                    "  source = EXCLUDED.source,",
                    "  published = EXCLUDED.published;",
                    "",
                ]
            )
        )
    return "\n".join(statements)


def skill_names(skills_root: Path) -> set[str]:
    if not skills_root.is_dir():
        fail(f"skills root does not exist: {skills_root}")
    names: set[str] = set()
    for skill_file in skills_root.rglob("SKILL.md"):
        lines = skill_file.read_text(encoding="utf-8").splitlines()
        if not lines or lines[0].strip() != "---":
            continue
        for line in lines[1:]:
            if line.strip() == "---":
                break
            if line.startswith("name:"):
                name = parse_scalar(line.split(":", 1)[1].strip())
                if name:
                    names.add(name)
                break
    return names


def verify_skills(agents: list[dict], skills_root: Path) -> None:
    known = skill_names(skills_root)
    missing = sorted({skill for agent in agents for skill in agent["skillSlugs"] if skill not in known})
    if missing:
        fail("skills not found in hch-skills-hub: " + ", ".join(missing))


def write_catalog(index_text: str, sql_text: str) -> None:
    CATALOG_DIR.mkdir(parents=True, exist_ok=True)
    INDEX_PATH.write_text(index_text, encoding="utf-8", newline="\n")
    SQL_PATH.write_text(sql_text, encoding="utf-8", newline="\n")


def check_catalog(index_text: str, sql_text: str) -> None:
    for path, expected in ((INDEX_PATH, index_text), (SQL_PATH, sql_text)):
        if not path.is_file():
            fail(f"{path.relative_to(ROOT)} is missing; run the generator")
        actual = path.read_text(encoding="utf-8")
        if actual != expected:
            fail(f"{path.relative_to(ROOT)} is out of date; run the generator")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check", action="store_true", help="fail if catalog files differ")
    parser.add_argument("--skills-root", type=Path, help="hch-skills-hub checkout used to verify skill names")
    args = parser.parse_args()
    try:
        agents = discover()
        if args.skills_root is not None:
            verify_skills(agents, args.skills_root)
        index_text = index_document(agents)
        sql_text = sql_document(agents)
        if args.check:
            check_catalog(index_text, sql_text)
            print(f"catalog matches {len(agents)} assistants")
        else:
            write_catalog(index_text, sql_text)
            print(f"wrote {INDEX_PATH.relative_to(ROOT)} and {SQL_PATH.relative_to(ROOT)} ({len(agents)} assistants)")
    except (CatalogError, json.JSONDecodeError, UnicodeError, OSError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
