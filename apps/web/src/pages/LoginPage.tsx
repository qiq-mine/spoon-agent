import { Input } from "@lobehub/ui";
import { AuthLayout } from "@lobehub/ui/dashboard";
import { copy } from "../copy";
import { tokens } from "../theme";
import { Mark } from "../shell/Mark";

function QuietField({ label, type, name }: { label: string; type: string; name: string }) {
  return (
    <label className="spoon-field">
      <span>{label}</span>
      <Input aria-label={label} autoComplete="off" disabled name={name} type={type} />
    </label>
  );
}

export function LoginPage() {
  return (
    <AuthLayout
      brand={
        <span style={{ display: "inline-flex", alignItems: "center", gap: 8, color: tokens.textPrimary }}>
          <Mark />
          <span>{copy.shell.title}</span>
        </span>
      }
      description={copy.auth.notYet}
      logo={<Mark size={40} />}
      title={copy.auth.login}
      variant="elevated"
    >
      <div className="spoon-fields">
        <QuietField label={copy.auth.email} name="email" type="email" />
        <QuietField label={copy.auth.password} name="password" type="password" />
      </div>
    </AuthLayout>
  );
}
