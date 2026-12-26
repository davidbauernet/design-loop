import { useState } from "react";
import { MemoryRouter } from "react-router-dom";
import { App } from "./App";
import seed from "../reference/account.json";
import type { Profile, ProfileClient } from "./profile";

/** Each artboard owns a fresh fixture and router. Preview saves stay in memory. */
export function OverviewFrame() {
  const [client] = useState<ProfileClient>(() => {
    let profile: Profile = { ...seed };
    return {
      async readProfile() {
        return { ...profile };
      },
      async saveProfile(change) {
        profile = { ...profile, ...change };
        return { ...profile };
      },
    };
  });

  return (
    <MemoryRouter initialEntries={["/account"]}>
      <App profileClient={client} />
    </MemoryRouter>
  );
}
