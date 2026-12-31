"""Offline file adapter. The operation key names a durable, reconcilable copy."""

import hashlib
import json
import os
from copy import deepcopy
from pathlib import Path
from uuid import NAMESPACE_URL, uuid4, uuid5


def digest(data):
    if not isinstance(data, bytes):
        data = json.dumps(data, sort_keys=True, separators=(",", ":")).encode()
    return hashlib.sha256(data).hexdigest()


def save(path: Path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name("." + uuid4().hex)
    raw = json.dumps(data, ensure_ascii=False, indent=2).encode()
    with tmp.open("xb") as f:
        f.write(raw)
        f.flush()
        os.fsync(f.fileno())
    if digest(tmp.read_bytes()) != digest(raw):
        raise OSError("artifact checksum failed")
    tmp.replace(path)
    fd = os.open(path.parent, os.O_DIRECTORY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def inventory():
    return {
        "pages": [
            {
                "name": device,
                "artboards": [
                    "dashboard",
                    "account.overview",
                    "profile.personal",
                    "profile.professional",
                    "profile.preferences",
                    "profile.personal.editor",
                    "profile.professional.editor",
                    "profile.preferences.editor",
                    "profile.loading",
                    "profile.load-error",
                    "save.progress",
                    "title.required",
                    "save.error",
                    "save.success",
                ],
            }
            for device in ("desktop", "mobile")
        ],
        "components": {
            "profile.edit": {
                "instanceOf": "button",
                "overrides": {"label": "Edit Profile"},
            }
        },
        "assets": ["Penny"],
        "fonts": ["DM Sans", "Instrument Serif"],
        "tokens": {
            "ink": "#20352b",
            "green": "#194a36",
            "line": "#c8d2c7",
            "paper": "#fffef8",
        },
        "text": [
            "Personal Information",
            "Professional Information",
            "Account Preferences",
        ],
        "renders": {"source": "reviewed local reference exports", "edition": 1},
    }


ELEMENTS = (
    "account",
    "profile.edit",
    "tab.personal",
    "tab.professional",
    "tab.preferences",
    "back",
    "title",
    "save",
    "keyboard",
    "history",
    "state",
    "retry",
)


def nodes(file_id, content):
    keys = set(ELEMENTS) | set(content["components"])
    for page in content["pages"]:
        for screen in page["artboards"]:
            keys.add(f"{page['name']}.{screen}")
            for element in ELEMENTS:
                keys.add(f"{screen}.{element}")
                keys.add(f"{page['name']}.{screen}.{element}")
    return {key: str(uuid5(NAMESPACE_URL, f"{file_id}:{key}")) for key in sorted(keys)}


def verify(parent, child):
    if parent["file_id"] == child["file_id"]:
        raise ValueError("copy must have a distinct file ID")
    for file in (parent, child):
        content = file["inventory"]
        if (
            not all(content.get(k) for k in inventory())
            or file["nodes"] != nodes(file["file_id"], content)
            or digest(content) != file["snapshot"]
        ):
            raise ValueError("incomplete or stale design inventory")
    if parent["inventory"] != child["inventory"]:
        raise ValueError("copy differs from parent")


def prepare(root, op, parent=None, readonly=False):
    """Reconcile by operation and full content, including after a lost receipt."""
    if readonly:
        if parent is None:
            raise ValueError("missing research snapshot")
        return deepcopy(parent)
    path = root / "paper" / (digest(op) + ".json")
    fid = "offline-" + str(uuid5(NAMESPACE_URL, op))
    content = deepcopy(parent["inventory"]) if parent else inventory()
    expected = {
        "operation": op,
        "file_id": fid,
        "url": "offline://" + fid,
        "inventory": content,
        "snapshot": digest(content),
        "nodes": nodes(fid, content),
    }
    if not path.exists():
        save(path, expected)
    actual = json.loads(path.read_text())
    if actual != expected:
        raise ValueError("ambiguous existing effect, inspect quarantined copy")
    if parent:
        verify(parent, actual)
    return actual


def edition_of(record):
    version = record["inventory"]["renders"]["edition"]
    if type(version) is not int or version not in (1, 2, 3):
        raise ValueError("unrecognized Penny design edition")
    return version


def design(working, edition, readonly=False):
    """A new branch inherits the copied design until a direction is chosen."""
    result = deepcopy(working)
    if readonly or edition == edition_of(result):
        return result
    if edition not in (2, 3):
        raise ValueError("unsupported revision direction")
    content = result["inventory"]
    content["renders"]["edition"] = edition
    content["text"] = inventory()["text"]
    if edition == 2:
        content["text"] = ["Personal Details", "Job & Employer", "Account Preferences"]
    else:
        content["text"].append(
            "Update your personal details, job information, and account preferences."
        )
    content["components"]["profile.edit"]["overrides"]["revision"] = (
        "clearer section labels" if edition == 2 else "overview entry guidance"
    )
    result["snapshot"] = digest(content)
    return result


def readback(root, expected):
    if expected["file_id"] == "fixture:penny":
        if digest(inventory()) != expected["snapshot"]:
            raise ValueError("fixture changed since import")
        return expected
    path = root / "paper" / (digest(expected["operation"]) + ".json")
    if path.is_symlink() or path.parent.is_symlink() or not path.is_file():
        raise ValueError("missing or unsafe Paper file")
    actual = json.loads(path.read_text())
    if actual != expected or actual["snapshot"] != digest(actual["inventory"]):
        raise ValueError(
            "Paper file drift. Preserve the source and review its snapshot."
        )
    return actual


def publish(root, working, desired, op):
    """Allow only a compare-and-swap on this iteration's reserved child."""
    if (
        working.get("operation") != op
        or desired.get("operation") != op
        or working["file_id"] != desired["file_id"]
    ):
        raise ValueError("wrong design write target")
    path = root / "paper" / (digest(op) + ".json")
    if path.is_symlink() or path.parent.is_symlink():
        raise ValueError("invalid design store")
    if json.loads(path.read_text()) != desired:
        readback(root, working)
        save(path, desired)
    return readback(root, desired)
