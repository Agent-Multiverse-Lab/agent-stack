import type { ReactNode } from "react";

import {
  Field,
  FieldContent,
  FieldDescription,
  FieldError,
  FieldGroup,
  FieldLabel,
} from "@/components/ui/field";

export function SettingsFields({ children }: { children: ReactNode }) {
  return (
    <FieldGroup className="@container gap-0 divide-y divide-border rounded-lg border border-border bg-card text-card-foreground">
      {children}
    </FieldGroup>
  );
}

type SettingsRowProps = {
  id: string;
  label: string;
  description: string;
  error?: string;
  children: ReactNode;
};

export function SettingsRow({ id, label, description, error, children }: SettingsRowProps) {
  return (
    <Field
      orientation="horizontal"
      data-invalid={Boolean(error)}
      className="gap-4 px-4 py-3.5 @max-[521px]:flex-col @max-[521px]:gap-2"
    >
      <FieldContent className="min-w-0 gap-1">
        <FieldLabel className="text-[13px]" htmlFor={id}>{label}</FieldLabel>
        <FieldDescription className="leading-relaxed nth-last-2:mt-0" id={id + "-help"}>
          {description}
        </FieldDescription>
        {error && <FieldError id={id + "-error"}>{error}</FieldError>}
      </FieldContent>
      {children}
    </Field>
  );
}
