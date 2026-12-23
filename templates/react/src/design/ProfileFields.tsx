import type { RefObject } from "react";
import type { Profile, Section } from "../profile";

export function ProfileFields(props: {
  section: Section;
  profile: Profile;
  editing: boolean;
  errors: Partial<Record<keyof Profile, string>>;
  firstInput: RefObject<HTMLInputElement | null>;
}) {
  const { section, profile, editing, errors, firstInput } = props;

  if (section === "preferences") {
    return editing ? (
      <label className="choice" data-geometry="notifications">
        <input ref={firstInput} type="checkbox" name="notifications" defaultChecked={profile.notifications} />
        <span>Email me about my budget</span>
      </label>
    ) : (
      <dl className="profile-fields">
        <div><dt>Budget emails</dt><dd>{profile.notifications ? "On" : "Off"}</dd></div>
      </dl>
    );
  }

  const fields = section === "professional"
    ? [["title", "Job title", "text", "organization-title"], ["employer", "Employer", "text", "organization"]]
    : [["name", "Full name", "text", "name"], ["email", "Email address", "email", "email"]];
  const typedFields = fields as [keyof Omit<Profile, "notifications">, string, string, string][];

  if (!editing) {
    return (
      <dl className="profile-fields">
        {typedFields.map(([key, label]) => (
          <div key={key}><dt>{label}</dt><dd>{profile[key]}</dd></div>
        ))}
      </dl>
    );
  }

  return (
    <div className="form-fields">
      {typedFields.map(([key, label, type, autoComplete], index) => (
        <div className="field" key={key}>
          <label htmlFor={key}>{label}</label>
          <input
            ref={index === 0 ? firstInput : undefined}
            id={key}
            name={key}
            type={type}
            autoComplete={autoComplete}
            defaultValue={profile[key]}
            required
            maxLength={100}
            aria-invalid={errors[key] ? true : undefined}
            aria-describedby={errors[key] ? key + "-error" : undefined}
            data-geometry={key}
          />
          {errors[key] && <p id={key + "-error"} className="field-error" data-geometry={key + "-error"}>{errors[key]}</p>}
        </div>
      ))}
    </div>
  );
}
