"""Skills: named, versioned instructions a node's agent is given on top of its prompt.

The agent stays the same; the skill changes how it behaves at that node. A skill is a markdown file in
{home}/skills/NAME.md, so the library is what the user put there (the allowlist). A plan pins each skill by sha256, the
planner can only name skills from the library and cannot set the sha, and judge nodes take none. Skills are text only:
they add no tools, permissions or commands.
"""
import hashlib
import os
import re

from graphtory.fsutil import atomic_write
from graphtory.plan import GATE_KINDS, SkillRef

MAX_PER_NODE = 3
_NAME = re.compile(r"[a-z0-9][a-z0-9_-]{0,39}")


class SkillError(Exception):
    pass


def lib_dir() -> str:
    from graphtory.runner.activities import graphtory_home  # lazy: activities imports this module
    return os.path.join(graphtory_home(), "skills")


def sha(text: str) -> str:
    return hashlib.sha256(text.encode()).hexdigest()


_SHA = re.compile(r"[0-9a-f]{64}")


def _store_put(directory: str, text: str) -> str:
    """Content-addressed copy {directory}/<sha>.md, so overwriting NAME.md never loses a version a plan was pinned to."""
    h = sha(text)
    atomic_write(os.path.join(directory, h + ".md"), text)
    return h


def _store_get(directory: str, want: str) -> str | None:
    if not _SHA.fullmatch(want or ""):
        return None
    try:
        text = open(os.path.join(directory, want + ".md")).read()
    except FileNotFoundError:
        return None
    return text if sha(text) == want else None  # a damaged or tampered store file is as good as absent


def store_dir() -> str:
    return os.path.join(lib_dir(), ".store")


def soul_store_dir() -> str:
    from graphtory.runner.activities import graphtory_home
    return os.path.join(graphtory_home(), "soul-store")


def library() -> dict[str, tuple[str, str]]:
    """name -> (sha, text) for every skill file."""
    out = {}
    try:
        for f in sorted(os.listdir(lib_dir())):
            name = f[:-3]
            if f.endswith(".md") and _NAME.fullmatch(name):
                text = open(os.path.join(lib_dir(), f)).read()
                out[name] = (sha(text), text)
    except FileNotFoundError:
        pass
    return out


def add(name: str, text: str) -> str:
    if not _NAME.fullmatch(name):
        raise SkillError("skill names are lowercase letters, digits, - and _ (up to 40)")
    os.makedirs(lib_dir(), exist_ok=True)
    atomic_write(os.path.join(lib_dir(), name + ".md"), text)
    return _store_put(store_dir(), text)


def describe() -> list[tuple[str, str]]:
    return [(n, (t.strip().splitlines() or [""])[0].lstrip("# ")[:100]) for n, (_, t) in library().items()]


SOUL_MAX = 8000


def soul() -> tuple[str, str] | None:
    """(sha, text) of {home}/SOUL.md, or None when there is none. Optional: no file, no change in behavior."""
    from graphtory.runner.activities import graphtory_home
    try:
        text = open(os.path.join(graphtory_home(), "SOUL.md")).read()
    except FileNotFoundError:
        return None
    if len(text) > SOUL_MAX:
        raise SkillError(f"SOUL.md is over {SOUL_MAX} characters")
    return (sha(text), text) if text.strip() else None


def pin_soul(plan) -> None:
    """Pin the soul's sha on every node that runs an agent (not gates, merge or verify, which run no model)."""
    s = soul()
    if s:
        _store_put(soul_store_dir(), s[1])
    for n in plan.nodes:
        n.soul = s[0] if s and n.kind not in GATE_KINDS | {"merge", "verify"} else ""


def render_soul(want: str) -> str:
    if not want:
        return ""
    text = _store_get(soul_store_dir(), want)
    if text is None:
        s = soul()  # a soul pinned before the store existed is still the current file
        text = s[1] if s and s[0] == want else None
    if text is None:
        raise SkillError("SOUL.md is missing or changed since the plan was pinned")
    return f"## Soul (who you are on every step)\n{text.strip()}\n\n"


def pin(refs: list[SkillRef]) -> list[SkillRef]:
    """Keep only skills that are in the library, once each, at most MAX_PER_NODE; the sha always comes from the library."""
    lib, out = library(), []
    for r in refs:
        if r.name in lib and r.name not in [o.name for o in out] and len(out) < MAX_PER_NODE:
            _store_put(store_dir(), lib[r.name][1])  # skills added before the store existed get their copy now
            out.append(SkillRef(name=r.name, sha=lib[r.name][0]))
    return out


def render(refs: list[SkillRef]) -> str:
    """The text to put in front of the prompt. Fails if a skill is missing or changed since the plan was approved."""
    lib, parts = library(), []
    for r in refs:
        text = _store_get(store_dir(), r.sha)
        if text is None and r.name in lib and lib[r.name][0] == r.sha:
            text = lib[r.name][1]  # pre-store skill file
        if text is None:  # the pinned sha is truly absent
            raise SkillError(f"skill {r.name!r} is missing or changed since the plan was approved")
        parts.append(f"## Skill: {r.name}\n{text.strip()}")
    return ("Follow these skills for this step.\n\n" + "\n\n".join(parts) + "\n\n") if parts else ""


def export_to(dest: str) -> None:
    """Copy current skills, SOUL.md and both content-addressed stores to DEST, for syncing worker hosts."""
    import shutil
    from graphtory.runner.activities import graphtory_home
    h = graphtory_home()
    for d in ("skills", "soul-store"):
        if os.path.isdir(os.path.join(h, d)):
            shutil.copytree(os.path.join(h, d), os.path.join(dest, d), dirs_exist_ok=True)
    if os.path.exists(os.path.join(h, "SOUL.md")):
        os.makedirs(dest, exist_ok=True)
        shutil.copy(os.path.join(h, "SOUL.md"), os.path.join(dest, "SOUL.md"))


def import_from(src: str) -> None:
    """Inverse of export_to. Never deletes: stores only grow; current files are overwritten by the exporter's."""
    import shutil
    from graphtory.runner.activities import graphtory_home
    if not any(os.path.exists(os.path.join(src, x)) for x in ("skills", "soul-store", "SOUL.md")):
        raise SkillError(f"{src} holds no exported skills")
    h = graphtory_home()
    for d in ("skills", "soul-store"):
        if os.path.isdir(os.path.join(src, d)):
            shutil.copytree(os.path.join(src, d), os.path.join(h, d), dirs_exist_ok=True)
    if os.path.exists(os.path.join(src, "SOUL.md")):
        os.makedirs(h, exist_ok=True)
        shutil.copy(os.path.join(src, "SOUL.md"), os.path.join(h, "SOUL.md"))
