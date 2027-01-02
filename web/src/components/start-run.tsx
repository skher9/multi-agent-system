"use client";

import Link from "next/link";
import { useRouter, useSearchParams } from "next/navigation";
import { useEffect, useState, type FormEvent } from "react";

import { Button } from "@/components/button";
import { LoginExpired } from "@/components/login-expired";
import { CONTACT_EMAIL } from "@/components/legal";
import { Card } from "@/components/ui/card";
import { Chip } from "@/components/ui/chip";
import { Field, FormError, INPUT } from "@/components/ui/field";
import { api } from "@/lib/api/client";
import type { components } from "@/lib/api/schema";
import { type OwnProjectState, useCredits, useOwnProject } from "@/lib/account/account";
import { runHref } from "@/lib/runs/use-runs";

type Project = components["schemas"]["ProjectLinks"];

// Same shape the API accepts (backend/services/figma.py)
const FIGMA_LINK = /^https:\/\/(www\.)?figma\.com\/(design|file|proto)\/[A-Za-z0-9]{10,64}/;

/** Start a run for a Jira ticket, on the demo project or the user's own, then open its
 * live run window. */
export function StartRun() {
  const router = useRouter();
  // "Edit and try again" from a run whose ticket had questions (result-card.tsx)
  const retryTitle = useSearchParams().get("title") ?? "";
  const [error, setError] = useState("");
  const [pending, setPending] = useState(false);
  const [expired, setExpired] = useState(false);
  const [demo, setDemo] = useState<Project | null>(null);
  const { project: own } = useOwnProject();
  const [choice, setChoice] = useState<"own" | "demo" | null>(null); // null = not picked yet
  const useOwn = own?.ready === true && choice !== "demo"; // your project once it's set up
  const project = useOwn && own ? ownLinks(own) : demo;
  const { credits, spendOne } = useCredits();
  const outOfRuns = credits?.left === 0;

  useEffect(() => {
    api.GET("/project").then(({ data }) => data && setDemo(data));
  }, []);

  async function onSubmit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    setError("");
    setExpired(false);
    setPending(true);
    const form = new FormData(event.currentTarget);
    const figmaUrl = String(form.get("figma_url") ?? "").trim();
    const approvePlan = form.get("approve_plan") === "on";
    const projectId = useOwn ? (own?.project_id ?? null) : null;
    async function startTicket(ticket: string) {
      const started = await api.POST("/runs", {
        body: { ticket, approve_plan: approvePlan, figma_url: figmaUrl, project_id: projectId },
      });
      return { ...started, data: started.data && { ...started.data, ticket } };
    }

    // Your own project: a ticket from your Jira. The demo: a change you describe, written
    // up as a new ticket that only you can see. Both answer with the job and the ticket
    const { data, error, response } = useOwn
      ? await startTicket(String(form.get("ticket")).trim().toUpperCase())
      : await api.POST("/runs/new", {
          body: {
            title: String(form.get("title")).trim(),
            details: String(form.get("details")).trim(),
            approve_plan: approvePlan,
            figma_url: figmaUrl,
          },
        });

    setPending(false);
    if (response.status === 401) {
      setExpired(true);
      return;
    }
    if (!data) {
      const detail = (error as { detail?: unknown } | undefined)?.detail;
      setError(
        typeof detail === "string" // our own checks: wrong project, not set up, daily limit
          ? `${detail[0]?.toUpperCase()}${detail.slice(1)}.`
          : response.status === 422
            ? figmaUrl && !FIGMA_LINK.test(figmaUrl)
              ? "That doesn't look like a Figma design link. Copy it from Figma's Share button."
              : useOwn
                ? `That doesn't look like a ticket key. Use the form ${keyHint(project)}.`
                : "Give the change a title (5+ characters) and say what must be true when it's done (20+ characters)."
            : "Couldn't start the run. Please try again.",
      );
      return;
    }
    spendOne();
    const href = runHref({ ticket: data.ticket, project_id: projectId ?? 0, demo: !useOwn });
    // Watch it live; the run page asks about the job until the run shows up
    router.push(`${href}${href.includes("?") ? "&" : "?"}job=${data.job_id}`);
  }

  return (
    <Card tone="sky" className="h-fit">
      <header className="flex flex-wrap items-center justify-between gap-2">
        <h2 className="font-display text-2xl">Start a run</h2>
        {credits?.left != null && (
          <Chip tone={outOfRuns ? "rose" : "mint"}>
            {credits.left} of {credits.total} free runs left
          </Chip>
        )}
      </header>
      <p className="mt-1 text-sm text-muted">
        {useOwn
          ? "Enter a ticket from your Jira. The agents read it, plan, build, test and open a pull request."
          : "Describe a change to the demo app. We write it up as a Jira ticket, then the agents plan, build, test and open a pull request. Only you can see the run here; the pull request is public."}
      </p>
      {own?.ready && (
        <fieldset className="mt-4 grid grid-cols-2 gap-1 rounded-2xl border-ink-line bg-canvas p-1 text-sm">
          <legend className="sr-only">Project</legend>
          {(["own", "demo"] as const).map((value) => (
            <label
              key={value}
              className={`flex min-h-10 cursor-pointer items-center justify-center rounded-xl px-3 font-semibold transition has-focus-visible:outline-3 has-focus-visible:outline-accent ${
                (value === "own") === useOwn ? "bg-ink text-canvas" : "text-muted hover:text-ink"
              }`}
            >
              <input
                type="radio"
                name="project"
                value={value}
                checked={(value === "own") === useOwn}
                onChange={() => setChoice(value)}
                className="sr-only"
              />
              {value === "own" ? "Your project" : "Demo"}
            </label>
          ))}
        </fieldset>
      )}
      {project && <ProjectCard project={project} />}
      <form onSubmit={onSubmit} className="mt-5 space-y-3">
        {useOwn ? (
          <input
            name="ticket"
            required
            aria-label="Jira ticket key"
            placeholder={`Ticket key, e.g. ${keyHint(project)}`}
            autoComplete="off"
            className={`${INPUT} w-full`}
          />
        ) : (
          <>
            <Field label="What should change?">
              <input
                name="title"
                required
                minLength={5}
                maxLength={120}
                placeholder="Add a contact page"
                defaultValue={retryTitle}
                autoComplete="off"
                className={INPUT}
              />
            </Field>
            <Field label="What must be true when it's done?">
              <textarea
                name="details"
                required
                minLength={20}
                maxLength={4000}
                rows={4}
                placeholder={
                  "- The page has name, email and message fields\n- Sending it shows a thank-you message"
                }
                className={`${INPUT} py-2.5`}
              />
            </Field>
          </>
        )}
        <div>
          <input
            name="figma_url"
            type="url"
            placeholder="Figma design link (optional)"
            autoComplete="off"
            aria-describedby="figma-help"
            className={`${INPUT} w-full`}
          />
          <p id="figma-help" className="mt-1 text-xs text-muted">
            For screens: the agents build the page to match this frame. Share the file as
            &ldquo;Anyone with the link can view&rdquo;.
          </p>
        </div>
        <label className="flex min-h-11 items-center gap-2 text-sm">
          <input type="checkbox" name="approve_plan" className="size-5 accent-ink" />
          Pause for me to approve the plan
        </label>
        <FormError message={error} />
        {expired && <LoginExpired />}
        {outOfRuns && (
          <p className="text-sm text-muted">
            You&apos;ve used your free runs. You can still watch your runs and the{" "}
            <Link
              href="/runs/sample"
              className="font-semibold text-ink underline underline-offset-2"
            >
              replay
            </Link>
            . Want more?{" "}
            <a
              href={`mailto:${CONTACT_EMAIL}?subject=More%20runs%20on%20Agent%20Dev%20Team`}
              className="font-semibold text-ink underline underline-offset-2"
            >
              Email {CONTACT_EMAIL}
            </a>
            .
          </p>
        )}
        <Button type="submit" disabled={pending || outOfRuns} className="w-full">
          {pending ? "Starting…" : "Start run"}
        </Button>
      </form>
    </Card>
  );
}

function keyHint(project: Project | null): string {
  return `${project?.jira_project ?? "KAN"}-12`;
}

/** The same links as the API gives for the demo, for the user's own project. */
function ownLinks(own: OwnProjectState): Project {
  const repo = own.github?.repo ?? null;
  const site = own.jira?.site ?? null;
  const key = own.jira?.project_key ?? null;
  return {
    repo,
    repo_url: repo ? `https://github.com/${repo}` : null,
    jira_site: site,
    jira_project: key,
    board_url: site && key ? `${site}/jira/software/projects/${key}/boards` : null,
  };
}

/** Which repo and Jira project runs work on, with links to both. */
function ProjectCard({ project }: { project: Project }) {
  return (
    <dl className="mt-4 grid grid-cols-[4.5rem_1fr] gap-y-1.5 rounded-2xl border-ink-line bg-canvas p-3 text-xs">
      <dt className="text-muted">GitHub</dt>
      <dd className="truncate">
        {project.repo_url ? (
          <a
            href={project.repo_url}
            target="_blank"
            rel="noreferrer"
            className="text-ink hover:underline"
          >
            {project.repo} ↗
          </a>
        ) : (
          "not set"
        )}
      </dd>
      <dt className="text-muted">Jira</dt>
      <dd className="truncate">
        {project.board_url ? (
          <a
            href={project.board_url}
            target="_blank"
            rel="noreferrer"
            className="text-ink hover:underline"
          >
            {project.jira_project} board ↗
          </a>
        ) : (
          (project.jira_project ?? "not set")
        )}
        {project.jira_site && (
          <span className="text-muted"> · {new URL(project.jira_site).hostname}</span>
        )}
      </dd>
    </dl>
  );
}
