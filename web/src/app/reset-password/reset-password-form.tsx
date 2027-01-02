"use client";

import Link from "next/link";
import { useRouter, useSearchParams } from "next/navigation";
import { useActionState, useId } from "react";

import { AuthShell, MIN_PASSWORD, PASSWORD_HINT } from "@/components/auth-form";
import { Field, FormError, INPUT } from "@/components/ui/field";
import { Button } from "@/components/site";
import { authClient } from "@/lib/auth-client";

export function ResetPasswordForm() {
  const router = useRouter();
  const params = useSearchParams();
  const token = params.get("token");
  const hintId = useId();
  const [error, submit, pending] = useActionState(async (_: string, form: FormData) => {
    const newPassword = String(form.get("password"));
    if (newPassword !== String(form.get("confirm"))) return "The two passwords don't match.";
    const { error } = await authClient.resetPassword({ newPassword, token: token ?? "" });
    if (error) return error.message ?? "Something went wrong. Please try again.";
    router.push("/login");
    return "";
  }, "");

  // Better Auth sends people here with ?error=INVALID_TOKEN when the link is bad or old
  if (!token || params.get("error")) {
    return (
      <AuthShell
        title="This link doesn't work"
        footer={
          <Link href="/forgot-password" className="text-ink underline-offset-4 hover:underline">
            Get a new link
          </Link>
        }
      >
        <p className="mt-4 text-sm text-muted">
          Reset links work once, for 1 hour. Ask for a new one.
        </p>
      </AuthShell>
    );
  }

  return (
    <AuthShell title="Set a new password">
      <form action={submit} className="mt-6 flex flex-col gap-4">
        <Field label="New password" hint={{ id: hintId, text: PASSWORD_HINT }}>
          <input
            name="password"
            type="password"
            required
            minLength={MIN_PASSWORD}
            autoComplete="new-password"
            aria-describedby={hintId}
            className={INPUT}
          />
        </Field>
        <Field label="Type it again">
          <input
            name="confirm"
            type="password"
            required
            minLength={MIN_PASSWORD}
            autoComplete="new-password"
            className={INPUT}
          />
        </Field>
        <FormError message={error} />
        <Button type="submit" disabled={pending} className="mt-2 w-full">
          {pending ? "Saving…" : "Save password"}
        </Button>
      </form>
    </AuthShell>
  );
}
