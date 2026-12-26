import { useEffect, useRef, useState } from "react";
import { MemoryRouter } from "react-router-dom";
import seed from "../reference/account.json";
import { App } from "./App";
import type { Profile, ProfileClient } from "./profile";

const professionalEditor = "/account/professional?edit=1";
const paths = {
  dashboard: "/",
  personal: "/account/personal",
  "personal-editor": "/account/personal?edit=1",
  professional: "/account/professional",
  "professional-editor": professionalEditor,
  preferences: "/account/preferences",
  "preferences-editor": "/account/preferences?edit=1",
  loading: professionalEditor,
  "load-error": professionalEditor,
  "title-required": professionalEditor,
  "save-progress": professionalEditor,
  "save-error": professionalEditor,
  "save-success": professionalEditor,
} as const;

type Preview = keyof typeof paths;

function fixture(preview: Preview): ProfileClient {
  let profile: Profile = { ...seed };
  let failRead = preview === "load-error";
  let failSave = preview === "save-error";

  return {
    async readProfile(signal) {
      if (preview === "loading") {
        return new Promise<Profile>((_, reject) => {
          if (signal?.aborted) reject(signal.reason);
          else signal?.addEventListener("abort", () => reject(signal.reason), { once: true });
        });
      }
      if (failRead) {
        failRead = false;
        throw new Error("Fixture profile is unavailable");
      }
      return { ...profile };
    },
    async saveProfile(change) {
      if (preview === "save-progress") {
        return new Promise<Profile>(() => {});
      }
      if (failSave) {
        failSave = false;
        throw new Error("Fixture save is unavailable");
      }
      profile = { ...profile, ...change };
      return { ...profile };
    },
  };
}

function FixtureFrame({ preview }: { preview: Preview }) {
  const [client] = useState(() => fixture(preview));
  const root = useRef<HTMLDivElement>(null);
  const submitted = useRef(false);

  useEffect(() => {
    const content = root.current;
    if (
      !content ||
      !["title-required", "save-progress", "save-error", "save-success"].includes(preview)
    ) return;

    function initialize() {
      if (submitted.current) return;
      const title = content?.querySelector<HTMLInputElement>('input[data-geometry="title"]');
      if (!title?.form) return;
      submitted.current = true;
      observer.disconnect();
      title.value = preview === "title-required" ? "" : "Product Designer";
      title.form.requestSubmit();
    }

    const observer = new MutationObserver(initialize);
    observer.observe(content, { childList: true, subtree: true });
    initialize();
    return () => observer.disconnect();
  }, [preview]);

  return (
    <div ref={root} data-penny-preview={preview}>
      <MemoryRouter initialEntries={[paths[preview]]}>
        <App profileClient={client} />
      </MemoryRouter>
    </div>
  );
}

/** Each preview owns the same React views, a memory router and a fresh mock profile. */
export function PennyFrame({ preview }: { preview: Preview }) {
  return <FixtureFrame key={preview} preview={preview} />;
}
