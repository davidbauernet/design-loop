export interface Profile {
  name: string;
  email: string;
  title: string;
  employer: string;
  notifications: boolean;
}

export interface ProfileClient {
  readProfile(signal?: AbortSignal): Promise<Profile>;
  saveProfile(change: Partial<Profile>): Promise<Profile>;
}

export type Section = "personal" | "professional" | "preferences";

export const sections: Section[] = ["personal", "professional", "preferences"];

const sectionLabels = {
  personal: ["Personal Information", "Personal Details"],
  professional: ["Professional Information", "Job & Employer"],
  preferences: ["Account Preferences", "Account Preferences"],
} satisfies Record<Section, [string, string]>;

export function labelFor(section: Section) {
  return sectionLabels[section][__PENNY_VERSION__ === 2 ? 1 : 0];
}

export function isSection(value: string): value is Section {
  return sections.some((section) => section === value);
}

export async function readProfile(signal?: AbortSignal): Promise<Profile> {
  const response = await fetch("/api/profile", { cache: "no-store", signal });
  if (!response.ok) throw new Error("Profile could not load");
  return response.json();
}

export async function saveProfile(change: Partial<Profile>): Promise<Profile> {
  const response = await fetch("/api/profile", {
    method: "PATCH",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(change),
  });
  if (!response.ok) throw new Error("Profile could not save");
  return response.json();
}
