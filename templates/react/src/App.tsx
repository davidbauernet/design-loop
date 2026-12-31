import { useEffect, useRef, useState } from "react";
import type { FormEvent, MouseEvent } from "react";
import {
  Link, Navigate, NavLink, Route, Routes,
  useLocation, useNavigate, useParams,
} from "react-router-dom";
import "@fontsource/instrument-serif/latin-400.css";
import "@fontsource/dm-sans/latin-400.css";
import "@fontsource/dm-sans/latin-500.css";
import "@fontsource/dm-sans/latin-600.css";
import "@fontsource/dm-sans/latin-700.css";
import { Dashboard } from "./design/Dashboard";
import { ProfileFields } from "./design/ProfileFields";
import { isSection, labelFor, readProfile, saveProfile, sections } from "./profile";
import type { Profile, ProfileClient, Section } from "./profile";
import "./styles.css";

const networkProfile: ProfileClient = { readProfile, saveProfile };

export function App({ profileClient = networkProfile }: { profileClient?: ProfileClient }) {
  const location = useLocation();
  const previousPath = useRef(location.pathname + location.search);
  const main = useRef<HTMLDivElement>(null);

  useEffect(() => {
    const path = location.pathname + location.search;
    if (previousPath.current !== path) {
      const requested = location.state?.focus === "edit-profile" ? "edit-profile" : "main";
      const focusTarget = main.current?.querySelector<HTMLElement>("#" + requested);
      focusTarget?.focus({ preventScroll: true });
      window.scrollTo(0, 0);
    }
    previousPath.current = path;
  }, [location]);

  return (
    <div ref={main} data-penny-version={__PENNY_VERSION__}>
      <a className="skip-link" href="#main">Skip to content</a>
      <header className="topbar">
        <div className="topbar-inner">
          <Link className="wordmark" to="/" aria-label="Penny dashboard">penny<span>.</span></Link>
          <nav aria-label="Main navigation">
            <NavLink to="/" end>Dashboard</NavLink>
            <NavLink to="/account" data-geometry="account-link">
              <span className="account-icon" aria-hidden="true" />Account
            </NavLink>
          </nav>
        </div>
      </header>
      <Routes>
        <Route path="/" element={<Dashboard />} />
        <Route path="/account" element={<Account profileClient={profileClient} />} />
        <Route path="/account/:section" element={<Account profileClient={profileClient} />} />
        <Route path="*" element={<Navigate to="/" replace />} />
      </Routes>
    </div>
  );
}

function Account({ profileClient }: { profileClient: ProfileClient }) {
  const { section: sectionParam } = useParams<{ section: string }>();
  const location = useLocation();
  const navigate = useNavigate();
  const section = sectionParam && isSection(sectionParam) ? sectionParam : undefined;
  const editing = Boolean(section && new URLSearchParams(location.search).get("edit") === "1");
  const sectionKey = section ?? "overview";
  const [profile, setProfile] = useState<Profile>();
  const [loadFailed, setLoadFailed] = useState(false);
  const [loadAttempt, setLoadAttempt] = useState(0);

  useEffect(() => {
    const controller = new AbortController();
    profileClient.readProfile(controller.signal).then(setProfile).catch(() => {
      if (!controller.signal.aborted) setLoadFailed(true);
    });
    return () => controller.abort();
  }, [loadAttempt, profileClient]);

  if (sectionParam && !section) return <Navigate to="/account" replace />;

  const entryFrom = typeof location.state?.entryFrom === "string" && (
    location.state.entryFrom === "/account" ||
    sections.some((item) => location.state.entryFrom === "/account/" + item)
  ) ? location.state.entryFrom : "/account";
  const editDestination = "/account/" + (section ?? "personal") + "?edit=1";

  function returnFromEditor(event: MouseEvent<HTMLAnchorElement>) {
    if (event.metaKey || event.shiftKey || event.ctrlKey || event.altKey || event.button !== 0) return;
    event.preventDefault();
    navigate(entryFrom, { replace: true, state: { focus: "edit-profile" } });
  }

  return (
    <main
      id="main"
      className="account-page page"
      tabIndex={-1}
      data-screen={"account." + sectionKey + (editing ? ".editor" : "")}
    >
      <div className="account-intro">
        <p className="eyebrow">Your Penny account</p>
        <div className="account-title">
          <h1 data-geometry="heading">{editing ? "Edit profile" : "Your profile"}</h1>
          {!editing && (
            <Link
              id="edit-profile"
              className="button primary"
              to={editDestination}
              state={{ entryFrom: location.pathname }}
              data-geometry="edit-profile"
              data-displaced={__PENNY_FAULT__ === "displacement" && !section ? "true" : undefined}
            >Edit Profile</Link>
          )}
        </div>
      </div>

      <div className="account-card" data-geometry="profile-panel">
        {section && (
          <nav className="section-tabs" aria-label="Profile sections" data-geometry="tabs">
            {sections.map((item) => (
              <NavLink
                key={item}
                to={"/account/" + item + (editing ? "?edit=1" : "")}
                state={editing ? { entryFrom } : undefined}
                data-geometry={"tab-" + item}
              >{labelFor(item)}</NavLink>
            ))}
          </nav>
        )}

        <section className="profile-panel" aria-labelledby="profile-heading">
          <h2 id="profile-heading">{section ? labelFor(section) : "Account overview"}</h2>
          {__PENNY_VERSION__ === 3 && !section && (
            <p className="overview-guidance" data-geometry="overview-guidance">
              Update your personal details, job information, and account preferences.
            </p>
          )}
          {loadFailed && (
            <div role="alert" className="notice error" data-geometry="load-error">
              <p>We couldn’t load your profile.</p>
              <button className="button secondary" data-geometry="load-retry" onClick={() => {
                setLoadFailed(false);
                setLoadAttempt((attempt) => attempt + 1);
              }}>Try again</button>
            </div>
          )}
          {!profile && !loadFailed && <p role="status" data-geometry="loading">Loading your profile…</p>}
          {profile && !section && (
            <>
              <dl className="profile-fields">
                <div><dt>Name</dt><dd>{profile.name}</dd></div>
                <div><dt>Email address</dt><dd>{profile.email}</dd></div>
              </dl>
              <nav className="section-links" aria-label="Profile sections">
                {sections.map((item) => (
                  <Link key={item} to={"/account/" + item} data-geometry={"section-" + item}>{labelFor(item)}<span aria-hidden="true">→</span></Link>
                ))}
              </nav>
            </>
          )}
          {profile && section && !editing && (
            <ProfileFields section={section} profile={profile} editing={false} errors={{}} firstInput={{ current: null }} />
          )}
          {profile && section && editing && (
            <ProfileEditor key={section} section={section} profile={profile} saveProfile={profileClient.saveProfile} onSave={setProfile} />
          )}
        </section>
      </div>
      {editing && <Link className="return-link" data-geometry="back" to={entryFrom} onClick={returnFromEditor}>← Back to profile</Link>}
      {section && !editing && <Link className="return-link" to="/account">← Back to overview</Link>}
    </main>
  );
}

function ProfileEditor({
  section, profile, saveProfile, onSave,
}: { section: Section; profile: Profile; saveProfile: ProfileClient["saveProfile"]; onSave: (value: Profile) => void }) {
  const firstInput = useRef<HTMLInputElement | null>(null);
  const status = useRef<HTMLParagraphElement | null>(null);
  const saving = useRef(false);
  const [errors, setErrors] = useState<Partial<Record<keyof Profile, string>>>({});
  const [feedback, setFeedback] = useState<"idle" | "saving" | "saved" | "failed">("idle");

  useEffect(() => {
    if (feedback === "failed") status.current?.focus();
  }, [feedback]);

  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (saving.current) return;
    const data = new FormData(event.currentTarget);
    const read = (key: string) => String(data.get(key) ?? "").trim();
    const nextErrors: typeof errors = {};
    let change: Partial<Profile>;

    if (section === "personal") {
      const name = read("name");
      const email = read("email");
      if (!name) nextErrors.name = "Enter your full name.";
      if (!/^[^\s@]+@[^\s@]+\.[^\s@]+$/.test(email)) nextErrors.email = "Enter a valid email address.";
      change = { name, email };
    } else if (section === "professional") {
      const title = read("title");
      const employer = read("employer");
      if (!title) nextErrors.title = "Enter a job title.";
      if (!employer) nextErrors.employer = "Enter an employer.";
      change = { title, employer };
    } else {
      change = { notifications: data.has("notifications") };
    }

    setErrors(nextErrors);
    const firstError = Object.keys(nextErrors)[0];
    if (firstError) {
      setFeedback("idle");
      event.currentTarget.querySelector<HTMLInputElement>("#" + firstError)?.focus();
      return;
    }

    saving.current = true;
    setFeedback("saving");
    try {
      onSave(await saveProfile(change));
      setFeedback("saved");
    } catch {
      setFeedback("failed");
    } finally {
      saving.current = false;
    }
  }

  return (
    <form noValidate onSubmit={submit}>
      <ProfileFields section={section} profile={profile} errors={errors} editing firstInput={firstInput} />
      <div className="form-actions">
        <button className="button primary" type="submit" disabled={feedback === "saving"} data-geometry="save">
          {feedback === "saving" ? "Saving…" : "Save changes"}
        </button>
        <p role="status" className="notice" aria-live="polite" data-geometry="save-status">
          {feedback === "saved" ? "Changes saved." : ""}
        </p>
      </div>
      {feedback === "failed" && (
        <p ref={status} tabIndex={-1} role="alert" className="notice error" data-geometry="save-error">
          We couldn’t save your changes. Your edits are still here. Try saving again.
        </p>
      )}
    </form>
  );
}
