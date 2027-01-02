"use client";

import Link from "next/link";
import { useRouter } from "next/navigation";
import { useActionState, useId, useState, useTransition, type ReactNode } from "react";

import { Button, Logo } from "@/components/site";
import { Card } from "@/components/ui/card";
import { Field, FormError, INPUT } from "@/components/ui/field";
import { clearApiToken } from "@/lib/api/client";
import { authClient } from "@/lib/auth-client";
import type { SocialProvider } from "@/lib/auth";
import { safeNext } from "@/lib/next-path";

type Mode = "signup" | "login";

// Better Auth's minPasswordLength (lib/auth.ts)
export const MIN_PASSWORD = 10;
export const PASSWORD_HINT = `At least ${MIN_PASSWORD} characters.`;

const COPY = {
  signup: {
    title: "Create your account",
    button: "Sign up",
    other: { text: "Already have an account?", link: "Log in", href: "/login" },
  },
  login: {
    title: "Log in",
    button: "Log in",
    other: { text: "New here?", link: "Create an account", href: "/signup" },
  },
} as const;

const PROVIDERS: Record<SocialProvider, { label: string; icon: ReactNode }> = {
  google: { label: "Continue with Google", icon: <GoogleIcon /> },
  github: { label: "Continue with GitHub", icon: <GitHubIcon /> },
};

type FormState = { error: string; verifyEmail: string; name: string; email: string };

const START: FormState = { error: "", verifyEmail: "", name: "", email: "" };

/** The page to open once logged in: ?next= (set when a login was needed), else /runs.
 * Read at submit time, so the page itself stays static. */
function nextPage(): string {
  return safeNext(new URLSearchParams(window.location.search).get("next"));
}

export function AuthForm({ mode, providers }: { mode: Mode; providers: SocialProvider[] }) {
  const router = useRouter();
  const hintId = useId();
  const [socialError, setSocialError] = useState("");
  const [socialPending, startSocial] = useTransition();
  const copy = COPY[mode];

  // The typed name and email come back in the state: React clears a form after its
  // action, and they fill it again (passwords are typed again)
  const [state, submit, pending] = useActionState(
    async (_: FormState, form: FormData): Promise<FormState> => {
      setSocialError("");
      const name = String(form.get("name") ?? "");
      const email = String(form.get("email"));
      const password = String(form.get("password"));
      const kept = { ...START, name, email };
      // The confirm link lands there once clicked, already logged in
      const callbackURL = nextPage();
      clearApiToken();
      const { error } =
        mode === "signup"
          ? await authClient.signUp.email({ name, email, password, callbackURL })
          : await authClient.signIn.email({ email, password, callbackURL });
      // Better Auth has sent a fresh link (sendOnSignIn)
      if (error?.code === "EMAIL_NOT_VERIFIED") return { ...kept, verifyEmail: email };
      if (error)
        return { ...kept, error: error.message ?? "Something went wrong. Please try again." };
      if (mode === "signup") return { ...kept, verifyEmail: email }; // no session until confirmed
      router.push(callbackURL);
      router.refresh();
      return kept;
    },
    START,
  );

  if (state.verifyEmail) {
    return (
      <AuthShell
        title="Check your email"
        footer={
          <Link href="/login" className="text-ink underline-offset-4 hover:underline">
            Back to log in
          </Link>
        }
      >
        <p className="mt-4 text-sm text-muted">
          We sent a confirmation link to <span className="text-ink">{state.verifyEmail}</span>.
          Click it to finish setting up your account. It works for 1 hour.
        </p>
      </AuthShell>
    );
  }

  function social(provider: SocialProvider) {
    setSocialError("");
    // Leaves for Google/GitHub, which send the visitor back; the buttons stay disabled
    startSocial(async () => {
      clearApiToken();
      const { error } = await authClient.signIn.social({ provider, callbackURL: nextPage() });
      if (error)
        setSocialError(error.message ?? "Couldn't reach the login provider. Please try again.");
    });
  }

  const busy = pending || socialPending;

  return (
    <AuthShell
      title={copy.title}
      footer={
        <>
          {copy.other.text}{" "}
          <Link href={copy.other.href} className="text-ink underline-offset-4 hover:underline">
            {copy.other.link}
          </Link>
        </>
      }
    >
      {providers.length > 0 && (
        <>
          <div className="mt-6 flex flex-col gap-2">
            {providers.map((provider) => (
              <Button
                key={provider}
                type="button"
                variant="ghost"
                disabled={busy}
                onClick={() => social(provider)}
                className="w-full"
              >
                {PROVIDERS[provider].icon}
                {PROVIDERS[provider].label}
              </Button>
            ))}
          </div>
          <div className="my-5 flex items-center gap-3 text-xs text-muted">
            <span className="h-px flex-1 rule-t" />
            or with email
            <span className="h-px flex-1 rule-t" />
          </div>
        </>
      )}
      <form action={submit} className={`flex flex-col gap-4 ${providers.length ? "" : "mt-6"}`}>
        {mode === "signup" && (
          <Field label="Name">
            <input
              name="name"
              required
              autoComplete="name"
              defaultValue={state.name}
              className={INPUT}
            />
          </Field>
        )}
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
        <Field
          label="Password"
          aside={
            mode === "login" && (
              <Link href="/forgot-password" className="text-xs hover:text-ink">
                Forgot password?
              </Link>
            )
          }
          hint={mode === "signup" ? { id: hintId, text: PASSWORD_HINT } : undefined}
        >
          <input
            name="password"
            type="password"
            required
            minLength={MIN_PASSWORD}
            autoComplete={mode === "signup" ? "new-password" : "current-password"}
            aria-describedby={mode === "signup" ? hintId : undefined}
            className={INPUT}
          />
        </Field>
        <FormError message={socialError || state.error} />
        <Button type="submit" disabled={busy} className="mt-2 w-full">
          {pending ? "Please wait…" : copy.button}
        </Button>
        {mode === "signup" && (
          <p className="text-center text-xs text-muted">
            By signing up you agree to the{" "}
            <Link href="/terms" className="underline underline-offset-2 hover:text-ink">
              terms
            </Link>{" "}
            and{" "}
            <Link href="/privacy" className="underline underline-offset-2 hover:text-ink">
              privacy policy
            </Link>
            .
          </p>
        )}
      </form>
    </AuthShell>
  );
}

/** The centered card every login page uses. */
export function AuthShell({
  title,
  footer,
  children,
}: {
  title: string;
  footer?: ReactNode;
  children: ReactNode;
}) {
  return (
    <main className="flex min-h-screen flex-col items-center justify-center px-4 py-12">
      <div className="w-full max-w-sm">
        <header className="mb-8 flex justify-center">
          <Logo />
        </header>
        <Card tone="lilac">
          <h1 className="font-display text-3xl">{title}</h1>
          {children}
        </Card>
        {footer && <p className="mt-6 text-center text-sm text-muted">{footer}</p>}
      </div>
    </main>
  );
}

function GoogleIcon() {
  return (
    <svg aria-hidden viewBox="0 0 24 24" className="size-4">
      <path
        fill="#EA4335"
        d="M12 10.2v3.9h5.5c-.24 1.4-1.7 4.1-5.5 4.1-3.3 0-6-2.7-6-6.1s2.7-6.1 6-6.1c1.9 0 3.1.8 3.8 1.5l2.6-2.5C16.8 3.5 14.6 2.5 12 2.5 6.8 2.5 2.6 6.7 2.6 12s4.2 9.5 9.4 9.5c5.4 0 9-3.8 9-9.2 0-.6-.1-1.1-.2-1.6H12z"
      />
    </svg>
  );
}

function GitHubIcon() {
  return (
    <svg aria-hidden viewBox="0 0 24 24" className="size-4 fill-current">
      <path d="M12 .5C5.7.5.5 5.7.5 12c0 5.1 3.3 9.4 7.9 10.9.6.1.8-.3.8-.6v-2c-3.2.7-3.9-1.5-3.9-1.5-.5-1.3-1.3-1.7-1.3-1.7-1-.7.1-.7.1-.7 1.2.1 1.8 1.2 1.8 1.2 1 1.8 2.7 1.3 3.4 1 .1-.8.4-1.3.7-1.6-2.6-.3-5.3-1.3-5.3-5.7 0-1.3.5-2.3 1.2-3.1-.1-.3-.5-1.5.1-3.1 0 0 1-.3 3.2 1.2a11 11 0 0 1 5.8 0c2.2-1.5 3.2-1.2 3.2-1.2.6 1.6.2 2.8.1 3.1.8.8 1.2 1.9 1.2 3.1 0 4.4-2.7 5.4-5.3 5.7.4.4.8 1.1.8 2.2v3.3c0 .3.2.7.8.6 4.6-1.5 7.9-5.8 7.9-10.9C23.5 5.7 18.3.5 12 .5z" />
    </svg>
  );
}
