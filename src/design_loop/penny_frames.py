"""Approved Penny canvas variants and their reference-screen keys."""

from dataclasses import dataclass


@dataclass(frozen=True)
class Preview:
    reference: str
    screen: str
    state: str
    title: str

    @property
    def component(self) -> str:
        return "AccountOverview" if self.reference == "overview" else "PennyFrame"

    @property
    def fixture_ref(self) -> str:
        if self.reference == "overview":
            return "account.signed-in"
        return "penny." + self.reference


PREVIEWS = (
    Preview("overview", "account.overview", "signed-in", "Account overview"),
    Preview("dashboard", "dashboard", "signed-in", "Budget dashboard"),
    Preview("personal", "profile.personal", "signed-in", "Personal Information"),
    Preview(
        "personal-editor",
        "profile.personal.editor",
        "editing",
        "Edit Personal Information",
    ),
    Preview(
        "professional", "profile.professional", "signed-in", "Professional Information"
    ),
    Preview(
        "professional-editor",
        "profile.professional.editor",
        "editing",
        "Edit Professional Information",
    ),
    Preview("preferences", "profile.preferences", "signed-in", "Account Preferences"),
    Preview(
        "preferences-editor",
        "profile.preferences.editor",
        "editing",
        "Edit Account Preferences",
    ),
    Preview("loading", "profile.professional.editor", "loading", "Loading profile"),
    Preview(
        "load-error", "profile.professional.editor", "load-error", "Profile load error"
    ),
    Preview(
        "title-required",
        "profile.professional.editor",
        "title-required",
        "Job title required",
    ),
    Preview(
        "save-progress",
        "profile.professional.editor",
        "save-progress",
        "Save in progress",
    ),
    Preview("save-error", "profile.professional.editor", "save-error", "Save error"),
    Preview(
        "save-success", "profile.professional.editor", "save-success", "Save success"
    ),
)
BY_FIXTURE = {preview.fixture_ref: preview for preview in PREVIEWS}
