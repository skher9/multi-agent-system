"use client";

import Link from "next/link";
import { useActionState } from "react";

import { AuthShell } from "@/components/auth-form";
import { Field, FormError, INPUT } from "@/components/ui/field";
import { Button } from "@/components/site";
import { authClient } from "@/lib/auth-client";

type FormState = { sent: boolean; error: string; email: string };

export function ForgotPasswordForm() {
  // The email comes back in the state, so an error leaves it typed in
  const [state, submit, pending] = useActionState(
    async (_: FormState, form: FormData): Promise<FormState> => {
      const email = String(form.get("email"));
      const { error } = await authClient.requestPasswordReset({
        email,
        redirectTo: "/reset-password",
      });
      if (error)
        return {
          sent: false,
          error: error.message ?? "Something went wrong. Please try again.",
          email,
        };
      return { sent: true, error: "", email };
    },
    { sent: false, error: "", email: "" },
  );

  const back = (
    <Link href="/login" className="text-ink underline-offset-4 hover:underline">
      Back to log in
    </Link>
  );

  if (state.sent) {
    return (
      <AuthShell title="Check your email" footer={back}>
        {/* Same message whether or not the account exists, so emails can't be probed */}
        <p className="mt-4 text-sm text-muted">
          If an account uses that email, a reset link is on its way. It works for 1 hour.
        </p>
      </AuthShell>
    );
  }

  return (
    <AuthShell title="Forgot your password?" footer={back}>
      <p className="mt-2 text-sm text-muted">We&apos;ll email you a link to set a new one.</p>
      <form action={submit} className="mt-6 flex flex-col gap-4">
        <Field label="Email">
          <input
            name="email"
            type="email"
            required
            autoComplete="email"
            defaultValue={state.email}
            className={INPUT}
          />
        </Field>
        <FormError message={state.error} />
        <Button type="submit" disabled={pending} className="mt-2 w-full">
          {pending ? "Sending…" : "Send reset link"}
        </Button>
      </form>
    </AuthShell>
  );
}
