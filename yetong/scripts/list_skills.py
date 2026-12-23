#!/usr/bin/env python3
"""Read dispatch contracts from registered skills in this verified YETONG instance."""

from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path

from validate_registry import (
    DEFAULT_REGISTRY, DEFAULT_ROOT, safe_file, skill_description, skill_handoff, skill_name,
    validate, validate_runtime,
)


# Only these reviewed documents can supplement a selected, enabled module.
# Local aliases may point at the owner's knowledge base. Never load code from it.
LOCAL_SOURCES = {
    "yetong-chatroom": {
        "SKILL.md": "39de0dd244f89cf3f8398060eb3c1dbc9a4f7c5f4529edbb22d12edc399863ed"
    },
    "yetong-learning": {
        "SKILL.md": "62152cf3f6883db9d229018edec3dfaa5cefbb98d458c8e9a7946b162ca57482"
    },
    "yetong-deconstruct": {
        "SKILL.md": "478b08423be6feafc50aa8d3f51d8a1ca57f4144e3eeddeb19eb843ade463933",
        "references/cases.md": "477ddda3b4fcd1db19483e39d9e35e667e34b18f7bc29d628b77ea78d511d3a3",
        "references/framework.md": "1efcbb07d4c1ad4dff67848a49714d96a435cf7ef50f423db765360db9ad2f9a"
    },
    "yetong-knowledge": {
        "SKILL.md": "fc575472708a706ab7ed402f139d94e33d412e0eb9f7f1b808e4c0ebfa3d3511",
        "references/build.md": "2b53f5b35a59c124dd2a7001ce60a1ae4582437d173697bc2446fb134b0b7a1b",
        "references/change-control.md": "cfe7f0789ede01cc1b117f472c27eb29ec5054cb3144802e7a1057404455fd0c",
        "references/check-and-govern.md": "e4fd88ceff9015ba221ff46673c04e6b4c500c3e43c9b2aef69697e8d491fa6a",
        "references/host-entry.md": "5074eddab7c1fcf57d66480a03fc358986fde65e5f4d01bfb280d2787fe4900b",
        "references/query-and-version.md": "c261aecefe2454dcd746261e750edc7fd5a9cb0422481e349fb0093beb22d3ed",
        "references/store.md": "f6b746689d574ab0eccb91d3e114718c5648b2515a23a5064306343ddcb70fde",
        "scripts/check_navigation.py": "6bf8b8b1ca570e1a93094836f9f1d7b553e4e18557e3469c6c8a6ed3d0025966"
    }
}


def local_source(root: Path, identifier: str) -> dict:
    expected = LOCAL_SOURCES[identifier]
    name = identifier.replace("yetong-", "zyt-", 1)
    alias = root.resolve() / name
    result = {"name": name, "status": "mismatch", "entry": None, "references": []}
    try:
        if not alias.is_symlink() and not alias.exists():
            result["status"] = "absent"
            return result
        folder = alias.resolve(strict=True)
        if folder.name != name or not folder.is_dir():
            return result
        for relative, digest in expected.items():
            file = safe_file(folder, relative)
            if file.resolve() != file or file.stat().st_size > 256 * 1024:
                return result
            if hashlib.sha256(file.read_bytes()).hexdigest() != digest:
                return result
        entry = folder / "SKILL.md"
        if skill_name(entry) != name:
            return result
    except (OSError, RuntimeError, ValueError):
        return result
    return {
        "name": name, "status": "verified", "entry": str(entry),
        "references": [str(folder / path) for path in expected if path.startswith("references/")],
    }


def list_skills(root: Path) -> list[dict]:
    root = root.resolve()
    enabled = validate(root, DEFAULT_REGISTRY)
    validate_runtime(root, enabled)
    registry = json.loads(safe_file(root, DEFAULT_REGISTRY).read_text(encoding="utf-8"))
    result = []
    for item in registry["capabilities"]:
        if not item["enabled"]:
            continue
        entry = safe_file(root, item["entry"])
        result.append({
            "name": item["id"],
            "description": skill_description(entry),
            "handoff": skill_handoff(entry),
            "source": str(entry.parent),
            "entry": str(entry),
            "service_line": item["service_line"],
            "profile_requirement": item["profile_requirement"],
            "required_any_of": item["required_any_of"],
            "produces": item["produces"],
            "profile_check": str(safe_file(root, item["profile_check"])) if item["profile_check"] else None,
        })
    return result


def main() -> int:
    parser = argparse.ArgumentParser(description="读取当前安装的 YETONG 子技能与接手字段")
    parser.add_argument("--root", type=Path, default=DEFAULT_ROOT, help="当前这一套 Skills 的根目录")
    parser.add_argument("--local-source", choices=sorted(LOCAL_SOURCES), help="仅为选中的共用模块核验本机个人版")
    args = parser.parse_args()
    try:
        result = list_skills(args.root)
        if args.local_source:
            if not any(row["name"] == args.local_source for row in result):
                raise ValueError(f"模块未启用：{args.local_source}")
            result = local_source(args.root, args.local_source)
    except (OSError, UnicodeError, ValueError) as exc:
        print(f"候选读取未通过：{exc}")
        return 1
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
