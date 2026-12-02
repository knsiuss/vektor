import hashlib
import re
import threading
from dataclasses import dataclass
from pathlib import Path

_FRONTMATTER_RE = re.compile(r"^---\s*\n(.*?)\n---\s*\n?(.*)$", re.DOTALL)
_SLUG_RE = re.compile(r"[^a-z0-9-]+")
_TENANTS_DIR = "_tenants"
_CATALOG_CACHE_LOCK = threading.Lock()
_CATALOG_CACHE: dict[tuple[Path, Path | None], tuple[tuple[int, int], str]] = {}


@dataclass(frozen=True, slots=True)
class SkillMetadata:
    """Lightweight metadata for progressive disclosure of SKILL.md files."""

    name: str
    description: str
    path: Path


def _parse_frontmatter(raw: str) -> tuple[dict[str, str], str]:
    match = _FRONTMATTER_RE.match(raw)
    if not match:
        return {}, raw
    header, body = match.group(1), match.group(2)
    meta: dict[str, str] = {}
    for line in header.splitlines():
        if ":" not in line:
            continue
        key, val = line.split(":", 1)
        meta[key.strip().lower()] = val.strip().strip('"').strip("'")
    return meta, body.strip()


class SkillRegistry:
    """Discovers, reads, and saves tenant-isolated agentskills.io SKILL.md files.

    Read-only shared skills live directly under ``root_dir``. Tenant-authored skills
    are isolated under ``root_dir/_tenants/<tenant_hash>`` so one tenant can never
    read or poison another tenant's system prompt catalog.
    """

    def __init__(self, root_dir: str | Path = "skills", *, tenant_id: str | None = None) -> None:
        self._root = Path(root_dir).resolve()
        self._tenant_dir = self._resolve_tenant_dir(tenant_id) if tenant_id else None

    def _resolve_tenant_dir(self, tenant_id: str) -> Path:
        clean = tenant_id.strip()
        if not clean:
            raise ValueError("Tenant identifier is required for tenant-scoped skills.")
        safe = self._sanitize_slug(clean)[:32] or "t"
        digest = hashlib.sha256(clean.encode("utf-8")).hexdigest()[:16]
        tenants_root = (self._root / _TENANTS_DIR).resolve()
        candidate = (tenants_root / f"{safe}-{digest}").resolve()
        if candidate.parent != tenants_root:
            raise ValueError("Invalid tenant skill path.")
        return candidate

    def _scan_dir(self, base: Path) -> list[SkillMetadata]:
        if not base.is_dir():
            return []
        skills: list[SkillMetadata] = []
        for skill_file in sorted(base.glob("*/SKILL.md")):
            if skill_file.parent.name == _TENANTS_DIR:
                continue
            raw = skill_file.read_text(encoding="utf-8")
            meta, _ = _parse_frontmatter(raw)
            name = meta.get("name") or skill_file.parent.name
            desc = meta.get("description") or "Operational skill."
            skills.append(SkillMetadata(name=name, description=desc, path=skill_file))
        return skills

    def list_skills(self) -> list[SkillMetadata]:
        by_name: dict[str, SkillMetadata] = {}
        for skill in self._scan_dir(self._root):
            by_name[skill.name.lower()] = skill
        if self._tenant_dir is not None:
            for skill in self._scan_dir(self._tenant_dir):
                by_name[skill.name.lower()] = skill
        return list(by_name.values())

    def read_skill(self, name: str) -> str | None:
        slug = self._sanitize_slug(name)
        if not slug:
            return None
        for skill in self.list_skills():
            if skill.name.lower() == name.strip().lower() or skill.path.parent.name == slug:
                return skill.path.read_text(encoding="utf-8")
        return None

    def save_skill(self, *, name: str, description: str, instructions: str) -> Path:
        slug = self._sanitize_slug(name)
        if not slug:
            raise ValueError("Skill name must contain alphanumeric characters.")
        write_root = self._tenant_dir if self._tenant_dir is not None else self._root
        write_root.mkdir(parents=True, exist_ok=True)
        target_dir = (write_root / slug).resolve()
        if target_dir.parent != write_root:
            raise ValueError("Invalid skill path.")
        target_dir.mkdir(parents=True, exist_ok=True)
        skill_path = target_dir / "SKILL.md"
        clean_desc = " ".join(description.split())[:240]
        content = (
            f"---\n"
            f"name: {slug}\n"
            f"description: {clean_desc}\n"
            f"---\n\n"
            f"{instructions.strip()}\n"
        )
        skill_path.write_text(content, encoding="utf-8")
        with _CATALOG_CACHE_LOCK:
            _CATALOG_CACHE.pop((self._root, self._tenant_dir), None)
        return skill_path

    def _dir_stamp(self) -> tuple[int, int]:
        def _mtime(directory: Path | None) -> int:
            if directory is None or not directory.is_dir():
                return 0
            st = directory.stat().st_mtime_ns
            for child in directory.glob("*/SKILL.md"):
                st = max(st, child.stat().st_mtime_ns)
            return st

        return (_mtime(self._root), _mtime(self._tenant_dir))

    def format_catalog_prompt(self) -> str:
        cache_key = (self._root, self._tenant_dir)
        stamp = self._dir_stamp()
        with _CATALOG_CACHE_LOCK:
            cached = _CATALOG_CACHE.get(cache_key)
            if cached is not None and cached[0] == stamp:
                return cached[1]
        skills = self.list_skills()
        if not skills:
            rendered = ""
        else:
            lines = [f"- {s.name}: {s.description}" for s in skills[:20]]
            rendered = "Available skills (call read_skill to load instructions):\n" + "\n".join(
                lines
            )
        with _CATALOG_CACHE_LOCK:
            if len(_CATALOG_CACHE) > 256:
                _CATALOG_CACHE.clear()
            _CATALOG_CACHE[cache_key] = (stamp, rendered)
        return rendered

    @staticmethod
    def _sanitize_slug(name: str) -> str:
        slug = _SLUG_RE.sub("-", name.strip().lower()).strip("-")
        return slug[:64]
