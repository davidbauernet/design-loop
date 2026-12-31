"""Versioned contracts for an authenticated connector-capable Paper host."""

import base64
import hashlib
import hmac
import os
import re
from collections.abc import Mapping
from pathlib import Path
from typing import Annotated, Literal
from urllib.parse import urlsplit

from pydantic import Field, TypeAdapter, model_validator

from ..evaluation import FirstImpression
from ..models import DesignManifest, InteractionSpec, Positive, Record, Text
from .paper import digest

Sha = Annotated[str, Field(pattern=r"^[a-f0-9]{64}$")]
Key = Annotated[str, Field(pattern=r"^[A-Za-z0-9][A-Za-z0-9._-]{0,159}$")]
HostRole = Literal[
    "controller", "designer", "engineer", "qa", "researcher", "generator"
]
HOST_ROLES = frozenset(
    {"controller", "designer", "engineer", "qa", "researcher", "generator"}
)
READ_TOOLS = frozenset(
    {
        "get_guide",
        "list_resources",
        "open_file",
        "get_basic_info",
        "get_children",
        "get_node_info",
        "get_jsx",
        "get_jsx_component",
        "get_tokens",
        "get_font_family_info",
        "get_screenshot",
        "export",
        "export_jsx",
    }
)
MAX_EXPORT_BYTES = 40_000_000


def authenticate(role: str, environ: Mapping[str, str] | None = None) -> bool:
    """The local operator provisions scoped hash verifiers and injects a role token."""
    if role not in HOST_ROLES:
        return False
    environ = os.environ if environ is None else environ
    configured = environ.get(f"DESIGN_LOOP_HOST_{role.upper()}_TOKEN_SHA256", "")
    supplied = environ.get("DESIGN_LOOP_HOST_TOKEN", "")
    if (
        not supplied
        or len(supplied) > 1024
        or not re.fullmatch(r"[a-f0-9]{64}", configured)
    ):
        return False
    return hmac.compare_digest(
        configured, hashlib.sha256(supplied.encode()).hexdigest()
    )


class Page(Record):
    key: Key
    name: Text
    artboards: list[Key]


class Component(Record):
    source: Key | None
    link: str | None
    props: dict[str, str]
    overrides: dict[str, str]
    definition_digest: Sha


class Inventory(Record):
    pages: list[Page] = Field(min_length=1)
    components: dict[Key, Component]
    assets: dict[Key, Sha]
    fonts: list[Text] = Field(min_length=1)
    tokens: dict[str, str]
    text: dict[Key, str]
    element_digests: dict[Key, Sha]
    renders: dict[Key, Sha] = Field(min_length=1)

    @model_validator(mode="after")
    def complete(self):
        boards = [key for page in self.pages for key in page.artboards]
        pages = [page.key for page in self.pages]
        if (
            len(set(pages)) != len(pages)
            or len(set(boards)) != len(boards)
            or set(boards) != self.renders.keys()
            or not set(boards) <= self.element_digests.keys()
            or not self.text.keys() <= self.element_digests.keys()
            or not self.components.keys() <= self.element_digests.keys()
            or any(
                item.source and item.source not in self.components
                for item in self.components.values()
            )
        ):
            raise ValueError("Paper inventory has missing or ambiguous stable keys")
        return self


class Inspection(Record):
    manifest: DesignManifest
    name: Text
    team: Text
    destination: Text | None
    inventory: Inventory
    nodes: dict[Key, Text]
    unavailable_fonts: list[Text]
    unresolved_assets: list[Text]

    @model_validator(mode="after")
    def consistent(self):
        url = urlsplit(self.manifest.url)
        if url.scheme != "https" or not url.hostname or url.username or url.password:
            raise ValueError("Paper file requires an HTTPS resource URL")
        if self.unavailable_fonts or self.unresolved_assets:
            raise ValueError(
                "Paper snapshot has unavailable fonts or unresolved assets"
            )
        if self.manifest.snapshot != digest(self.inventory.model_dump(mode="json")):
            raise ValueError("Paper snapshot digest does not match the inspection")
        if (
            self.nodes.keys() != self.inventory.element_digests.keys()
            or len(set(self.nodes.values())) != len(self.nodes)
            or {screen.key for screen in self.manifest.screens}
            != self.inventory.renders.keys()
        ):
            raise ValueError("Paper stable node map or screens are incomplete")
        pages = {
            key: page.key for page in self.inventory.pages for key in page.artboards
        }
        for screen in self.manifest.screens:
            if (
                self.nodes[screen.key] != screen.node
                or pages[screen.key] != screen.page
            ):
                raise ValueError("screen does not match its inventoried Paper node")
        return self


class Capabilities(Record):
    team: Text
    destination: Text | None
    guide_digest: Sha
    tools: dict[Key, Sha]
    native_copy_tool: Key | None
    disposable_copy: Inspection | None
    disposable_parent_before: Inspection | None
    disposable_parent_after: Inspection | None


class Operation(Record):
    version: Literal[1]


class InspectWork(Operation):
    kind: Literal["inspect"]
    file_id: Text


class CapabilityWork(Operation):
    kind: Literal["capabilities"]
    destination: Text | None
    probe_file: Text | None


class CopyWork(Operation):
    kind: Literal["duplicate", "rename-copy", "reconcile-copy", "verify-copy"]
    key: Key
    temporary_name: Text
    final_name: Text
    destination: Text
    parent: Inspection
    candidate_id: Text | None
    tool: Key | None


class CopyAcknowledgment(Record):
    key: Key
    destination: Text
    child_id: Text
    temporary_name: Text
    connector_receipt: Text


class Resource(Record):
    file_id: Text
    name: Text
    destination: Text


class CopyReadback(Record):
    key: Key
    destination: Text
    listing_complete: Literal[True]
    matches: list[Resource]
    parent_after: Inspection
    child: Inspection | None


class Change(Record):
    element: Key
    before: str
    after: Text

    @model_validator(mode="after")
    def changed(self):
        if self.before == self.after:
            raise ValueError("an approved Paper change must alter text")
        return self


class EditWork(Operation):
    kind: Literal["edit", "verify-edit"]
    working: Inspection
    parent: Inspection
    changes: list[Change] = Field(min_length=1)
    approval_ref: Text


class EditAcknowledgment(Record):
    file_id: Text
    previous_snapshot: Sha
    edited_nodes: list[Text]
    connector_receipt: Text


class EditReadback(Record):
    parent_after: Inspection
    working_after: Inspection


class ExportWork(Operation):
    kind: Literal["export"]
    inspection: Inspection
    edition: Positive


class ExportFile(Record):
    name: Key
    sha256: Sha
    content: Annotated[str, Field(min_length=1, max_length=MAX_EXPORT_BYTES * 4 // 3)]


class Rect(Record):
    x: float = Field(allow_inf_nan=False)
    y: float = Field(allow_inf_nan=False)
    width: float = Field(gt=0, allow_inf_nan=False)
    height: float = Field(gt=0, allow_inf_nan=False)


class ScreenExport(Record):
    screen: Key
    node: Text
    screenshot: ExportFile
    jsx: ExportFile
    geometry: dict[Key, Rect] = Field(min_length=1)
    scale: Literal[1]


class ExportEvidence(Record):
    file_id: Text
    snapshot: Sha
    edition: Positive
    screens: list[ScreenExport] = Field(min_length=1)
    spec: list[InteractionSpec] = Field(min_length=1)


class ApprovalWork(Operation):
    kind: Literal["approve-export"]
    reference_dir: Text
    file_id: Text
    snapshot: Sha
    capture_digest: Sha


class ExportApproval(Record):
    file_id: Text
    snapshot: Sha
    capture_digest: Sha
    approved: bool
    rationale: Text


class ImpressionWork(Operation):
    kind: Literal["impression-review", "impression-review-tiebreak"]
    impression: FirstImpression
    accepted_offering: list[Text]
    accepted_audience: list[Text]
    essential_cues: dict[Text, list[Text]]


class SemanticJudgment(Record):
    offering: bool
    audience: bool
    cues: list[Text]
    rationale: Text


Work = Annotated[
    InspectWork
    | CapabilityWork
    | CopyWork
    | EditWork
    | ExportWork
    | ApprovalWork
    | ImpressionWork,
    Field(discriminator="kind"),
]
WORK = TypeAdapter(Work)
CONTRACTS = {
    "inspect": ("designer", Inspection),
    "capabilities": ("controller", Capabilities),
    "duplicate": ("controller", CopyAcknowledgment),
    "rename-copy": ("controller", CopyAcknowledgment),
    "reconcile-copy": ("qa", CopyReadback),
    "verify-copy": ("qa", CopyReadback),
    "edit": ("designer", EditAcknowledgment),
    "verify-edit": ("qa", EditReadback),
    "export": ("designer", ExportEvidence),
    "approve-export": ("qa", ExportApproval),
    "impression-review": ("researcher", SemanticJudgment),
    "impression-review-tiebreak": ("qa", SemanticJudgment),
}
WRITES = frozenset({"duplicate", "rename-copy", "edit"})


class Receipt(Record):
    version: Literal[1]
    job: Text
    attempt: Positive
    input_revision: Positive
    actor: HostRole
    kind: Text
    evidence: dict


def make_work(kind, **kwargs) -> Work:
    return validate_work({"version": 1, "kind": kind, **kwargs})


def validate_work(raw) -> Work:
    return WORK.validate_python(raw)


def verify_copy(parent, parent_after, child, destination):
    if parent != parent_after:
        raise ValueError("Paper parent changed after the copy intent")
    if child.manifest.file_id == parent.manifest.file_id:
        raise ValueError("the Paper copy must have a distinct file identity")
    if (child.team, child.destination) != (parent.team, destination):
        raise ValueError("copy is outside the designated Paper team or destination")
    if child.inventory != parent.inventory:
        raise ValueError(
            "Paper copy differs in canonical content, components or renders"
        )
    parent_screens = [
        (s.key, s.page, s.state, s.width, s.height) for s in parent.manifest.screens
    ]
    child_screens = [
        (s.key, s.page, s.state, s.width, s.height) for s in child.manifest.screens
    ]
    if parent_screens != child_screens:
        raise ValueError("Paper copy changed screen mapping or dimensions")


def decoded(export: ExportFile):
    try:
        raw = base64.b64decode(export.content, validate=True)
    except ValueError as error:
        raise ValueError("invalid Paper export encoding") from error
    if digest(raw) != export.sha256:
        raise ValueError("Paper export digest differs from its receipt")
    return raw


def validate_receipt(work: Work, raw, *, actor, job, attempt, input_revision):
    envelope = Receipt.model_validate(raw)
    owner, evidence_type = CONTRACTS[work.kind]
    if (
        envelope.actor,
        envelope.job,
        envelope.attempt,
        envelope.input_revision,
        envelope.kind,
    ) != (actor, job, attempt, input_revision, work.kind) or owner != actor:
        raise ValueError(
            "host receipt does not match the assigned role, attempt and input revision"
        )
    evidence = evidence_type.model_validate(envelope.evidence)
    if isinstance(work, InspectWork) and evidence.manifest.file_id != work.file_id:
        raise ValueError("Paper inspection targeted a different file")
    if isinstance(work, CapabilityWork):
        if (
            evidence.destination != work.destination
            or not READ_TOOLS <= evidence.tools.keys()
        ):
            raise ValueError(
                "Paper capabilities lack destination or read/export tool evidence"
            )
        copy_evidence = (
            evidence.disposable_copy,
            evidence.disposable_parent_before,
            evidence.disposable_parent_after,
        )
        if evidence.native_copy_tool:
            if (
                evidence.native_copy_tool not in {"duplicate_file", "copy_file"}
                or evidence.native_copy_tool not in evidence.tools
                or any(item is None for item in copy_evidence)
                or not evidence.destination
                or not work.probe_file
            ):
                raise ValueError(
                    "native copy is missing independently verified disposable evidence"
                )
            child, parent, parent_after = copy_evidence
            verify_copy(parent, parent_after, child, evidence.destination)
            if (
                evidence.team != child.team
                or parent.manifest.file_id != work.probe_file
            ):
                raise ValueError("native copy capability was verified on another team")
        elif any(item is not None for item in copy_evidence):
            raise ValueError(
                "disposable copy capability requires a native whole-file tool"
            )
    if isinstance(work, CopyWork):
        if (evidence.key, evidence.destination) != (work.key, work.destination):
            raise ValueError("Paper copy evidence does not match its intent")
        if isinstance(evidence, CopyAcknowledgment):
            if (
                evidence.child_id == work.parent.manifest.file_id
                or evidence.temporary_name != work.temporary_name
                or (
                    work.candidate_id is not None
                    and evidence.child_id != work.candidate_id
                )
            ):
                raise ValueError(
                    "native copy receipt conflicts with the reserved target"
                )
        else:
            if work.parent != evidence.parent_after:
                raise ValueError("Paper parent is no longer unchanged")
            if len(evidence.matches) > 1:
                raise ValueError("multiple candidates match the Paper operation")
            if not evidence.matches:
                if (
                    evidence.child is not None
                    or work.kind != "reconcile-copy"
                    or work.candidate_id
                ):
                    raise ValueError(
                        "Paper copy verification requires a destination resource"
                    )
            else:
                child, match = evidence.child, evidence.matches[0]
                if (
                    child is None
                    or (child.manifest.file_id, child.name, child.destination)
                    != (match.file_id, match.name, match.destination)
                    or (
                        work.candidate_id is not None
                        and work.candidate_id != match.file_id
                    )
                    or match.name not in {work.temporary_name, work.final_name}
                ):
                    raise ValueError("Paper copy does not match the operation resource")
                verify_copy(work.parent, evidence.parent_after, child, work.destination)
                if work.kind == "verify-copy" and match.name != work.final_name:
                    raise ValueError("verify the whole-file copy after final naming")
    if isinstance(work, EditWork):
        stable_keys = {change.element for change in work.changes}
        if (
            work.working.manifest.file_id == work.parent.manifest.file_id
            or len(stable_keys) != len(work.changes)
            or any(
                work.working.inventory.text.get(change.element) != change.before
                for change in work.changes
            )
        ):
            raise ValueError(
                "approved edit targets a stale snapshot or the immutable parent"
            )
        if isinstance(evidence, EditAcknowledgment):
            if (evidence.file_id, evidence.previous_snapshot) != (
                work.working.manifest.file_id,
                work.working.manifest.snapshot,
            ) or set(evidence.edited_nodes) != {
                work.working.nodes[key] for key in stable_keys
            }:
                raise ValueError(
                    "Paper edit acknowledgement exceeds the approved write"
                )
        else:
            after = evidence.working_after
            before_content = work.working.inventory.model_dump()
            expected_text = before_content.pop("text") | {
                item.element: item.after for item in work.changes
            }
            actual_content = after.inventory.model_dump()
            actual_text = actual_content.pop("text")
            changed = {
                key
                for key, value in actual_content["element_digests"].items()
                if before_content["element_digests"].get(key) != value
            }
            for key in ("renders", "element_digests"):
                before_content.pop(key)
                actual_content.pop(key)
            if (
                evidence.parent_after != work.parent
                or after.nodes != work.working.nodes
                or (after.manifest.file_id, after.team, after.destination)
                != (
                    work.working.manifest.file_id,
                    work.working.team,
                    work.working.destination,
                )
                or after.manifest.snapshot == work.working.manifest.snapshot
                or actual_text != expected_text
                or before_content != actual_content
                or stable_keys != changed
            ):
                raise ValueError(
                    "Paper edit readback differs from the authorized change"
                )
    if isinstance(work, ExportWork):
        _verify_export(work, evidence)
    if isinstance(work, ApprovalWork) and (
        evidence.file_id,
        evidence.snapshot,
        evidence.capture_digest,
    ) != (work.file_id, work.snapshot, work.capture_digest):
        raise ValueError("export approval targets different evidence")
    if isinstance(work, ImpressionWork) and (
        set(evidence.cues) - work.essential_cues.keys()
        or len(set(evidence.cues)) != len(evidence.cues)
    ):
        raise ValueError("semantic review claims an unknown or duplicate cue")
    return evidence


def _verify_export(work: ExportWork, evidence: ExportEvidence):
    design = work.inspection
    if (evidence.file_id, evidence.snapshot, evidence.edition) != (
        design.manifest.file_id,
        design.manifest.snapshot,
        work.edition,
    ):
        raise ValueError("Paper export is for a different file, snapshot or edition")
    screens = {screen.key: screen for screen in design.manifest.screens}
    if {row.screen for row in evidence.screens} != screens.keys() or len(
        evidence.screens
    ) != len(screens):
        raise ValueError("Paper export lacks the inspected screen roster")
    files = set()
    size = 0
    for row in evidence.screens:
        s = screens[row.screen]
        if row.node != s.node:
            raise ValueError("Paper export uses a stale screen node")
        for ref in (row.screenshot, row.jsx):
            if ref.name in files:
                raise ValueError("Paper export reuses an artifact path")
            files.add(ref.name)
            size += len(decoded(ref))
            if size > MAX_EXPORT_BYTES:
                raise ValueError("Paper export exceeds its total import limit")
        png = decoded(row.screenshot)
        if (
            not row.screenshot.name.endswith(".png")
            or png[:16] != b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR"
            or len(png) < 33
            or int.from_bytes(png[16:20], "big") != s.width
            or int.from_bytes(png[20:24], "big") != s.height
            or row.screenshot.sha256 != design.inventory.renders[s.key]
            or row.screenshot.name != s.screenshot_ref
            or row.jsx.name != s.jsx_ref
        ):
            raise ValueError(
                "Paper screenshot differs from the inspected render or dimensions"
            )
        jsx = decoded(row.jsx)
        if not row.jsx.name.endswith(".jsx") or not jsx.decode("utf-8").strip():
            raise ValueError("Paper JSX export is missing or malformed")
    interaction_keys = set()
    screen_keys = screens.keys() | {key.split(".", 1)[-1] for key in screens}
    for item in evidence.spec:
        key = item.screen, item.element, item.trigger
        if (
            key in interaction_keys
            or item.screen not in screen_keys
            or (item.destination and item.destination not in screen_keys)
            or design.nodes.get(f"{item.screen}.{item.element}") != item.node
        ):
            raise ValueError(
                "interaction references an unknown or duplicate Paper element"
            )
        interaction_keys.add(key)


def capture_digest(evidence: ExportEvidence):
    return digest(
        evidence.model_dump(
            mode="json",
            exclude={
                "screens": {"__all__": {"screenshot": {"content"}, "jsx": {"content"}}}
            },
        )
    )


def preserve(path: Path, raw: bytes):
    """Recover an interrupted import without replacing a differing artifact."""
    if path.absolute() != path.resolve():
        raise ValueError("Paper import path contains a symbolic link")
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.exists() and not path.is_file():
        raise ValueError("Paper import path is not a regular file")
    if not path.exists():
        temporary = path.with_name(f".{path.name}.{os.getpid()}.tmp")
        try:
            with temporary.open("xb") as stream:
                stream.write(raw)
                stream.flush()
                os.fsync(stream.fileno())
            os.link(temporary, path)
        finally:
            temporary.unlink(missing_ok=True)
    if path.read_bytes() != raw:
        raise ValueError("Paper import artifact differs from its approved content")
