"""Edit Profile interaction intent and its binding to the independent QA runner."""

from dataclasses import dataclass
from typing import Any

from .canvas import DEVICES, CanvasManifest
from .contracts import InteractionSpec
from .penny_frames import PREVIEWS
from .storage import ConflictError

OVERVIEW_DESTINATIONS = ("profile.personal.editor", "profile.professional.editor")
_PREVIEW = {preview.reference: preview for preview in PREVIEWS}


@dataclass(frozen=True)
class Binding:
    preview: str
    spec: InteractionSpec
    legacy: tuple[str, str, str | None]
    measured: bool


def _bindings(overview_destination: str | None) -> list[Binding]:
    if (
        overview_destination is not None
        and overview_destination not in OVERVIEW_DESTINATIONS
    ):
        raise ValueError("unsupported overview editor destination")

    rows = []

    def add(
        preview,
        element,
        check,
        destination,
        feedback,
        *,
        legacy=None,
        trigger="click",
        action="navigate",
        return_behavior="Back returns to the preceding view",
        measured=True,
    ):
        frame = _PREVIEW[preview]
        spec = InteractionSpec(
            screen=frame.screen,
            state=frame.state,
            element=element,
            trigger=trigger,
            preconditions=["signed-in"],
            action=action,
            destination=destination,
            feedback=feedback,
            return_behavior=return_behavior,
            check=check,
        )
        rows.append(
            Binding(
                preview, spec, legacy or (frame.screen, element, destination), measured
            )
        )

    add(
        "dashboard",
        "account-link",
        "account.entry",
        "account.overview",
        "Show Account overview",
        legacy=("dashboard", "account", "account.overview"),
    )
    add(
        "overview",
        "edit-profile",
        "profile.overview.entry",
        overview_destination,
        "Show the selected editing tab",
        legacy=("account.overview", "profile.edit", "profile.personal"),
        action="Open Edit Profile",
        return_behavior="Back returns to the overview and restores focus to Edit Profile",
    )
    for section in ("personal", "professional", "preferences"):
        screen = "profile." + section
        editor = screen + ".editor"
        add(
            section,
            "edit-profile",
            screen + ".entry",
            editor,
            "Open the current section's editor",
            legacy=(screen, "profile.edit", screen),
            return_behavior="Back returns to the section and restores focus to Edit Profile",
        )
        add(
            section,
            "tab-" + section,
            screen + ".tab",
            screen,
            "Select the named tab and focus the main content",
            legacy=(screen, "tab." + section, screen),
        )
        add(
            section,
            "back-overview",
            screen + ".back",
            "account.overview",
            "Show the account overview and focus its main content",
            legacy=(screen, "back", "account.overview"),
            # The approved visual inventory has no box for this link. QA checks
            # the actual accessible link and its behavior independently.
            measured=False,
        )

    editor = "profile.professional.editor"
    add(
        "professional-editor",
        "title",
        "title.input",
        None,
        "Keep the edited title visible",
        trigger="input",
        action="update",
    )
    add(
        "title-required",
        "title-error",
        "title.required",
        None,
        "Show Enter a job title and focus the field",
        legacy=("title.required", "state", None),
        trigger="invalid",
        action="validate",
    )
    add(
        "professional-editor",
        "save",
        "save.success",
        None,
        "Persist the new title without changing the employer",
        action="save",
    )
    add(
        "save-success",
        "save-status",
        "save.success",
        None,
        "Announce Changes saved in the editor",
        legacy=("save.success", "state", None),
        trigger="success",
        action="announce",
    )
    add(
        "save-error",
        "save-error",
        "save.error",
        None,
        "Preserve unsaved inputs and offer retry",
        legacy=("save.error", "state", None),
        trigger="error",
        action="announce",
    )
    add(
        "loading",
        "loading",
        "profile.loading",
        None,
        "Show loading feedback while profile details are requested",
        legacy=("profile.loading", "state", None),
        trigger="load",
        action="announce",
    )
    add(
        "load-error",
        "load-retry",
        "profile.load.recovery",
        None,
        "Retry loading the account without losing the current route",
        legacy=("profile.loading", "retry", None),
        action="retry",
    )
    add(
        "professional-editor",
        "title",
        "profile.keyboard",
        None,
        "Allow keyboard edits and submission",
        legacy=(editor, "keyboard", None),
        trigger="key",
        action="update",
    )
    add(
        "professional-editor",
        "browser-history",
        "profile.navigation.history",
        "profile.personal.editor",
        "Return to the previous editor in browser history",
        legacy=(editor, "history", "profile.personal.editor"),
        trigger="back",
        measured=False,
    )
    return rows


def interactions(*, overview_destination: str | None = None) -> list[InteractionSpec]:
    """Return the Penny intent. The overview destination is unset before CLR-001."""
    return [binding.spec for binding in _bindings(overview_destination)]


def qa_binding(
    manifest: CanvasManifest,
    specs: list[InteractionSpec | dict[str, Any]],
    frame_refs: dict[str, dict[str, Any]],
) -> tuple[list[dict[str, Any]], dict[str, str]]:
    """Project the approved v3 intent onto the browser worker's strict fixture roster."""
    bindings = _bindings("profile.personal.editor")
    if [InteractionSpec.model_validate(row) for row in specs] != [
        binding.spec for binding in bindings
    ]:
        raise ConflictError(
            "Edit Profile QA requires the approved Personal and current-section behavior"
        )
    frames = {
        (frame.device, frame.preview.reference): frame for frame in manifest.frames
    }
    projected = []
    design_nodes = {}
    for binding in bindings:
        spec = binding.spec
        for device in DEVICES:
            frame = frames.get((device, binding.preview))
            reference = frame_refs.get(frame.id) if frame else None
            if not reference or (
                binding.measured and not reference.get("elements", {}).get(spec.element)
            ):
                raise ConflictError(
                    f"missing {device} reference for {spec.screen} {spec.element}"
                )
        screen, element, destination = binding.legacy
        node = f"{spec.screen}.{spec.state}.{spec.element}"
        design_nodes[f"{screen}.{element}"] = node
        payload = spec.model_dump(exclude={"state"})
        payload.update(
            screen=screen, element=element, destination=destination, node=node
        )
        projected.append(payload)
    return projected, design_nodes
