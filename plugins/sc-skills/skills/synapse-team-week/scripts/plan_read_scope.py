"""Plan team-week reads from explicit configuration and list_groups output.

Since 0.8 ``members`` is optional: when it is missing or empty, personal shelves
that are visible in ``list_groups`` and not owned by the viewer are adopted as
members automatically, and the single ``is_owner`` personal shelf (if any) is
treated as the viewer's own shelf.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any


def _suffix_label(group_id: str) -> str:
    return f"個人棚 …{group_id[-6:]}"


def auto_members(listed: list[Any]) -> tuple[list[dict[str, str]], str | None]:
    """Adopt visible, published, not-owned personal shelves as members.

    Returns ``(members, viewer_personal_group_id)``; the viewer's shelf is the
    single personal row flagged ``is_owner``, or ``None`` when absent/ambiguous.
    """
    members: list[dict[str, str]] = []
    owned: list[str] = []
    extra: set[str] = set()  # second and later own shelves carry ``share_to``
    for row in listed:
        if not isinstance(row, dict) or not isinstance(row.get("group_id"), str):
            continue
        if row.get("classification") != "personal":
            continue
        if row.get("status", "published") != "published":
            continue
        if row.get("is_owner") is True:
            owned.append(row["group_id"])
            if "share_to" in row:
                extra.add(row["group_id"])
            continue
        description = row.get("description")
        label = description.strip() if isinstance(description, str) and description.strip() \
            else _suffix_label(row["group_id"])
        members.append({"display_name": label, "personal_group_id": row["group_id"]})
    if len(owned) > 1:
        owned = [g for g in owned if g not in extra]
    return members, owned[0] if len(owned) == 1 else None


def plan_read_scope(payload: dict[str, Any]) -> dict[str, Any]:
    viewer = payload.get("viewer")
    members = payload.get("members")
    shared = payload.get("shared_groups", [])
    listed = payload.get("list_groups")
    if not isinstance(viewer, str) or not viewer:
        raise ValueError("viewer must be a non-empty display name")
    if members is not None and not isinstance(members, list):
        raise ValueError("members must be an array when present")
    if not isinstance(shared, list):
        raise ValueError("members and shared_groups must be arrays")
    if not isinstance(listed, list):
        raise ValueError("list_groups must be an array")

    members_source = "configured"
    viewer_personal_group_id: str | None = None
    if not members:
        members_source = "auto"
        members, viewer_personal_group_id = auto_members(listed)

    listed_by_id = {
        row.get("group_id"): row
        for row in listed
        if isinstance(row, dict) and isinstance(row.get("group_id"), str)
    }
    configured_personal_ids = [
        member.get("personal_group_id")
        for member in members
        if isinstance(member, dict) and isinstance(member.get("personal_group_id"), str)
    ]
    duplicate_personal_ids = {
        group_id
        for group_id in configured_personal_ids
        if configured_personal_ids.count(group_id) > 1
    }
    readable: list[str] = []
    unavailable_personal: list[str] = []
    unresolved: list[dict[str, str]] = []

    for member in members:
        if not isinstance(member, dict):
            raise ValueError("each member must be an object")
        display_name = member.get("display_name")
        group_id = member.get("personal_group_id")
        if not isinstance(display_name, str) or not isinstance(group_id, str):
            raise ValueError("member display_name and personal_group_id are required")
        if group_id in duplicate_personal_ids:
            if not any(row["group_id"] == group_id for row in unresolved):
                unresolved.append(
                    {"group_id": group_id, "reason": "duplicate_member_mapping"}
                )
            continue
        row = listed_by_id.get(group_id)
        if row is None:
            unavailable_personal.append(group_id)
            continue
        if row.get("classification") != "personal":
            unresolved.append({"group_id": group_id, "reason": "classification_mismatch"})
            continue
        readable.append(group_id)

    required_shared_settings = ("company_group_id", "development_group_id")
    missing_shared_settings = [
        key for key in required_shared_settings
        if not isinstance(payload.get(key), str) or not payload[key].strip()
    ]
    required_shared_ids = {
        payload[key] for key in required_shared_settings
        if key not in missing_shared_settings
    }
    duplicate_shared_mapping = not missing_shared_settings and len(required_shared_ids) != 2
    if duplicate_shared_mapping:
        unresolved.append({"group_id": next(iter(required_shared_ids)),
                           "reason": "duplicate_shared_mapping"})
    missing_shared: list[str] = []
    unexpected_shared: list[str] = []
    for group_id in shared:
        if not isinstance(group_id, str):
            raise ValueError("shared group IDs must be strings")
        if group_id not in required_shared_ids:
            unexpected_shared.append(group_id)
            continue
        if duplicate_shared_mapping:
            continue
        if group_id in listed_by_id:
            readable.append(group_id)
        else:
            missing_shared.append(group_id)

    omitted_shared = required_shared_ids - set(shared)

    if members_source == "auto":
        own_group_ids = set()
        if viewer_personal_group_id is not None:
            own_group_ids = {viewer_personal_group_id}
            readable.append(viewer_personal_group_id)
        other_group_ids = {member["personal_group_id"] for member in members}
    else:
        own_group_ids = {
            member["personal_group_id"]
            for member in members
            if member["display_name"] == viewer
        }
        other_group_ids = {
            member["personal_group_id"]
            for member in members
            if member["display_name"] != viewer
        }
    readable_set = set(readable)
    unresolved_group_ids = {row["group_id"] for row in unresolved}
    local_ready = (
        bool(own_group_ids)
        and own_group_ids <= readable_set
        and not missing_shared
        and not missing_shared_settings
        and not omitted_shared
        and not unexpected_shared
        and not duplicate_shared_mapping
        and not (own_group_ids & unresolved_group_ids)
    )
    cross_personal_ready = (
        bool(other_group_ids)
        and other_group_ids <= readable_set
        and not (other_group_ids & unresolved_group_ids)
    )
    return {
        "members_source": members_source,
        "viewer_personal_group_id": viewer_personal_group_id,
        "configured_member_count": len(members),
        "configured_member_display_names": [
            member["display_name"] for member in members
        ],
        "viewer_is_configured_member": bool(own_group_ids),
        "readable_group_ids": sorted(readable_set),
        "unavailable_personal_group_ids": sorted(unavailable_personal),
        "missing_shared_group_ids": sorted(missing_shared),
        "missing_shared_settings": missing_shared_settings,
        "omitted_required_shared_group_ids": sorted(omitted_shared),
        "unexpected_shared_group_ids": sorted(set(unexpected_shared)),
        "unresolved": unresolved,
        "local_existing_access_ready": local_ready,
        "cross_personal_read_ready": cross_personal_ready,
        "mode": "full_team" if local_ready and cross_personal_ready else "partial_existing_access",
    }


def _load(path: str) -> dict[str, Any]:
    text = sys.stdin.read() if path == "-" else Path(path).read_text(encoding="utf-8")
    value = json.loads(text)
    if not isinstance(value, dict):
        raise ValueError("input must be a JSON object")
    return value


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--input", default="-", help="JSON file or - for stdin")
    args = parser.parse_args()
    try:
        result = plan_read_scope(_load(args.input))
    except (OSError, ValueError, json.JSONDecodeError) as exc:
        print(json.dumps({"error": str(exc)}, ensure_ascii=False), file=sys.stderr)
        return 2
    print(json.dumps(result, ensure_ascii=False, indent=2, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
