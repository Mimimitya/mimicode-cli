from __future__ import annotations

import json
import re
import time
from dataclasses import dataclass, asdict
from pathlib import Path
from typing import Dict, List, Optional, Tuple

from .config import STATE_DIR

SKILLS_DIR = STATE_DIR / "skills"
SKILLS_DIR.mkdir(parents=True, exist_ok=True)


@dataclass
class SkillRecord:
    name: str
    description: str
    content: str
    source_filename: str
    created_at: float


class SkillsManager:
    def __init__(self, directory: Path = SKILLS_DIR) -> None:
        self.directory = directory
        self.directory.mkdir(parents=True, exist_ok=True)
        self.skills: Dict[str, SkillRecord] = {}
        self._load_all()

    def _load_all(self) -> None:
        self.skills = {}
        for path in self.directory.glob("*.json"):
            try:
                rec = SkillRecord(**json.loads(path.read_text(encoding="utf-8")))
                self.skills[rec.name] = rec
            except Exception:
                continue

    @staticmethod
    def _slugify(name: str) -> str:
        return re.sub(r"[^a-zA-Z0-9_-]+", "-", name.strip().lower()).strip("-_") or f"skill-{int(time.time())}"

    @staticmethod
    def parse_skill_markdown(raw_md: str, fallback_name: str = "custom-skill") -> Tuple[str, str, str]:
        text = raw_md.strip()
        name, description, body = fallback_name, "", text
        fm = re.match(r"^---\s*\r?\n(.*?)\r?\n---\s*\r?\n?(.*)$", text, flags=re.DOTALL)
        if fm:
            fm_raw, body = fm.group(1), fm.group(2).strip()
            nm = re.search(r"^name:\s*(.+)$", fm_raw, flags=re.MULTILINE)
            if nm:
                name = nm.group(1).strip().strip("\"'")
            dm = re.search(r"^description:\s*(?:>-?\s*\r?\n((?:\s+.+\r?\n?)+)|(.+))$", fm_raw, flags=re.MULTILINE)
            if dm:
                description = " ".join(ln.strip() for ln in dm.group(1).splitlines()) if dm.group(1) else dm.group(2).strip().strip("\"'")
        if not description:
            for line in body.splitlines():
                clean = line.strip().lstrip("#*- ").strip()
                if len(clean) > 12:
                    description = clean[:220]
                    break
            description = description or f"Скилл {name}."
        return SkillsManager._slugify(name), description, body

    def register_from_markdown(self, raw_md: str, filename: str = "SKILL.md", override_name: Optional[str] = None) -> SkillRecord:
        stem = Path(filename).stem
        fallback = stem if stem.lower() != "skill" else f"skill-{int(time.time())}"
        name, description, body = self.parse_skill_markdown(raw_md, fallback_name=fallback)
        if override_name:
            name = self._slugify(override_name)
        rec = SkillRecord(name=name, description=description, content=body, source_filename=filename, created_at=time.time())
        self.skills[name] = rec
        (self.directory / f"{name}.json").write_text(json.dumps(asdict(rec), ensure_ascii=False, indent=2), encoding="utf-8")
        return rec

    def delete(self, name: str) -> bool:
        slug = self._slugify(name)
        if slug in self.skills:
            self.skills.pop(slug, None)
            p = self.directory / f"{slug}.json"
            if p.exists():
                p.unlink()
            return True
        return False

    def list_skills(self) -> List[Dict[str, object]]:
        return [
            {"name": s.name, "ping": f"${s.name}", "description": s.description, "source_filename": s.source_filename}
            for s in sorted(self.skills.values(), key=lambda x: x.created_at, reverse=True)
        ]

    def resolve_mentions(self, message: str) -> List[SkillRecord]:
        mentioned = set(re.findall(r"\$([a-zA-Z0-9_-]+)", message))
        return [self.skills[m.lower()] for m in mentioned if m.lower() in self.skills]
